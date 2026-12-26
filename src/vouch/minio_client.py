"""Provide the minio client module."""

import asyncio
import hashlib
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from vouch.config import settings
from vouch.logger import get_logger

logger = get_logger(__file__)

minio_client = boto3.client(
    "s3",
    aws_access_key_id=settings.minio_access_key_id,
    aws_secret_access_key=settings.minio_secret_access_key,
    endpoint_url=settings.minio_endpoint_url,
    config=Config(retries={"max_attempts": 3}, signature_version="s3v4"),
)


async def upload_file(file_path: Path) -> str:
    """Run upload file."""
    if not file_path.exists():  # noqa: ASYNC240
        raise FileNotFoundError(f"File '{file_path}' does not exist.")

    def _sync() -> str:
        # Hash file to actual lowercase sha256.
        hasher = hashlib.sha256()
        with file_path.open("rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                hasher.update(chunk)
        digest = hasher.hexdigest().lower()  # noqa: SCT102

        object_key = f"sha256/{digest}"

        # Ensure bucket exists.
        try:
            minio_client.head_bucket(Bucket=settings.minio_bucket_name)
        except Exception:  # noqa: BLE001
            minio_client.create_bucket(Bucket=settings.minio_bucket_name)

        minio_client.upload_file(str(file_path), settings.minio_bucket_name, object_key)

        return object_key

    object_key = await asyncio.to_thread(_sync)
    return f"s3://{settings.minio_bucket_name}/{object_key}"  # noqa: SCT103


async def download_file(object_name: str, dest_path: Path) -> None:
    """Download a file from MinIO to the specified local path."""
    try:
        minio_client.download_file(
            settings.minio_bucket_name, Key=object_name, Filename=str(dest_path)
        )
        logger.info(f"File '{object_name}' downloaded successfully to '{dest_path}'.")

    except ClientError as e:
        logger.error(f"Failed to download file '{object_name}' from MinIO: {e}")


async def delete_file(object_name: str) -> None:
    """Delete a file from MinIO."""
    try:
        minio_client.delete_object(Bucket=settings.minio_bucket_name, Key=object_name)

        waiter = minio_client.get_waiter("object_not_exists")
        waiter.wait(Bucket=settings.minio_bucket_name, Key=object_name)
        logger.info(f"File '{object_name}' deleted successfully from MinIO.")

    except ClientError as e:
        logger.error(f"Failed to delete file '{object_name}' from MinIO: {e}")
