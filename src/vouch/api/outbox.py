"""Provide the outbox module."""

import asyncio
from asyncio import sleep
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from vouch.api.models import InvestigationStage, SSEEventEnvelope, SSEEventType
from vouch.config import settings
from vouch.db.models import OutboxEvent, Submission
from vouch.db.session import SessionLocal
from vouch.events import publish_sse_event
from vouch.ingestion import Channel
from vouch.logger import get_logger
from vouch.metrics import record_counter
from vouch.observability.bootstrap import initialize_observability
from vouch.observability.context import bind_correlation
from vouch.observability.spans import SPAN_OUTBOX_PUBLISH, span
from vouch.queue.stream import EventStream

logger = get_logger(__name__)


async def publish_outbox(session: Any, stream: EventStream) -> None:  # noqa: ANN401
    """Run publish outbox."""
    result = await session.execute(
        select(OutboxEvent, Submission.recipient_id)
        .join(Submission, OutboxEvent.submission_id == Submission.id)
        .where(OutboxEvent.status == "pending")
        .order_by(OutboxEvent.created_at)
        .limit(10)
        .with_for_update(of=OutboxEvent, skip_locked=True)
    )

    events = result.all()
    for row, recipient_id in events:
        event = {
            "submission_id": str(row.submission_id),
            "channel": row.channel,
            "recipient_id": recipient_id,
        }

        carrier = getattr(row, "trace_context", None)
        with span(
            SPAN_OUTBOX_PUBLISH,
            {
                "vouch.submission.id": str(row.submission_id),
                "messaging.destination.name": stream.stream_name,
            },
        ):
            if isinstance(carrier, dict) and carrier:
                await stream.produce(event, trace_context=carrier)
            else:
                await stream.produce(event)

        row.status = "published"
        row.published_at = datetime.now(UTC)

        try:
            await publish_sse_event(
                stream.client,
                str(row.submission_id),
                Channel(row.channel),
                SSEEventEnvelope(
                    submission_id=str(row.submission_id),
                    event_type=SSEEventType.QUEUED,
                    stage=InvestigationStage.QUEUED,
                    message="In line to be checked.",
                    recipient=recipient_id,
                ),
            )
        except Exception as exc:
            logger.warning(
                "failed to publish queued SSE event for outbox row",
                extra={
                    "event": "outbox.sse_publish_failed",
                    "component": "api.outbox",
                    "job_id": str(row.id),
                    "submission_id": str(row.submission_id),
                    "channel": row.channel,
                    "error_category": type(exc).__name__,
                },
                exc_info=True,
            )

        with bind_correlation(
            submission_id=str(row.submission_id),
            job_id=str(row.id),
            entry_point="outbox",
        ):
            logger.info(
                "outbox event published",
                extra={
                    "event": "outbox.published",
                    "component": "api.outbox",
                    "job_id": str(row.id),
                    "submission_id": str(row.submission_id),
                    "channel": row.channel,
                    "outcome": "success",
                },
            )
            record_counter(
                "vouch.outbox.events",
                "Outbox events published",
                attributes={"outcome": "success", "channel": row.channel},
            )
    await session.commit()  # noqa: SCT102


async def outbox_worker(stream: EventStream) -> None:
    """Run outbox worker."""
    while True:
        async with SessionLocal() as session:
            await publish_outbox(session, stream)

        await sleep(5)


async def main() -> None:
    """Entrypoint for the relay process that drains the outbox."""
    initialize_observability()
    stream = EventStream(
        redis_url=settings.redis_url,
        stream_name=settings.job_queue_stream_key,
    )

    await outbox_worker(stream)


if __name__ == "__main__":
    asyncio.run(main())
