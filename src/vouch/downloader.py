"""Provide the downloader module."""

import base64
import hashlib
import hmac
from pathlib import Path
from urllib.parse import urlparse

import httpx
from redis.asyncio.client import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vouch.api.models import InvestigationStage, SSEEventEnvelope, SSEEventType
from vouch.artifacts import AcquiredArtifact, persist_acquired_artifact
from vouch.config import settings
from vouch.events import publish_sse_event
from vouch.ingestion import Channel, IncomingMessage, MediaDownloadMetadata
from vouch.logger import get_logger
from vouch.metrics import record_counter
from vouch.minio_client import download_file
from vouch.preprocessing.models import CanonicalMessage, Modality
from vouch.utils import delete_from_path, retry

logger = get_logger(__name__)

MEDIA_SAVE_DIR = Path(__file__).parent / "downloads"
MEDIA_SAVE_DIR.mkdir(parents=True, exist_ok=True)
MAX_MEDIA_SIZE_BYTES = 25 * 1024 * 1024


@retry(max_attempts=3)
async def fetch_media(metadata: MediaDownloadMetadata, file_path: Path) -> bool:
    """Run fetch media."""
    headers = {}
    if metadata.url.startswith("https://graph.facebook.com/"):
        headers["Authorization"] = f"Bearer {settings.whatsapp_access_token}"

    try:
        async with (
            httpx.AsyncClient() as client,
            client.stream("GET", metadata.url, headers=headers, timeout=60) as response,
        ):
            response.raise_for_status()

            content_length = int(response.headers.get("Content-Length", 0))
            if content_length > MAX_MEDIA_SIZE_BYTES:
                logger.warning(
                    "media artifact exceeds size limit",
                    extra={"event": "media.too_large", "component": "router"},
                )
                return False

            hasher = hashlib.sha256()
            downloaded_bytes = 0
            too_large = False

            with file_path.open("wb") as file:
                async for chunk in response.aiter_bytes(1024 * 1024):
                    if chunk:
                        downloaded_bytes += len(chunk)
                        if downloaded_bytes > MAX_MEDIA_SIZE_BYTES:
                            too_large = True
                            break
                        hasher.update(chunk)  # noqa: SCT102
                        file.write(chunk)

            if too_large:
                delete_from_path(file_path)
                logger.warning(
                    "media artifact exceeds size limit",
                    extra={"event": "media.too_large", "component": "router"},
                )
                return False  # noqa: SCT103

            actual = hasher.hexdigest()
            actual_base64 = base64.b64encode(hasher.digest()).decode("ascii")

            if metadata.sha256 is not None and not (
                hmac.compare_digest(actual, metadata.sha256.lower())
                or hmac.compare_digest(actual_base64, metadata.sha256)
            ):
                record_counter(
                    "vouch.external_requests",
                    "External dependency requests",
                    attributes={"dependency": "media", "outcome": "integrity_failure"},
                )
                logger.error(
                    "artifact integrity verification failed",
                    extra={
                        "event": "media.integrity_failed",
                        "component": "router",
                        "reason_code": "integrity_mismatch",
                    },
                )
                delete_from_path(file_path)
                return False  # noqa: SCT103

            return True

    except (httpx.HTTPError, OSError, ValueError) as e:
        record_counter(
            "vouch.external_requests",
            "External dependency requests",
            attributes={"dependency": "media", "outcome": "failure"},
        )
        logger.error(
            "failed to download media artifact",
            extra={
                "event": "media.download_failed",
                "component": "router",
                "error_category": type(e).__name__,
            },
        )
        return False  # noqa: SCT103


@retry(max_attempts=3)
async def _request_telegram_media_download(media_id: str) -> MediaDownloadMetadata | None:
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/getFile?file_id={media_id}"

    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(url, timeout=30)

        response.raise_for_status()
        data = response.json()
        result = data.get("result") if data.get("ok") else None
        file_path = result.get("file_path") if isinstance(result, dict) else None
        if not file_path:
            return None

        if response.status_code == 200:
            logger.info(
                "media download metadata received",
                extra={
                    "event": "media.metadata_received",
                    "component": "router",
                    "media_id": media_id,
                },
            )

        return MediaDownloadMetadata(
            url=f"https://api.telegram.org/file/bot{settings.telegram_bot_token}/{file_path}",
            file_size=result.get("file_size", 0),  # ty: ignore[missing-union-attribute]
            id=media_id,
        )

    except (httpx.HTTPError, ValueError, TypeError) as e:
        logger.error(
            "failed to fetch media download metadata",
            extra={
                "event": "media.metadata_failed",
                "component": "router",
                "error_category": type(e).__name__,
            },
        )


@retry(max_attempts=3)
async def _request_whatsapp_media_download(media_id: str) -> MediaDownloadMetadata | None:
    url = f"https://graph.facebook.com/{settings.meta_graph_api_version}/{media_id}"
    headers = {"Authorization": f"Bearer {settings.whatsapp_access_token}"}

    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(url, headers=headers, timeout=30)

        response.raise_for_status()
        data = response.json()

        if response.status_code == 200:
            logger.info(
                "media download metadata received",
                extra={
                    "event": "media.metadata_received",
                    "component": "router",
                    "media_id": media_id,
                },
            )

        return MediaDownloadMetadata.model_validate(data)

    except (httpx.HTTPError, ValueError, TypeError) as e:
        logger.error(
            "failed to fetch media download metadata",
            extra={
                "event": "media.metadata_failed",
                "component": "router",
                "error_category": type(e).__name__,
            },
        )


async def request_media_download(channel: Channel, media_id: str) -> MediaDownloadMetadata | None:
    """Run request media download."""
    if channel == Channel.TELEGRAM:
        return await _request_telegram_media_download(media_id)  # ty: ignore[unsound-return]

    return await _request_whatsapp_media_download(media_id)  # ty: ignore[unsound-return]


async def download_media(  # noqa: C901,PLR0912,PLR0915
    session_factory: async_sessionmaker[AsyncSession],
    msg: IncomingMessage,
    canonical_msg: CanonicalMessage,
    redis: Redis | None = None,
    recipient_id: str | None = None,
) -> None:
    """Asynchronously download attachments based on the modalities present within the forwared message."""
    # APK
    if len(canonical_msg.modalities) == 0:
        # No modalities, route to main text branch later
        return

    if msg.channel == Channel.WEB:
        for media in msg.media:
            if not media.blob_ref or not media.artifact_id:
                media.status = "failed"
                continue

            object_name = urlparse(media.blob_ref).path.lstrip("/")
            file_path = MEDIA_SAVE_DIR / f"web-{media.artifact_id}-{Path(media.file_name).name}"
            await download_file(object_name, file_path)
            if not file_path.is_file():  # noqa: SCT101
                media.status = "failed"
                if redis is not None:  # noqa: SCT101
                    await publish_sse_event(
                        redis,
                        msg.submission_id,
                        msg.channel,
                        SSEEventEnvelope(
                            submission_id=msg.submission_id,
                            investigation_id=msg.investigation_id,
                            event_type=SSEEventType.ARTIFACT_PROGRESS,
                            stage=InvestigationStage.ARTIFACTS,
                            message=f"Couldn't fetch {media.file_name or 'attachment'}.",
                            details={"artifact_id": media.artifact_id, "status": "failed"},
                            recipient=recipient_id,
                        ),
                    )
                continue  # noqa: SCT102

            media.file_path = file_path
            media.status = "downloaded"
            if redis is not None:  # noqa: SCT101
                await publish_sse_event(
                    redis,
                    msg.submission_id,
                    msg.channel,
                    SSEEventEnvelope(
                        submission_id=msg.submission_id,
                        investigation_id=msg.investigation_id,
                        event_type=SSEEventType.ARTIFACT_PROGRESS,
                        stage=InvestigationStage.ARTIFACTS,
                        message=f"Fetched {media.file_name or 'attachment'}.",
                        details={"artifact_id": media.artifact_id, "status": "downloaded"},
                        recipient=recipient_id,
                    ),
                )
        return  # noqa: SCT102

    try:
        for media in msg.media:
            modality = canonical_msg.modalities.get(media.file_id, Modality.UNKNOWN)
            if modality not in {Modality.DOCUMENT, Modality.IMAGE}:
                media.status = "failed"
                logger.info(
                    "unsupported media modality skipped",
                    extra={
                        "event": "media.unsupported",
                        "component": "downloader",
                        "modality": modality.value,
                    },
                )
                continue

            metadata = await request_media_download(msg.channel, media.file_id)
            if metadata is None:
                logger.info(
                    "media metadata not found",
                    extra={"event": "media.metadata_not_found", "component": "downloader"},
                )
                continue

            if metadata.file_size > MAX_MEDIA_SIZE_BYTES:
                media.status = "failed"
                logger.warning(
                    "media artifact exceeds size limit",
                    extra={"event": "media.too_large", "component": "downloader"},
                )
                continue

            original_name = Path(media.file_name or media.file_id).name
            file_name = f"{hashlib.sha256(media.file_id.encode()).hexdigest()[:16]}-{original_name}"
            file_downloaded = await fetch_media(metadata, MEDIA_SAVE_DIR / file_name)

            if not file_downloaded:
                media.status = "failed"
                logger.debug(
                    "failed to download file",
                    extra={
                        "event": "media.download_failed",
                        "component": "downloader",
                        "reason_code": "integrity_or_network",
                    },
                )
                if redis is not None:  # noqa: SCT101
                    await publish_sse_event(
                        redis,
                        msg.submission_id,
                        msg.channel,
                        SSEEventEnvelope(
                            submission_id=msg.submission_id,
                            investigation_id=msg.investigation_id,
                            event_type=SSEEventType.ARTIFACT_PROGRESS,
                            stage=InvestigationStage.ARTIFACTS,
                            message=f"Couldn't download {original_name}.",
                            details={"status": "failed"},
                            recipient=recipient_id,
                        ),
                    )
                continue  # noqa: SCT102

            media.status = "downloaded"
            media.file_path = MEDIA_SAVE_DIR / file_name

            media.sha256 = metadata.sha256
            media.mime_type = metadata.mime_type
            media.file_size_bytes = metadata.file_size

            # Upload to MinIO
            # Persist metadata to DB
            persisted = await persist_acquired_artifact(
                session_factory,
                AcquiredArtifact(
                    path=media.file_path,
                    file_name=original_name,
                    mime_type=media.mime_type,
                    source=msg.channel.value,
                    provider_sha256=metadata.sha256,
                ),
                modality.value,
            )
            media.sha256 = persisted.sha256_digest
            media.blob_ref = persisted.storage_uri
            media.artifact_id = str(persisted.artifact_id)
            if redis is not None:  # noqa: SCT101
                await publish_sse_event(
                    redis,
                    msg.submission_id,
                    msg.channel,
                    SSEEventEnvelope(
                        submission_id=msg.submission_id,
                        investigation_id=msg.investigation_id,
                        event_type=SSEEventType.ARTIFACT_PROGRESS,
                        stage=InvestigationStage.ARTIFACTS,
                        message=f"Fetched {original_name}.",
                        details={"artifact_id": media.artifact_id, "status": "downloaded"},
                        recipient=recipient_id,
                    ),
                )

    except Exception as e:
        logger.error(
            "download failed",
            extra={
                "event": "download.failed",
                "component": "downloader",
                "error_category": type(e).__name__,
            },
            exc_info=True,
        )
