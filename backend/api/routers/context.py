from fastapi import APIRouter, Depends
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from core.auth import AuthenticatedUser, get_current_user
from core.research import build_brief


router = APIRouter(prefix="/context", tags=["context"])


class ContextPreviewRequest(BaseModel):
    manhwa_name: str = Field(min_length=1, max_length=200)
    season: str = Field(default="", max_length=50)
    chapter_number: str = Field(default="", max_length=50)
    genre: str = Field(default="", max_length=100)


@router.post("/preview")
async def preview_context(
    request: ContextPreviewRequest,
    _current_user: AuthenticatedUser = Depends(get_current_user),
):
    """Research the series online and return a short intro blurb (max 50 words)."""
    brief = await run_in_threadpool(
        build_brief,
        request.manhwa_name,
        season=request.season,
        chapter=request.chapter_number,
        genre=request.genre,
    )
    context = " ".join((brief.get("intro_blurb") or "").split()[:50])
    return {
        "context": context,
        "grounded": bool(context and brief.get("sources")),
        "word_count": len(context.split()),
        "sources": brief.get("sources", []),
    }
