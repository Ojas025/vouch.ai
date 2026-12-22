import base64
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, Field
from vouch.ingestion import AttachmentMetadata
from vouch.config import settings
from vouch.logger import get_logger

from docling.document_converter import DocumentConverter

logger = get_logger(__name__)


class VLMExtraction(BaseModel):
    text: str = Field(default="", max_length=10000)


@dataclass(frozen=True)
class AttachmentExtraction:
    text: str
    status: str
    used_vlm: bool = False
    error: str | None = None


vlm_client = None

def parse_attachments(attachments: list[AttachmentMetadata]):
    converter = DocumentConverter()
    combined_text = ""

    for attachment in attachments:
        if attachment.file_path is not None:
            try:
                result = converter.convert(attachment.file_path)
                combined_text += f"\n{result.document.export_to_markdown()}"
            except Exception as error:
                logger.warning(
                    "Attachment parsing failed",
                    extra={
                        "event": "attachment.parse_failed",
                        "component": "docling",
                        "error_category": type(error).__name__,
                    },
                )

        else:
            logger.warning("Attachment has no file path", extra={"event": "attachment.path_missing", "component": "docling", "file_name": attachment.file_name})

    return combined_text


async def parse_attachments_with_fallback(
    attachments: list[AttachmentMetadata],
) -> list[AttachmentExtraction]:
    converter = DocumentConverter()
    extracted: list[AttachmentExtraction] = []

    for attachment in attachments:
        if attachment.file_path is None:
            extracted.append(AttachmentExtraction("", "failed", error="attachment path missing"))
            continue

        try:
            result = converter.convert(attachment.file_path)
            text = result.document.export_to_markdown()
        except Exception as error:
            logger.warning(
                "Attachment parsing failed",
                extra={
                    "event": "attachment.parse_failed",
                    "component": "docling",
                    "error_category": type(error).__name__,
                },
            )
            extracted.append(AttachmentExtraction("", "failed", error=type(error).__name__))
            continue

        if (
            attachment.mime_type in {"application/pdf", "image/png", "image/jpeg"}
            and len(text.strip()) < settings.artifact_min_text_chars
        ):
            try:
                fallback = await _extract_with_vlm(attachment)
                if fallback.strip():
                    extracted.append(AttachmentExtraction(fallback, "processed", used_vlm=True))
                    continue
            except Exception as error:
                logger.warning(
                    "VLM attachment fallback failed",
                    extra={
                        "event": "attachment.vlm_failed",
                        "component": "docling",
                        "error_category": type(error).__name__,
                    },
                )
                extracted.append(AttachmentExtraction(text, "incomplete", error=type(error).__name__))
                continue

            extracted.append(AttachmentExtraction(text, "incomplete"))
            continue

        extracted.append(AttachmentExtraction(text, "processed"))

    return extracted


async def _extract_with_vlm(attachment: AttachmentMetadata) -> str:
    global vlm_client
    if vlm_client is None:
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
    response = await vlm_client.ainvoke([
        HumanMessage(content=[
            {"type": "text", "text": "Extract relevant text and visible facts from this artifact."},
            block,
        ])
    ])
    return response.text if isinstance(response, VLMExtraction) else str(response)


async def _read_bytes(path: Path | None) -> bytes:
    if path is None:
        raise ValueError("attachment path missing")
    return path.read_bytes()
