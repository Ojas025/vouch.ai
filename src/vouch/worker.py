"""Provide the worker module."""

import asyncio
import json
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from dotenv import load_dotenv
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel, ValidationError
from redis import RedisError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vouch import pipeline
from vouch.agents.agents import build_graph
from vouch.api.ingestion import decode_submission_payload
from vouch.api.models import InvestigationStage, SSEEventEnvelope, SSEEventType
from vouch.config import settings
from vouch.context import WorkerContext, init_worker_context
from vouch.db.models import Investigations, Submission
from vouch.events import publish_sse_event
from vouch.ingestion import Channel
from vouch.investigation import (
    ExecutionOutcome,
    InvalidLease,
    InvestigationOutput,
    complete_investigation,
    handle_failure,
)
from vouch.lease import LeaseKeeper
from vouch.logger import get_logger
from vouch.metrics import record_counter, record_duration
from vouch.observability.bootstrap import initialize_observability
from vouch.observability.context import bind_correlation
from vouch.observability.propagation import extract_trace_context
from vouch.observability.spans import SPAN_JOB_PROCESS, span
from vouch.response import send_response_message
from vouch.tools.tools.entity import aclose as close_entity_client
from vouch.utils import uuid7

"""
Idempotency - A worker can process -> crash before XACK
"""
load_dotenv()

logger = get_logger(__name__)


class Investigation(BaseModel):
    """Represent Investigation."""

    investigation_id: UUID
    submission_id: UUID
    payload: dict  # ty: ignore[missing-type-argument]
    sha256_digest: str
    reason: Literal["initial", "manual"] = "initial"
    status: str = "received"
    attempts: int = 0
    max_attempts: int
    not_before: datetime | None = None

    lease_owner: str | None = None
    lease_expires_at: datetime | None = None
    lease_renewed_at: datetime | None = None
    fencing_token: int

    result: dict | None = None  # ty: ignore[missing-type-argument]
    last_error: str | None = None


QueueEvent = Mapping[str, Any]


async def get_or_create_investigation(
    session_factory: async_sessionmaker[AsyncSession], submission_id: str
) -> Any:  # noqa: ANN401
    """Create new Investigation or fetch existing under partial unique index."""
    async with session_factory() as session, session.begin():
        submission = (
            await session.execute(
                select(Submission.payload, Submission.sha256_digest).where(
                    Submission.id == submission_id
                )
            )
        ).one_or_none()

        if submission is None:
            raise RuntimeError("Persisted submission not found")

        investigation = (
            await session.execute(
                insert(Investigations)
                .values(
                    submission_id=submission_id,
                    status="received",
                    reason="initial",
                    attempts=0,
                    payload=submission.payload,
                    sha256_digest=submission.sha256_digest,
                )
                .on_conflict_do_nothing(
                    index_elements=["submission_id"], index_where=Investigations.reason == "initial"
                )
                .returning(Investigations)
            )
        ).scalar_one_or_none()

        is_duplicate = False

        if investigation is None:
            # Investigation already exists
            investigation = (
                await session.execute(
                    select(Investigations).where(
                        Investigations.submission_id == submission_id,
                        Investigations.reason == "initial",
                    )
                )
            ).scalar_one()

            is_duplicate = True

    return investigation, is_duplicate


class LeaseAcquisitionFailed(Exception):  # noqa: N818
    """Represent LeaseAcquisitionFailed."""

    def __init__(self, message: str) -> None:
        """Initialize the   init   instance."""
        self.message = message
        super().__init__(message)


class Worker:
    """Represent Worker."""

    def __init__(self, ctx: WorkerContext, graph: CompiledStateGraph[Any], worker_id: UUID) -> None:
        """Initialize the   init   instance."""
        self.ctx = ctx
        self.graph = graph
        self.worker_id = worker_id

        self.last_recovery = time.monotonic()

    async def run(self) -> None:
        """Implement the run operation."""
        while True:
            try:
                results = await self.ctx.stream.consume(
                    settings.job_queue_group_name, str(self.worker_id), 10
                )

                # XREADGROUP replies with a (stream_name, entries) pair per stream.
                for _, messages in results:
                    await self.handle_messages(messages)

                now = time.monotonic()

                if now - self.last_recovery >= settings.recovery_interval:
                    async for messages, _deleted_ids in self.ctx.stream.recover(
                        settings.job_queue_group_name,
                        str(self.worker_id),
                        min_idle_ms=60_000,
                        count=10,
                    ):
                        if messages:
                            await self.handle_messages(messages)

                    self.last_recovery = now

            except RedisError as r:
                logger.error(
                    "Redis worker operation failed",
                    extra={
                        "event": "worker.redis_error",
                        "component": "worker",
                        "error_category": type(r).__name__,
                    },
                    exc_info=True,
                )
                await asyncio.sleep(2)

    async def handle_messages(self, messages: Any) -> None:  # noqa: C901, ANN401
        """Implement the handle messages operation."""
        for message_id, fields in messages:
            try:
                event = json.loads(fields["data"])

                outcome, result = await self.process_job(message_id, event)

                match outcome:
                    case ExecutionOutcome.COMPLETED:
                        if result is None:
                            raise RuntimeError("Completed investigation has no response result")

                        if event["channel"] != Channel.WEB.value:
                            await send_response_message(
                                self.ctx.session_factory,
                                result.submission_id,
                                result.synthesis.response,
                                self.ctx.adapters[event["channel"]],
                            )

                        # acknowledge completion
                        logger.info(
                            "Job completed",
                            extra={
                                "event": "job.completed",
                                "component": "worker",
                                "job_id": message_id,
                                "outcome": "completed",
                            },
                        )

                    case ExecutionOutcome.RETRY:
                        # nack -> scheduled for retry -> xautoclaim picks it up
                        logger.warning(
                            "Job scheduled for retry",
                            extra={
                                "event": "job.retry_scheduled",
                                "component": "worker",
                                "job_id": message_id,
                                "outcome": "retry",
                            },
                        )
                        await self.ctx.stream.nack(settings.job_queue_group_name, message_id)
                        record_counter(
                            "vouch.jobs.retries",
                            "Jobs scheduled for retry",
                            attributes={"outcome": "retry"},
                        )

                        continue

                    case ExecutionOutcome.DEAD:
                        if event["channel"] != Channel.WEB.value:
                            await send_response_message(
                                self.ctx.session_factory,
                                UUID(str(event["submission_id"])),
                                "There was an error processing your submission\nApologies for the inconvenience. Please contact support.",
                                self.ctx.adapters[event["channel"]],
                            )

                        # dead-letter -> acknowledge
                        logger.warning(
                            "Job exhausted retries",
                            extra={
                                "event": "job.dead",
                                "component": "worker",
                                "job_id": message_id,
                                "outcome": "dead",
                            },
                        )
                        record_counter(
                            "vouch.jobs.retries",
                            "Jobs scheduled for retry",
                            attributes={"outcome": "dead"},
                        )

                await self.ctx.stream.ack(settings.job_queue_group_name, message_id)

            except (ValidationError, json.JSONDecodeError) as e:
                logger.error(
                    "malformed payload from redis stream",
                    extra={
                        "event": "job.malformed_payload",
                        "component": "worker",
                        "worker_id": self.worker_id,
                        "error_category": type(e).__name__,
                    },
                )

                # dead-letter -> ack
                await self.ctx.stream.ack(settings.job_queue_group_name, message_id)

                continue

            except InvalidLease:
                logger.warning(
                    "Investigation lease lost; leaving message pending",
                    extra={
                        "event": "job.lease_lost",
                        "component": "worker",
                        "worker_id": self.worker_id,
                        "message_id": message_id,
                    },
                )
                continue

            except LeaseAcquisitionFailed:
                logger.info(
                    "Lease unavailable; leaving message pending",
                    extra={
                        "event": "job.lease_unavailable",
                        "component": "worker",
                        "worker_id": self.worker_id,
                        "message_id": message_id,
                    },
                )
                continue

            except Exception as e:
                logger.error(
                    "job handler failed",
                    extra={
                        "event": "job.failed",
                        "component": "worker",
                        "worker_id": self.worker_id,
                        "error_category": type(e).__name__,
                        "outcome": "failure",
                    },
                    exc_info=True,
                )
                continue

    async def process_job(  # noqa: C901,PLR0912,PLR0915
        self, message_id: str, event: QueueEvent
    ) -> tuple[ExecutionOutcome, InvestigationOutput | None]:
        """Implement the process job operation."""
        parent = extract_trace_context(event)

        logger.info(
            "job claimed",
            extra={
                "event": "job.started",
                "component": "worker",
                "worker_id": self.worker_id,
            },
        )

        started = time.perf_counter()
        try:
            with (
                bind_correlation(
                    submission_id=str(event.get("submission_id")),
                    job_id=message_id,
                    entry_point="worker",
                ),
                span(SPAN_JOB_PROCESS, context=parent),
            ):
                investigation, _is_duplicate = await get_or_create_investigation(
                    self.ctx.session_factory,
                    event["submission_id"],
                )

                # Validate into pydantic model
                investigation = Investigation(
                    investigation_id=investigation.investigation_id,
                    submission_id=investigation.submission_id,
                    payload=decode_submission_payload(investigation.payload),
                    sha256_digest=investigation.sha256_digest,
                    reason="initial",
                    status=investigation.status,
                    attempts=investigation.attempts or 0,
                    max_attempts=investigation.max_attempts or 3,
                    not_before=investigation.not_before,
                    lease_owner=str(investigation.lease_owner)
                    if investigation.lease_owner
                    else None,
                    lease_expires_at=investigation.lease_expires_at,
                    lease_renewed_at=investigation.lease_renewed_at,
                    fencing_token=investigation.fencing_token,
                    result=investigation.result,
                    last_error=investigation.last_error,
                )

                # Already-final investigations can never re-acquire a lease;
                # ack and drop so redelivery stops looping on this message.
                if investigation.status == "completed":
                    logger.info(
                        "redelivered job already terminal; acking",
                        extra={
                            "event": "job.already_terminal",
                            "component": "worker",
                            "worker_id": self.worker_id,
                            "status": investigation.status,
                        },
                    )
                    if investigation.result is None:  # noqa: SCT101
                        raise RuntimeError("Completed investigation has no persisted result")
                    return ExecutionOutcome.COMPLETED, InvestigationOutput.model_validate(  # noqa: SCT102
                        investigation.result
                    )

                if (
                    investigation.status == "dead"
                    or investigation.attempts >= investigation.max_attempts
                ):
                    logger.info(
                        "redelivered job already terminal; acking",
                        extra={
                            "event": "job.already_terminal",
                            "component": "worker",
                            "worker_id": self.worker_id,
                            "status": investigation.status,
                        },
                    )
                    return ExecutionOutcome.DEAD, None

                # Acquire lease
                lease = await self.ctx.leases.acquire(
                    investigation.investigation_id, self.worker_id
                )
                if lease is None:
                    raise LeaseAcquisitionFailed(
                        f"Lease could not be acquired for worker - {self.worker_id}"
                    )

                keeper = LeaseKeeper(self.ctx.leases, lease)

                keeper.start()

                recipient_id = event.get("recipient_id")
                channel = Channel(event["channel"])
                attempt_no = investigation.attempts + 1

                await publish_sse_event(
                    self.ctx.redis,
                    str(investigation.submission_id),
                    channel,
                    SSEEventEnvelope(
                        submission_id=str(investigation.submission_id),
                        investigation_id=str(investigation.investigation_id),
                        event_type=SSEEventType.PROCESSING,
                        stage=InvestigationStage.RETRYING
                        if attempt_no > 1
                        else InvestigationStage.STARTED,
                        message="Trying again after a hiccup."
                        if attempt_no > 1
                        else "Starting your check.",
                        details={
                            "attempt": attempt_no,
                            "max_attempts": investigation.max_attempts,
                        },
                        recipient=recipient_id,
                    ),
                )

                processing = None
                wait_for_loss = None

                try:
                    processing = asyncio.create_task(
                        pipeline.run(
                            ctx=self.ctx,
                            graph=self.graph,
                            channel=channel,
                            submission_id=investigation.submission_id,
                            investigation_id=investigation.investigation_id,
                            payload=investigation.payload,
                            recipient_id=recipient_id,
                        )
                    )

                    wait_for_loss = asyncio.create_task(keeper.wait_for_loss())

                    done, _ = await asyncio.wait(
                        [processing, wait_for_loss], return_when=asyncio.FIRST_COMPLETED
                    )

                    if wait_for_loss in done:
                        # lease renewal failed
                        processing.cancel()

                        await asyncio.gather(processing, return_exceptions=True)

                        raise InvalidLease(
                            f"Lease lost during processing for worker - {self.worker_id}"
                        )

                    try:
                        result: InvestigationOutput = await processing

                    except Exception as e:
                        logger.exception("Pipeline execution failed")
                        outcome = await handle_failure(
                            str(e), keeper.lease, 10.0, self.ctx.session_factory
                        )
                        is_dead = outcome == ExecutionOutcome.DEAD
                        await publish_sse_event(
                            self.ctx.redis,
                            str(investigation.submission_id),
                            channel,
                            SSEEventEnvelope(
                                submission_id=str(investigation.submission_id),
                                investigation_id=str(investigation.investigation_id),
                                event_type=SSEEventType.FAILED,
                                stage=InvestigationStage.FAILED
                                if is_dead
                                else InvestigationStage.RETRYING,
                                message="We couldn't finish checking this submission."
                                if is_dead
                                else "Hit a snag — retrying.",
                                details={
                                    "outcome": outcome.value,
                                    "terminal": is_dead,
                                    "attempt": attempt_no,
                                    "max_attempts": investigation.max_attempts,
                                    "error_type": type(e).__name__,
                                },
                                recipient=recipient_id,
                            ),
                        )

                    else:
                        if not isinstance(self.graph.checkpointer, AsyncPostgresSaver):
                            raise RuntimeError("Checkpointer is not initialized")

                        outcome = await complete_investigation(
                            result, keeper.lease, self.ctx.session_factory
                        )

                        await self.graph.checkpointer.adelete_thread(
                            str(investigation.investigation_id)
                        )

                        await publish_sse_event(
                            self.ctx.redis,
                            str(investigation.submission_id),
                            channel,
                            SSEEventEnvelope(
                                submission_id=str(investigation.submission_id),
                                investigation_id=str(investigation.investigation_id),
                                event_type=SSEEventType.COMPLETED,
                                stage=InvestigationStage.COMPLETED,
                                message=result.synthesis.response,
                                details={"decision": result.synthesis.decision},
                                recipient=recipient_id,
                            ),
                        )

                    record_counter(
                        "vouch.jobs", "Jobs processed", attributes={"outcome": outcome.value}
                    )
                    record_duration(
                        "vouch.job.duration",
                        "Job processing duration",
                        (time.perf_counter() - started) * 1000,
                    )
                    return outcome, result if outcome == ExecutionOutcome.COMPLETED else None  # noqa: SCT103

                finally:
                    if processing and not processing.done():
                        processing.cancel()

                    if wait_for_loss and not wait_for_loss.done():
                        wait_for_loss.cancel()

                    await asyncio.gather(*[processing, wait_for_loss], return_exceptions=True)

                    await keeper.stop()

        except ValidationError as e:
            logger.error(
                "malformed payload from redis stream",
                extra={
                    "event": "job.malformed_payload",
                    "component": "worker",
                    "worker_id": self.worker_id,
                    "error_category": type(e).__name__,
                },
            )
            raise

        except Exception as e:
            logger.error(
                "job handler failed",
                extra={
                    "event": "job.failed",
                    "component": "worker",
                    "worker_id": self.worker_id,
                    "error_category": type(e).__name__,
                    "outcome": "failure",
                },
                exc_info=True,
            )
            raise


class WorkerPool:
    """Represent WorkerPool."""

    def __init__(self, ctx: WorkerContext, graph: CompiledStateGraph, total_workers: int) -> None:  # ty: ignore[missing-type-argument]
        """Initialize the   init   instance."""
        self.ctx = ctx
        self.graph = graph
        self.total_workers = total_workers

    async def run(self) -> None:
        """Implement the run operation."""
        workers = [
            Worker(worker_id=uuid7(), ctx=self.ctx, graph=self.graph)
            for i in range(self.total_workers)
        ]

        await asyncio.gather(*(worker.run() for worker in workers))


async def main() -> None:
    """Entrypoint for the consumer pool. The group must exist before XREADGROUP."""
    initialize_observability()

    ctx = await init_worker_context()

    graph = await build_graph(ctx)

    try:
        await ctx.stream.ensure_group(settings.job_queue_group_name)

        await WorkerPool(
            ctx=ctx,
            graph=graph,
            total_workers=settings.worker_count,
        ).run()

    finally:
        await close_entity_client()
        await ctx.http_client.aclose()
        await ctx.stream.close()


if __name__ == "__main__":
    asyncio.run(main())
