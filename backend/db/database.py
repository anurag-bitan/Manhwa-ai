"""PostgreSQL access for the processing_jobs table."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from core.config import settings


_JOB_COLUMNS = {
    "id",
    "owner_uid",
    "status",
    "pdf_storage_path",
    "state_json",
    "created_at",
    "started_at",
}


def _connect() -> psycopg.Connection:
    if not settings.database_url:
        raise RuntimeError("DATABASE_URL must be configured")
    return psycopg.connect(settings.database_url, autocommit=True, row_factory=dict_row)


def _check_columns(columns: list[str] | tuple[str, ...]) -> None:
    unknown = set(columns) - _JOB_COLUMNS
    if unknown:
        raise ValueError(f"Unknown processing_jobs columns: {sorted(unknown)}")


def _adapt(value: Any) -> Any:
    return Jsonb(value) if isinstance(value, (dict, list)) else value


def ping() -> bool:
    with _connect() as conn:
        conn.execute("select 1")
    return True


def get_job(
    job_id: str,
    columns: tuple[str, ...],
    *,
    owner_uid: str | None = None,
) -> dict[str, Any] | None:
    """Return one job row, optionally only if it belongs to owner_uid."""
    _check_columns(columns)
    sql = f"select {', '.join(columns)} from public.processing_jobs where id = %s"
    params: list[Any] = [job_id]
    if owner_uid is not None:
        sql += " and owner_uid = %s"
        params.append(owner_uid)
    with _connect() as conn:
        return conn.execute(sql, params).fetchone()


def update_job(
    job_id: str,
    fields: dict[str, Any],
    *,
    only_if_status: str | None = None,
) -> int:
    """Update a job's columns; returns the number of rows changed."""
    _check_columns(tuple(fields))
    assignments = ", ".join(f"{column} = %s" for column in fields)
    sql = f"update public.processing_jobs set {assignments} where id = %s"
    params = [_adapt(value) for value in fields.values()] + [job_id]
    if only_if_status is not None:
        sql += " and status = %s"
        params.append(only_if_status)
    with _connect() as conn:
        return conn.execute(sql, params).rowcount


def create_processing_upload(
    *,
    job_id: str,
    owner_uid: str,
    pdf_storage_path: str,
    state_json: dict[str, Any],
    max_pending_uploads: int,
    max_pending_uploads_global: int,
) -> str:
    with _connect() as conn:
        row = conn.execute(
            "select public.create_processing_upload(%s, %s, %s, %s, %s, %s) as result",
            [
                job_id,
                owner_uid,
                pdf_storage_path,
                Jsonb(state_json),
                max_pending_uploads,
                max_pending_uploads_global,
            ],
        ).fetchone()
    return row["result"]


def queue_processing_job(
    *,
    job_id: str,
    owner_uid: str,
    max_user_starts_30d: int,
    max_global_starts_30d: int,
) -> str:
    with _connect() as conn:
        row = conn.execute(
            "select public.queue_processing_job(%s, %s, %s, %s) as result",
            [job_id, owner_uid, max_user_starts_30d, max_global_starts_30d],
        ).fetchone()
    return row["result"]
