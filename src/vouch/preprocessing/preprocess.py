"""Normalizes raw input user message for handling unicode trickeries and a stable cache representation.

1. NFKC Normalization
2. Strip zero-width characters
3. Homoglyph / confusable folding
4. Entity extraction using regex (phone numbers, upi id, etc.)
5. Store in cache
"""

import unicodedata
from typing import Any

from disarm import Text
from langchain_core.messages import SystemMessage
from pydantic import BaseModel, Field
from pydantic_core import PydanticSerializationError

from vouch.agents.llm import Capability, LLMClient, LLMProfile
from vouch.agents.registry import PROMPTS_DIR
from vouch.agents.utils import load_prompt
from vouch.config import settings
from vouch.ingestion import IncomingMessage
from vouch.logger import get_logger
from vouch.preprocessing.entities import extract_entities, normalize_entity
from vouch.preprocessing.models import CanonicalMessage, ExtractedEntity, Modality, TextForms

logger = get_logger(__name__)


class ExtractorOutput(BaseModel):
    """Represent ExtractorOutput."""

    entities: list[ExtractedEntity] = Field(
        default_factory=list,
        max_length=50,
        description="Unique entities extracted from the input text",
    )


entity_extractor = LLMClient(
    LLMProfile(
        model=settings.llm_model,
        api_key=settings.llm_api_key_env,
        base_url=settings.llm_base_url or None,
        capabilities=[Capability.JSON_SCHEMA, Capability.VISION],
    ),
    output_model=ExtractorOutput,
)


async def extract_entities_using_llm(text: str, canonical_msg: CanonicalMessage) -> Any:  # noqa: ANN401
    """Run extract entities using llm."""
    try:
        obtained_entities = [
            entity.model_dump_json(indent=2)
            for entity in canonical_msg.entities
            if isinstance(entity, BaseModel)
        ]

        prompt = load_prompt(
            PROMPTS_DIR / "entity_extractor.prompt.md",
            text=text,
            obtained_entities=obtained_entities,
        )

        response = await entity_extractor.ainvoke([SystemMessage(content=prompt)])

        output = (
            response
            if isinstance(response, ExtractorOutput)
            else ExtractorOutput.model_validate(response)
        )
        known = {
            (
                entity.type,
                entity.normalized_value or normalize_entity(entity.type, entity.extracted_value),
            )
            for entity in canonical_msg.entities
        }

        for entity in output.entities:
            if entity.extracted_value not in text:
                continue

            entity.normalized_value = normalize_entity(entity.type, entity.extracted_value)
            entity.extractor_name = "llm"
            key = (entity.type, entity.normalized_value)
            if key not in known:
                canonical_msg.entities.append(entity)
                known.add(key)

        return output.model_dump()

    except PydanticSerializationError:
        logger.exception(
            "Entity serialization failed",
            extra={
                "event": "preprocess.entity_serialization_failed",
                "component": "preprocessing",
                "outcome": "failure",
            },
        )
        raise
    except Exception as e:
        logger.exception(
            "LLM entity extraction failed",
            extra={
                "event": "preprocess.entity_extraction_failed",
                "component": "preprocessing",
                "error_category": type(e).__name__,
                "outcome": "failure",
            },
        )
        raise


def get_media_kind(file_name: str, mime_type: str) -> Modality:
    """Run get media kind."""
    is_apk = (
        file_name.lower().endswith(".apk") or mime_type == "application/vnd.android.package-archive"
    )

    if is_apk:
        return Modality.APK

    if mime_type.startswith("image/"):
        return Modality.IMAGE

    if mime_type in {
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    } or file_name.lower().endswith((".pdf", ".docx")):
        return Modality.DOCUMENT

    return Modality.UNKNOWN


def preprocess(msg: IncomingMessage) -> CanonicalMessage:
    """Run preprocess."""
    processed_text = TextForms(raw_text=msg.text)

    # NFKC Normalization
    processed_text.nfkc_text = unicodedata.normalize("NFKC", processed_text.raw_text)

    # Strip invisible unicode codepoints
    processed_text.format_stripped_text = "".join(
        ch for ch in processed_text.nfkc_text if unicodedata.category(ch)[0] not in ["C", "Cf"]
    )

    # Converge confusable homoglyphs into their ASCII variants
    processed_text.confusable_skeleton = str(
        Text(processed_text.format_stripped_text).normalize_confusables()
    )

    # Script profile - what writing system and its ratio used in text
    t = Text(processed_text.format_stripped_text)

    processed_text.mixed_script = t.is_mixed_script()
    processed_text.script_profile = [script.value for script in t.detect_scripts()]

    # Extract entities
    entities = extract_entities(processed_text.format_stripped_text)

    modalities = {
        f"{attachment.file_id}": get_media_kind(attachment.file_name, attachment.mime_type)
        for attachment in msg.media
    }

    return CanonicalMessage(
        submission_id=msg.submission_id,
        text_forms=processed_text,
        entities=entities,
        modalities=modalities,
    )
