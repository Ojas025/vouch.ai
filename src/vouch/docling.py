"""Provide the docling module."""

import asyncio
import base64
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from docling.document_converter import DocumentConverter
from pydantic import BaseModel, Field
from redis.asyncio.client import Redis

from vouch.api.models import InvestigationStage, SSEEventEnvelope, SSEEventType
from vouch.config import settings
from vouch.events import publish_sse_event
from vouch.ingestion import AttachmentMetadata, Channel
from vouch.logger import get_logger

logger = get_logger(__name__)


class VLMExtraction(BaseModel):
    """Represent VLMExtraction."""

    text: str = Field(default="", max_length=10000)


@dataclass(frozen=True)
class AttachmentExtraction:
    """Represent AttachmentExtraction."""

    text: str
    status: str
    used_vlm: bool = False
    error: str | None = None


vlm_client = None


def parse_attachments(attachments: list[AttachmentMetadata]) -> Any:  # noqa: ANN401
    """Run parse attachments."""
    converter = DocumentConverter()
    combined_text = ""

    for attachment in attachments:
        if attachment.file_path is not None:
            try:
                result = converter.convert(attachment.file_path)
                combined_text += f"\n{result.document.export_to_markdown()}"
            except Exception as error:  # noqa: BLE001
                logger.warning(
                    "Attachment parsing failed",
                    extra={
                        "event": "attachment.parse_failed",
                        "component": "docling",
                        "error_category": type(error).__name__,
                    },
                )

        else:
            logger.warning(
                "Attachment has no file path",
                extra={
                    "event": "attachment.path_missing",
                    "component": "docling",
                    "file_name": attachment.file_name,
                },
            )

    return combined_text


async def parse_attachments_with_fallback(  # noqa: C901
    attachments: list[AttachmentMetadata],
    redis: Redis | None = None,
    submission_id: str | None = None,
    investigation_id: str | None = None,
    channel: Channel | None = None,
    recipient_id: str | None = None,
) -> list[AttachmentExtraction]:
    """Run parse attachments with fallback."""
    converter = DocumentConverter()
    extracted: list[AttachmentExtraction] = []

    for attachment in attachments:
        if attachment.file_path is None:
            extracted.append(AttachmentExtraction("", "failed", error="attachment path missing"))
            continue

        file_label = attachment.file_name or "attachment"
        if redis is not None and submission_id is not None and channel is not None:
            await publish_sse_event(
                redis,
                submission_id,
                channel,
                SSEEventEnvelope(
                    submission_id=submission_id,
                    investigation_id=investigation_id,
                    event_type=SSEEventType.ARTIFACT_PROGRESS,
                    stage=InvestigationStage.ARTIFACTS,
                    message=f"Reading {file_label}…",
                    details={
                        "artifact_id": attachment.artifact_id,
                        "status": "parsing",
                        "used_vlm": False,
                    },
                    recipient=recipient_id,
                ),
            )

        try:
            result = converter.convert(attachment.file_path)
            text = result.document.export_to_markdown()
        except Exception as error:  # noqa: BLE001
            logger.warning(
                "Attachment parsing failed",
                extra={
                    "event": "attachment.parse_failed",
                    "component": "docling",
                    "error_category": type(error).__name__,
                },
            )
            extracted.append(AttachmentExtraction("", "failed", error=type(error).__name__))
            if redis is not None and submission_id is not None and channel is not None:  # noqa: SCT101
                await publish_sse_event(
                    redis,
                    submission_id,
                    channel,
                    SSEEventEnvelope(
                        submission_id=submission_id,
                        investigation_id=investigation_id,
                        event_type=SSEEventType.ARTIFACT_PROGRESS,
                        stage=InvestigationStage.ARTIFACTS,
                        message=f"Couldn't read {file_label}.",
                        details={
                            "artifact_id": attachment.artifact_id,
                            "status": "failed",
                            "used_vlm": False,
                        },
                        recipient=recipient_id,
                    ),
                )
            continue  # noqa: SCT102

        if (
            attachment.mime_type in {"application/pdf", "image/png", "image/jpeg"}
            and len(text.strip()) < settings.artifact_min_text_chars
        ):
            if redis is not None and submission_id is not None and channel is not None:
                await publish_sse_event(
                    redis,
                    submission_id,
                    channel,
                    SSEEventEnvelope(
                        submission_id=submission_id,
                        investigation_id=investigation_id,
                        event_type=SSEEventType.ARTIFACT_PROGRESS,
                        stage=InvestigationStage.ARTIFACTS,
                        message=f"Taking a closer visual look at {file_label}…",
                        details={
                            "artifact_id": attachment.artifact_id,
                            "status": "parsing",
                            "used_vlm": True,
                        },
                        recipient=recipient_id,
                    ),
                )
            try:  # noqa: SCT102
                fallback = await _extract_with_vlm(attachment)
                if fallback.strip():
                    extracted.append(AttachmentExtraction(fallback, "processed", used_vlm=True))
                    if redis is not None and submission_id is not None and channel is not None:  # noqa: SCT101
                        await publish_sse_event(
                            redis,
                            submission_id,
                            channel,
                            SSEEventEnvelope(
                                submission_id=submission_id,
                                investigation_id=investigation_id,
                                event_type=SSEEventType.ARTIFACT_PROGRESS,
                                stage=InvestigationStage.ARTIFACTS,
                                message=f"Finished reading {file_label}.",
                                details={
                                    "artifact_id": attachment.artifact_id,
                                    "status": "processed",
                                    "used_vlm": True,
                                },
                                recipient=recipient_id,
                            ),
                        )
                    continue  # noqa: SCT102
            except Exception as error:  # noqa: BLE001
                logger.warning(
                    "VLM attachment fallback failed",
                    extra={
                        "event": "attachment.vlm_failed",
                        "component": "docling",
                        "error_category": type(error).__name__,
                    },
                )
                extracted.append(
                    AttachmentExtraction(text, "incomplete", error=type(error).__name__)
                )
                continue

            extracted.append(AttachmentExtraction(text, "incomplete"))
            continue

        extracted.append(AttachmentExtraction(text, "processed"))
        if redis is not None and submission_id is not None and channel is not None:  # noqa: SCT101
            await publish_sse_event(
                redis,
                submission_id,
                channel,
                SSEEventEnvelope(
                    submission_id=submission_id,
                    investigation_id=investigation_id,
                    event_type=SSEEventType.ARTIFACT_PROGRESS,
                    stage=InvestigationStage.ARTIFACTS,
                    message=f"Finished reading {file_label}.",
                    details={
                        "artifact_id": attachment.artifact_id,
                        "status": "processed",
                        "used_vlm": False,
                    },
                    recipient=recipient_id,
                ),
            )

    return extracted


async def _extract_with_vlm(attachment: AttachmentMetadata) -> str:
    global vlm_client
    if vlm_client is None:  # noqa: SCT101
        from langchain_core.messages import HumanMessage

        from vouch.agents.llm import Capability, LLMClient, LLMProfile

        vlm_client = LLMClient(
            LLMProfile(
                model=settings.vlm_model or settings.llm_model,
                base_url=settings.vlm_base_url or settings.llm_base_url,
                api_key=settings.vlm_api_key_env,
                capabilities=[Capability.VISION, Capability.JSON_SCHEMA],
                output_model=VLMExtraction,
            ),
            output_model=VLMExtraction,
        )
    else:
        from langchain_core.messages import HumanMessage

    data = await _read_bytes(attachment.file_path)
    encoded = base64.b64encode(data).decode("ascii")
    data_uri = f"data:{attachment.mime_type};base64,{encoded}"
    block_type = "image_url" if attachment.mime_type.startswith("image/") else "file"
    block = (
        {"type": block_type, "image_url": {"url": data_uri}}
        if block_type == "image_url"
        else {"type": block_type, "file": {"file_data": data_uri, "filename": attachment.file_name}}
    )
    response = await vlm_client.ainvoke(
        [
            HumanMessage(
                content=[
                    {
                        "type": "text",
                        "text": "Extract relevant text and visible facts from this artifact.",
                    },
                    block,
                ]
            )
        ]
    )
    return response.text if isinstance(response, VLMExtraction) else str(response)  # noqa: SCT103


async def _read_bytes(path: Path | None) -> bytes:
    if path is None:
        raise ValueError("attachment path missing")

    return await asyncio.to_thread(path.read_bytes)
