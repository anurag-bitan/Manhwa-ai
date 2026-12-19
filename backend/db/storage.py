"""S3-compatible object storage (local SeaweedFS or Cloudflare R2).

Everything lives in one private bucket. The old Supabase bucket names
(pdfs, pages, audio) are kept as key prefixes, so object keys look like
``pages/<job_id>/pages/page_0000.jpg``. Paths stored in state_json do not
include the prefix.
"""

from __future__ import annotations

from functools import lru_cache

import boto3
from botocore.config import Config

from core.config import settings


AREAS = {"pdfs", "pages", "audio"}


@lru_cache(maxsize=1)
def _client():
    if not settings.s3_endpoint_url:
        raise RuntimeError("S3_ENDPOINT_URL must be configured")
    return boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint_url,
        aws_access_key_id=settings.s3_access_key_id,
        aws_secret_access_key=settings.s3_secret_access_key,
        region_name=settings.s3_region,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def object_key(area: str, path: str) -> str:
    if area not in AREAS:
        raise ValueError(f"Unknown storage area: {area}")
    return f"{area}/{path.lstrip('/')}"


def upload(area: str, path: str, data: bytes, content_type: str) -> None:
    _client().put_object(
        Bucket=settings.s3_bucket,
        Key=object_key(area, path),
        Body=data,
        ContentType=content_type,
    )


def download(area: str, path: str) -> bytes:
    response = _client().get_object(Bucket=settings.s3_bucket, Key=object_key(area, path))
    return response["Body"].read()


def signed_download_url(area: str, path: str, expires_in: int | None = None) -> str:
    return _client().generate_presigned_url(
        "get_object",
        Params={"Bucket": settings.s3_bucket, "Key": object_key(area, path)},
        ExpiresIn=expires_in or settings.storage_signed_url_ttl_seconds,
    )


def signed_upload_url(area: str, path: str, content_type: str, expires_in: int) -> str:
    """Pre-signed PUT URL. The browser must send the same Content-Type header."""
    return _client().generate_presigned_url(
        "put_object",
        Params={
            "Bucket": settings.s3_bucket,
            "Key": object_key(area, path),
            "ContentType": content_type,
        },
        ExpiresIn=expires_in,
    )
