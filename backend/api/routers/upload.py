import asyncio
import logging
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from core.auth import AuthenticatedUser, get_current_user
from core.config import settings
from core.job_launcher import JobLaunchError, launch_cloud_run_job
from core.pipeline_state import build_initial_pipeline_state
from db import database, storage


router = APIRouter(prefix="/jobs", tags=["jobs"])
logger = logging.getLogger(__name__)

UPLOAD_URL_TTL_SECONDS = 2 * 60 * 60
PDF_CONTENT_TYPE = "application/pdf"


class CreatePdfUploadRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size_bytes: int = Field(gt=0)
    content_type: str = Field(default=PDF_CONTENT_TYPE, max_length=100)
    manhwa_name: str = Field(default="", max_length=200)
    genre: str = Field(default="", max_length=100)
    season: str = Field(default="", max_length=50)
    chapter_number: str = Field(default="", max_length=50)
    series_context: str = Field(default="", max_length=500)


@router.post("/upload-url", status_code=status.HTTP_201_CREATED)
async def create_pdf_upload(
    request: CreatePdfUploadRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    filename = Path(request.filename).name
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are allowed")
    if request.content_type.lower() not in {"application/pdf", "application/x-pdf"}:
        raise HTTPException(status_code=400, detail="The file content type must be application/pdf")
    if request.size_bytes > settings.max_pdf_bytes:
        max_mb = settings.max_pdf_bytes // (1024 * 1024)
        raise HTTPException(status_code=413, detail=f"PDF must be {max_mb} MB or smaller")

    job_id = str(uuid4())
    file_path = f"{job_id}/source.pdf"
    initial_state = build_initial_pipeline_state(
        job_id,
        file_path,
        manhwa_name=request.manhwa_name,
        genre=request.genre,
        season=request.season,
        chapter_number=request.chapter_number,
        series_context=request.series_context,
    )

    try:
        upload_url = storage.signed_upload_url(
            "pdfs", file_path, PDF_CONTENT_TYPE, UPLOAD_URL_TTL_SECONDS
        )
        creation_result = await run_in_threadpool(
            database.create_processing_upload,
            job_id=job_id,
            owner_uid=current_user.sub,
            pdf_storage_path=file_path,
            state_json=initial_state,
            max_pending_uploads=settings.max_pending_uploads_per_user,
            max_pending_uploads_global=settings.max_pending_uploads_global,
        )
    except Exception:
        logger.exception("Could not prepare PDF upload for job %s", job_id)
        raise HTTPException(status_code=500, detail="Could not prepare the PDF upload")

    if creation_result in {"PENDING_LIMIT", "GLOBAL_PENDING_LIMIT"}:
        raise HTTPException(
            status_code=429,
            detail="Too many pending uploads. Finish or wait for an earlier upload to expire.",
        )
    if creation_result != "CREATED":
        logger.error("Unexpected upload reservation result for job %s", job_id)
        raise HTTPException(status_code=500, detail="Could not prepare the PDF upload")

    return {
        "job_id": job_id,
        "upload_url": upload_url,
        "content_type": PDF_CONTENT_TYPE,
        "expires_in": UPLOAD_URL_TTL_SECONDS,
        "max_bytes": settings.max_pdf_bytes,
    }


@router.post("/{job_id}/start", status_code=status.HTTP_202_ACCEPTED)
async def start_job(
    job_id: UUID,
    background_tasks: BackgroundTasks,
    current_user: AuthenticatedUser = Depends(get_current_user),
):
    job_id_value = str(job_id)
    reservation_result = await run_in_threadpool(
        database.queue_processing_job,
        job_id=job_id_value,
        owner_uid=current_user.sub,
        max_user_starts_30d=settings.max_pipeline_starts_per_user_30d,
        max_global_starts_30d=settings.max_pipeline_starts_global_30d,
    )

    if reservation_result == "NOT_FOUND":
        raise HTTPException(status_code=404, detail="Job not found")
    if reservation_result in {"BUSY", "USER_LIMIT", "GLOBAL_LIMIT"}:
        messages = {
            "BUSY": "Another pipeline job is running. Please try again later.",
            "USER_LIMIT": "Your 30-day processing limit has been reached.",
            "GLOBAL_LIMIT": "The service's 30-day processing limit has been reached.",
        }
        raise HTTPException(status_code=429, detail=messages[reservation_result])
    if isinstance(reservation_result, str) and reservation_result.startswith("ALREADY_"):
        current_status = reservation_result.removeprefix("ALREADY_")
        return {"job_id": job_id_value, "status": current_status, "already_started": True}
    if reservation_result != "QUEUED":
        raise HTTPException(status_code=409, detail="Job cannot be started in its current state")

    execution_mode = settings.pipeline_execution_mode.strip().lower()
    try:
        if execution_mode == "local":
            from core.pipeline_runner import process_queued_job

            background_tasks.add_task(process_queued_job, job_id_value)
        elif execution_mode == "cloud_run":
            await asyncio.to_thread(launch_cloud_run_job, job_id_value)
        else:
            raise JobLaunchError(
                "PIPELINE_EXECUTION_MODE must be either local or cloud_run"
            )
    except JobLaunchError:
        await run_in_threadpool(
            database.update_job,
            job_id_value,
            {"status": "UPLOAD_PENDING", "started_at": None},
            only_if_status="QUEUED",
        )
        logger.exception("Could not launch pipeline job %s", job_id_value)
        raise HTTPException(status_code=503, detail="Processing could not be started. Please retry.")

    return {"job_id": job_id_value, "status": "QUEUED", "already_started": False}
