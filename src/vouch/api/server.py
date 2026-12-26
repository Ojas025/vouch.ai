"""Provide the server module."""

import asyncio
import hashlib
import json
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import ValidationError
from redis.asyncio.client import Redis
from sqlalchemy import select

from vouch.agents.registry import PROMPT_VERSION, PROMPTS_DIR
from vouch.agents.utils import load_prompt
from vouch.api.ingestion import IngestionResult, WebhookIngestionService
from vouch.api.models import (
    AgentPrompt,
    InvestigationStage,
    SSEEventEnvelope,
    SSEEventType,
    TelegramWebhookRequest,
    WebInvestigationRequest,
    WhatsAppWebhookRequest,
)
from vouch.artifacts import (
    AcquiredArtifact,
    ArtifactValidationError,
    persist_acquired_artifact,
    validate_acquired_artifact,
)
from vouch.bootstrap.obscura import ensure_obscura
from vouch.config import settings
from vouch.db.models import Investigations, Submission
from vouch.db.session import SessionLocal
from vouch.events import publish_sse_event
from vouch.ingestion import Channel
from vouch.logger import get_logger, shutdown_logging
from vouch.metrics import record_counter, record_duration
from vouch.observability.bootstrap import initialize_observability
from vouch.observability.context import bind_correlation
from vouch.preprocessing.models import Modality
from vouch.queue.stream import EventStream
from vouch.security import verify_telegram_token, verify_whatsapp_signature
from vouch.utils import uuid7

load_dotenv()

logger = get_logger(__name__)

"""
provider_event_id:
- Telegram -> update_id
- Whatsapp -> messages[0].id
"""

if not settings.whatsapp_secret or not settings.telegram_webhook_secret:
    raise RuntimeError("WHATSAPP_WEB_SECRET and TELEGRAM_WEBHOOK_SECRET must be set")

WHATSAPP_SECRET = settings.whatsapp_secret
TELEGRAM_WEBHOOK_SECRET = settings.telegram_webhook_secret

stream = EventStream(redis_url=settings.redis_url, stream_name=settings.job_queue_stream_key)
ingestion_service = WebhookIngestionService(SessionLocal)


async def _obscura_binary() -> Path:
    if settings.obscura_path is None:
        settings.set("obscura_path", await asyncio.to_thread(ensure_obscura))

    assert settings.obscura_path is not None  # noqa: S101
    return settings.obscura_path  # noqa: SCT103


@asynccontextmanager
async def lifespan(app: FastAPI) -> Any:  # noqa: ANN401
    """Run lifespan."""
    initialize_observability()
    app.state.redis = Redis.from_url(settings.redis_url, decode_responses=True)
    logger.info("API process started", extra={"event": "process.started", "component": "api"})

    await _obscura_binary()
    yield

    logger.info("API process stopping", extra={"event": "process.stopping", "component": "api"})
    await stream.close()
    await app.state.redis.aclose()
    shutdown_logging()


app = FastAPI(lifespan=lifespan)


def get_redis() -> Redis:
    """Run get redis."""
    return app.state.redis  # ty: ignore[unsound-return]


@app.middleware("http")
async def observability_middleware(request: Request, call_next: Any) -> Any:  # noqa: ANN401
    """Run observability middleware."""
    request_id = request.headers.get("X-Request-ID") or str(uuid7())
    started = time.perf_counter()
    with bind_correlation(request_id=request_id, entry_point="http"):
        try:
            response = await call_next(request)
        except Exception:
            duration_ms = (time.perf_counter() - started) * 1000
            record_counter(
                "vouch.http.requests",
                "HTTP requests processed",
                attributes={"method": request.method, "outcome": "error"},
            )
            record_duration(
                "vouch.http.request.duration",
                "HTTP request duration",
                duration_ms,
                attributes={"method": request.method},
            )
            raise

        duration_ms = (time.perf_counter() - started) * 1000
        outcome = "success" if response.status_code < 400 else "error"
        record_counter(
            "vouch.http.requests",
            "HTTP requests processed",
            attributes={"method": request.method, "outcome": outcome},
        )
        record_duration(
            "vouch.http.request.duration",
            "HTTP request duration",
            duration_ms,
            attributes={"method": request.method},
        )
        response.headers["X-Request-ID"] = request_id
        return response  # noqa: SCT103


@app.get("/ping")
def pong(request: Request) -> Any:  # noqa: ANN401
    """Run pong."""
    return {"status": "ok", "message": "pong"}


@app.post("/v1/webhook/whatsapp", status_code=202)
async def whatsapp_webhook(request: Request) -> Any:  # noqa: ANN401
    """Run whatsapp webhook."""
    body = await request.body()

    # extract signature
    signature = request.headers.get("X-Hub-Signature-256", "")

    # verify signature
    if not verify_whatsapp_signature(body, signature, settings.whatsapp_secret):
        raise HTTPException(status_code=401)  # Unauthorized

    payload_digest = hashlib.sha256(body).hexdigest()

    try:
        raw_payload = json.loads(body)
        payload = WhatsAppWebhookRequest.model_validate(raw_payload)

    except (json.JSONDecodeError, UnicodeDecodeError, ValidationError):
        raise HTTPException(status_code=400) from None

    messages = [
        message
        for entry in payload.entry
        for change in entry.changes
        for message in change.value.messages
    ]

    if not messages:
        return {"ok": True}

    if len(messages) != 1:
        logger.warning(
            "Webhook payload contains multiple messages",
            extra={"event": "webhook.multiple_messages", "component": "api", "outcome": "rejected"},
        )
        raise HTTPException(status_code=400)

    provider_event_id = messages[0].id
    sender_number = messages[0].from_
    metadata = payload.entry[0].changes[0].value.metadata
    provider_account_id = metadata.phone_number_id if metadata else None
    if not provider_account_id:
        raise HTTPException(status_code=400)

    try:
        # persist to postgresql
        ingestion_result: IngestionResult = await ingestion_service.ingest(
            "whatsapp",
            provider_account_id,
            provider_event_id,
            raw_payload,
            payload_digest,
            sender_number,
        )

    except Exception:
        logger.exception(
            "Webhook submission ingestion failed",
            extra={
                "event": "submission.ingestion_failed",
                "component": "api",
                "outcome": "failure",
            },
        )
        raise HTTPException(
            status_code=500,
            detail="Internal Server Error",
        ) from None

    redis = getattr(request.app.state, "redis", None)
    if redis is not None:
        await publish_sse_event(
            redis,
            ingestion_result.submission_id,
            Channel.WHATSAPP,
            SSEEventEnvelope(
                submission_id=ingestion_result.submission_id,
                event_type=SSEEventType.ACCEPTED,
                stage=InvestigationStage.RECEIVED,
                message="We already have this request — pulling up its status."
                if ingestion_result.is_duplicate
                else "Got your request. Starting up.",
                details={"is_duplicate": ingestion_result.is_duplicate},
                recipient=sender_number,
            ),
        )

    return {
        "ok": True,
        "submission_id": ingestion_result.submission_id,
        "is_duplicate": ingestion_result.is_duplicate,
    }


@app.post("/v1/webhook/telegram", status_code=202)
async def telegram_webhook(request: Request) -> Any:  # noqa: ANN401
    """Run telegram webhook."""
    body = await request.body()

    token = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")

    # Verify - did the provider actually send this
    if not verify_telegram_token(body, token, settings.telegram_webhook_secret):
        raise HTTPException(status_code=401)

    payload_digest = hashlib.sha256(body).hexdigest()

    try:
        raw_payload = json.loads(body)
        payload = TelegramWebhookRequest.model_validate(raw_payload)

    except (json.JSONDecodeError, UnicodeDecodeError, ValidationError):
        raise HTTPException(status_code=400) from None

    if "message" not in raw_payload:
        return {"ok": True, "ignored": True}

    if payload.message is None:
        return {"ok": True, "ignored": True}

    provider_event_id = str(payload.update_id)
    provider_account_id = settings.telegram_account_id
    if not provider_account_id:
        raise HTTPException(status_code=500, detail="Telegram account identity is not configured")
    recipient_id = str(payload.message.chat.id)  # noqa: SCT102

    try:
        # Transactional Outbox
        ingestion_result: IngestionResult = await ingestion_service.ingest(
            "telegram",
            provider_account_id,
            provider_event_id,
            raw_payload,
            payload_digest,
            recipient_id,
        )

    except Exception:
        logger.exception(
            "Webhook submission ingestion failed",
            extra={
                "event": "submission.ingestion_failed",
                "component": "api",
                "outcome": "failure",
            },
        )
        raise HTTPException(
            status_code=500,
            detail="Internal Server Error",
        ) from None

    redis = getattr(request.app.state, "redis", None)
    if redis is not None:
        await publish_sse_event(
            redis,
            ingestion_result.submission_id,
            Channel.TELEGRAM,
            SSEEventEnvelope(
                submission_id=ingestion_result.submission_id,
                event_type=SSEEventType.ACCEPTED,
                stage=InvestigationStage.RECEIVED,
                message="We already have this request — pulling up its status."
                if ingestion_result.is_duplicate
                else "Got your request. Starting up.",
                details={"is_duplicate": ingestion_result.is_duplicate},
                recipient=recipient_id,
            ),
        )

    # Commit succeeded -> Submission + Event exists in Postgresql
    return {
        "ok": True,
        "submission_id": ingestion_result.submission_id,
        "is_duplicate": ingestion_result.is_duplicate,
    }


@app.post("/v1/investigate", status_code=202)
async def investigate(request: Request) -> Any:  # noqa: C901,PLR0912, ANN401
    """Run investigate."""
    logger.info(
        "Investigation request received",
        extra={"event": "investigation.requested", "component": "api", "channel": "web"},
    )

    temporary_paths: list[Path] = []
    try:
        try:
            if request.headers.get("content-type", "").startswith("multipart/form-data"):
                form = await request.form()
                event_id = str(form.get("event_id", "")).strip()
                message = str(form.get("message", ""))
                uploads = [value for value in form.getlist("attachments") if hasattr(value, "read")]
                if not event_id or not message or len(uploads) > 5:
                    raise HTTPException(status_code=422)

                attachments = []
                for upload in uploads:
                    file_name = Path(upload.filename or "").name  # ty: ignore[missing-union-attribute]
                    mime_type = upload.content_type or ""  # ty: ignore[missing-union-attribute]
                    if not file_name or not mime_type:
                        raise HTTPException(status_code=422)

                    with tempfile.NamedTemporaryFile(
                        prefix="vouch-upload-", delete=False
                    ) as temporary:
                        temporary_path = Path(temporary.name)
                        temporary_paths.append(temporary_path)
                        while chunk := await upload.read(1024 * 1024):  # noqa: SCT101  # ty: ignore[not-callable]
                            temporary.write(chunk)

                    try:
                        acquired = validate_acquired_artifact(
                            AcquiredArtifact(
                                path=temporary_path,
                                file_name=file_name,
                                mime_type=mime_type,
                                source="web",
                            )
                        )
                        persisted = await persist_acquired_artifact(
                            SessionLocal,
                            acquired,
                            Modality.APK.value
                            if mime_type == "application/vnd.android.package-archive"
                            else (
                                Modality.IMAGE.value
                                if mime_type.startswith("image/")
                                else Modality.DOCUMENT.value
                            ),
                        )
                    except ArtifactValidationError as error:
                        raise HTTPException(status_code=422, detail=str(error)) from error

                    attachments.append(
                        {
                            "file_name": file_name,
                            "mime_type": mime_type,
                            "file_size_bytes": persisted.file_size_bytes,
                            "sha256": persisted.sha256_digest,
                            "blob_ref": persisted.storage_uri,
                            "artifact_id": str(persisted.artifact_id),
                            "file_id": str(persisted.artifact_id),
                            "status": "downloaded",
                        }
                    )

                request_payload = WebInvestigationRequest.model_validate(
                    {
                        "event_id": event_id,
                        "message": message,
                        "attachments": [
                            {
                                key: attachment[key]
                                for key in ("file_name", "mime_type", "file_size_bytes", "sha256")
                            }
                            for attachment in attachments
                        ],
                    }
                )
                payload = request_payload.model_dump()
                payload["attachments"] = attachments
            else:
                payload = WebInvestigationRequest.model_validate(await request.json()).model_dump()
        except HTTPException:
            raise
        except (json.JSONDecodeError, UnicodeDecodeError, ValidationError, TypeError):
            raise HTTPException(status_code=422) from None

        payload_digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode("utf-8")
        ).hexdigest()

        try:
            ingestion_result: IngestionResult = await ingestion_service.ingest(
                "web",
                "0",
                payload["event_id"],
                payload,
                payload_digest,
                None,
            )
        except Exception as error:
            logger.error(
                "Investigation request ingestion failed",
                extra={
                    "event": "investigation.ingestion_failed",
                    "component": "api",
                    "error_category": type(error).__name__,
                    "outcome": "failure",
                },
                exc_info=True,
            )
            raise HTTPException(status_code=500, detail="Internal Server Error") from error

        redis = getattr(request.app.state, "redis", None)
        if redis is not None:
            await publish_sse_event(
                redis,
                ingestion_result.submission_id,
                Channel.WEB,
                SSEEventEnvelope(
                    submission_id=ingestion_result.submission_id,
                    event_type=SSEEventType.ACCEPTED,
                    stage=InvestigationStage.RECEIVED,
                    message="We already have this request — pulling up its status."
                    if ingestion_result.is_duplicate
                    else "Got your request. Starting up.",
                    details={"is_duplicate": ingestion_result.is_duplicate},
                ),
            )

        return {
            "ok": True,
            "submission_id": ingestion_result.submission_id,
            "is_duplicate": ingestion_result.is_duplicate,
        }
    finally:
        for path in temporary_paths:
            path.unlink(missing_ok=True)


@app.get("/v1/investigations/{submission_id}")
async def investigation_status(submission_id: UUID) -> Any:  # noqa: ANN401
    """Run investigation status."""
    async with SessionLocal() as session:
        submission = await session.get(Submission, submission_id)
        if submission is None:
            raise HTTPException(status_code=404, detail="Investigation not found")

        investigation = await session.scalar(
            select(Investigations).where(
                Investigations.submission_id == submission_id,
                Investigations.reason == "initial",
            )
        )

    if investigation is None:
        return {
            "submission_id": submission_id,
            "investigation_id": None,
            "status": submission.status,
            "result": None,
        }

    return {
        "submission_id": submission_id,
        "investigation_id": investigation.investigation_id,
        "status": investigation.status,
        "result": investigation.result if investigation.status == "completed" else None,
    }


@app.get("/v1/investigations/{submission_id}/events")
async def investigation_events(
    submission_id: str,
    request: Request,
    redis: Redis = Depends(get_redis),  # noqa: B008
) -> Any:  # noqa: ANN401
    """SSE endpoint to stream client-facing investigation events for a given submission ID."""
    cursor = request.headers.get("Last-Event-ID", "0-0")
    stream_key = f"vouch:events:{submission_id}"

    async def generate() -> Any:  # noqa: ANN401
        nonlocal cursor

        while not await request.is_disconnected():
            result = await redis.xread(
                streams={stream_key: cursor},
                block=15000,
                count=10,
            )

            if not isinstance(result, list):
                raise TypeError("Unexpected XREAD response format")

            if not result:
                yield b": keep-alive\n\n"
                continue

            for _, entries in result:
                for entry_id, event in entries:
                    cursor = entry_id
                    event_data = json.loads(event["data"])

                    if event_data.get("message") is None:
                        continue

                    event_data.pop("details", None)
                    is_terminal = event["terminal"] == "true"

                    payload = json.dumps(
                        {
                            "data": event_data,
                            "terminal": is_terminal,
                        }
                    )

                    yield (f"id: {entry_id}\nevent: {event['type']}\ndata: {payload}\n\n")

                    if is_terminal:
                        return

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/v1/dev/investigations/{submission_id}/events")
async def dev_investigation_events(
    submission_id: str,
    request: Request,
    redis: Redis = Depends(get_redis),  # noqa: B008
) -> Any:  # noqa: ANN401
    """SSE endpoint to stream full client and developer investigation events."""
    cursor = request.headers.get("Last-Event-ID", "0-0")
    stream_key = f"vouch:events:{submission_id}"

    async def generate() -> Any:  # noqa: ANN401
        nonlocal cursor

        while not await request.is_disconnected():
            result = await redis.xread(
                streams={stream_key: cursor},
                block=15000,
                count=10,
            )

            if not isinstance(result, list):
                raise TypeError("Unexpected XREAD response format")

            if not result:
                yield b": keep-alive\n\n"
                continue

            for _, entries in result:
                for entry_id, event in entries:
                    cursor = entry_id
                    is_terminal = event["terminal"] == "true"

                    payload = json.dumps(
                        {
                            "data": json.loads(event["data"]),
                            "terminal": is_terminal,
                        }
                    )

                    yield (f"id: {entry_id}\nevent: {event['type']}\ndata: {payload}\n\n")

                    if is_terminal:
                        return

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


PROMPT_DISPLAY_OVERRIDES = {"apk_agent": "APK agent"}


def prompt_display_name(role: str) -> str:
    """Run prompt display name."""
    return PROMPT_DISPLAY_OVERRIDES.get(role, role.replace("_", " ").capitalize())


@app.get("/v1/dev/agents/prompts")
async def list_agent_prompts() -> list[AgentPrompt]:
    """Read-only listing of the prompt each agent role runs with."""
    prompts = []
    for path in sorted(PROMPTS_DIR.glob("*.prompt.md")):
        role = path.name.removesuffix(".prompt.md")
        prompts.append(
            AgentPrompt(
                role=role,
                display_name=prompt_display_name(role),
                version=PROMPT_VERSION,
                content=load_prompt(path),
            )
        )
    return prompts  # noqa: SCT102
