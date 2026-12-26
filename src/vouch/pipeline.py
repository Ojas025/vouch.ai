"""Provide the pipeline module."""

import asyncio
from time import perf_counter
from typing import Any
from uuid import UUID

from langgraph.errors import GraphRecursionError
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy import update

from vouch.agents.models import InvestigationState, SynthesisOutput
from vouch.api.models import InvestigationStage, SSEEventEnvelope, SSEEventType
from vouch.context import WorkerContext
from vouch.db.models import Artifacts
from vouch.docling import parse_attachments_with_fallback
from vouch.downloader import download_media
from vouch.events import publish_sse_event
from vouch.ingestion import Channel, IncomingMessage
from vouch.investigation import ExecutionOutcome, InvestigationOutput
from vouch.logger import get_logger
from vouch.metrics import record_counter, record_duration
from vouch.observability.context import bind_correlation
from vouch.observability.spans import SPAN_INVESTIGATION_FANOUT, span
from vouch.preprocessing.adapter import adapt
from vouch.preprocessing.models import CanonicalMessage, Modality
from vouch.preprocessing.preprocess import extract_entities_using_llm, preprocess
from vouch.utils import retry

logger = get_logger(__name__)


@retry(max_attempts=3)
async def investigate(
    submission_id: UUID,
    investigation_id: UUID,
    graph: CompiledStateGraph,  # ty: ignore[missing-type-argument]
    msg: CanonicalMessage,
    recipient_id: str | None = None,
) -> SynthesisOutput | None:
    """Run investigate."""
    snapshot = await graph.aget_state(
        {
            "configurable": {"thread_id": str(investigation_id)},
            "recursion_limit": 30,
        }
    )

    state: InvestigationState | None = None

    if not snapshot.values:
        logger.info(
            "Initializing new investigation",
            extra={"event": "investigation.init", "investigation_id": str(investigation_id)},
        )
        request_context = msg.text_forms.confusable_skeleton
        modalities = sorted(
            {
                modality.value
                for modality in msg.modalities.values()
                if modality in {Modality.DOCUMENT, Modality.IMAGE}
            }
        )
        if modalities:
            request_context += f"\n\nAttachment modalities: {', '.join(modalities)}"
        if msg.entities:  # noqa: SCT102
            entity_context = ", ".join(
                f"{entity.type.value}={entity.normalized_value or entity.extracted_value}"
                for entity in msg.entities
            )
            request_context += f"\nExtracted entities: {entity_context}"

        state = {
            "investigation_id": investigation_id,
            "submission_id": submission_id,
            "recipient_id": recipient_id,
            "task_plan": None,
            "orchestrator_node_execution_id": None,
            "hypotheses": [],
            "accepted_evidences": [],
            "verifier_assessments": [],
            "worker_results": [],
            "drafts": [],
            "verdict": None,
            "synthesis": None,
            "exhausted": None,
            "inconclusive": False,
            "original_request": request_context,
            "iterations": 0,
            "stage": "orchestration",
        }

    elif snapshot.next:
        logger.info(
            "Resuming investigation from checkpoint",
            extra={
                "event": "investigation.resume",
                "investigation_id": str(investigation_id),
                "checkpoint_state": snapshot.next,
            },
        )
        state = None
    else:
        logger.info(
            "investigation already completed",
            extra={
                "event": "investigation.already_done",
                "investigation_id": str(investigation_id),
            },
        )
        return None

    try:
        # persist in db with investigation_id & status
        result = await asyncio.wait_for(
            graph.ainvoke(
                state,
                config={
                    "configurable": {"thread_id": str(investigation_id)},
                    "recursion_limit": 30,
                },
                durability="sync",
            ),
            timeout=180,
        )

        return SynthesisOutput.model_validate(result)

    except (GraphRecursionError, TimeoutError) as e:
        logger.error(
            "Investigation failed due to recursion or timeout",
            extra={
                "event": "investigation.failed",
                "investigation_id": str(investigation_id),
                "error": str(e),
            },
        )

        return SynthesisOutput(
            response="Investigation failed due to recursion or timeout",
            decision="inconclusive",
        )


async def run(
    ctx: WorkerContext,
    graph: CompiledStateGraph,  # ty: ignore[missing-type-argument]
    channel: Channel,
    submission_id: UUID,
    investigation_id: UUID,
    payload: Any,  # noqa: ANN401
    recipient_id: str | None = None,
) -> InvestigationOutput:
    """Run run."""
    started = perf_counter()

    with bind_correlation(
        submission_id=str(submission_id),
        investigation_id=str(investigation_id),
        entry_point="pipeline",
    ):
        try:
            with span(SPAN_INVESTIGATION_FANOUT, {"vouch.investigation.id": str(investigation_id)}):
                result = await _run(
                    ctx,
                    graph,
                    channel,
                    submission_id,
                    investigation_id,
                    payload,
                    recipient_id=recipient_id,
                )
            record_counter(  # noqa: SCT102
                "vouch.investigations",
                "Investigations processed",
                attributes={"outcome": "completed"},
            )
            return result  # noqa: SCT103
        except Exception:
            record_counter(
                "vouch.investigations", "Investigations processed", attributes={"outcome": "failed"}
            )
            raise
        finally:
            record_duration(
                "vouch.investigation.duration",
                "Investigation processing duration",
                (perf_counter() - started) * 1000,
            )


async def _run(
    ctx: WorkerContext,
    graph: CompiledStateGraph,  # ty: ignore[missing-type-argument]
    channel: Channel,
    submission_id: UUID,
    investigation_id: UUID,
    payload: Any,  # noqa: ANN401
    recipient_id: str | None = None,
) -> InvestigationOutput:
    # adapt to IncomingMessage
    msg: IncomingMessage = adapt(channel, str(submission_id), str(investigation_id), payload)

    # preprocessing
    canonical_msg: CanonicalMessage = preprocess(msg)

    # - download media
    await download_media(
        ctx.session_factory, msg, canonical_msg, redis=ctx.redis, recipient_id=recipient_id
    )

    processable_media = [
        media
        for media in msg.media
        if media.file_path is not None and media.kind in {Modality.DOCUMENT, Modality.IMAGE}
    ]
    attachment_results = await parse_attachments_with_fallback(
        processable_media,
        redis=ctx.redis,
        submission_id=str(submission_id),
        investigation_id=str(investigation_id),
        channel=channel,
        recipient_id=recipient_id,
    )
    attachment_text = "\n".join(result.text for result in attachment_results if result.text)

    async with ctx.session_factory() as session, session.begin():
        for media, result in zip(processable_media, attachment_results, strict=True):
            if media.artifact_id is None:
                continue
            await session.execute(  # noqa: SCT102
                update(Artifacts)
                .where(Artifacts.artifact_id == UUID(media.artifact_id))
                .values(status=result.status, failure_reason=result.error)
            )

    for media in processable_media:
        if media.file_path is not None:
            media.file_path.unlink(missing_ok=True)

    # - llm-based extraction
    extraction_text = "\n".join(
        filter(None, [canonical_msg.text_forms.format_stripped_text, attachment_text])
    )
    if extraction_text:
        await extract_entities_using_llm(extraction_text, canonical_msg)

    entity_counts: dict[str, int] = {}
    for entity in canonical_msg.entities:
        key = entity.type.value
        entity_counts[key] = entity_counts.get(key, 0) + 1
    if entity_counts or processable_media:  # noqa: SCT102
        summary = ", ".join(f"{count} {kind}" for kind, count in sorted(entity_counts.items()))
        await publish_sse_event(
            ctx.redis,
            str(submission_id),
            channel,
            SSEEventEnvelope(
                submission_id=str(submission_id),
                investigation_id=str(investigation_id),
                event_type=SSEEventType.PROCESSING,
                stage=InvestigationStage.EXTRACTED,
                message=f"Spotted {summary} to review."
                if summary
                else f"Prepared {len(processable_media)} file(s) to review.",
                details={
                    "entity_counts": entity_counts,
                    "attachment_count": len(processable_media),
                },
                recipient=recipient_id,
            ),
        )

    try:
        # agentic reasoning
        # parallel fan-out
        # fan-in: single ledger writer
        result = await investigate(
            submission_id, investigation_id, graph, canonical_msg, recipient_id=recipient_id
        )

        if result is None:
            # Fetch investigation result from the database if already completed
            raise ValueError(
                f"Investigation {investigation_id} has already been completed or is in an invalid state."
            )

        return InvestigationOutput(
            synthesis=result,
            submission_id=submission_id,
            investigation_id=investigation_id,
            channel=channel,
            status=ExecutionOutcome.COMPLETED,
        )

    except Exception:
        raise
