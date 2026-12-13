"""S3-compatible object storage (MinIO locally, AWS S3 in production)."""

from functools import lru_cache
from typing import IO

import boto3
from botocore.client import BaseClient
from botocore.config import Config
from botocore.exceptions import ClientError
from starlette.concurrency import run_in_threadpool

from app.core.config import settings


def _client(endpoint_url: str | None) -> BaseClient:
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        aws_access_key_id=settings.S3_ACCESS_KEY,
        aws_secret_access_key=settings.S3_SECRET_KEY,
        region_name=settings.S3_REGION,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


@lru_cache
def s3() -> BaseClient:
    """Client used by the backend itself (talks to http://minio:9000 in Docker)."""
    return _client(settings.S3_ENDPOINT_URL)


@lru_cache
def _public_s3() -> BaseClient:
    """Client used only to sign URLs that browsers can reach (http://localhost:9000)."""
    return _client(settings.S3_PUBLIC_ENDPOINT_URL or settings.S3_ENDPOINT_URL)


def ensure_bucket() -> None:
    try:
        s3().head_bucket(Bucket=settings.S3_BUCKET)
    except ClientError:
        s3().create_bucket(Bucket=settings.S3_BUCKET)


async def upload(key: str, fileobj: IO[bytes], content_type: str) -> None:
    await run_in_threadpool(
        s3().upload_fileobj,
        fileobj,
        settings.S3_BUCKET,
        key,
        ExtraArgs={"ContentType": content_type},
    )


async def delete(key: str) -> None:
    await run_in_threadpool(s3().delete_object, Bucket=settings.S3_BUCKET, Key=key)


def presigned_url(key: str, expires_in: int = 3600) -> str:
    url: str = _public_s3().generate_presigned_url(
        "get_object", Params={"Bucket": settings.S3_BUCKET, "Key": key}, ExpiresIn=expires_in
    )
    return url
