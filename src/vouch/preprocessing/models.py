"""Provide the models module."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class Modality(StrEnum):
    """Represent Modality."""

    TEXT = "text"
    URL = "url"
    APK = "apk"
    DOCUMENT = "document"
    IMAGE = "image"
    # Media kinds the adapters can produce from provider payloads; without
    # these members an audio/video/voice attachment fails model validation.
    AUDIO = "audio"
    VIDEO = "video"
    VOICE = "voice"
    UNKNOWN = "unknown"


class EntityType(StrEnum):
    """Entity extracted from the provided input message."""

    PHONE = "phone"
    UPI_VPA = "upi_vpa"
    IFSC = "ifsc"
    AMOUNT = "amount"
    URL = "url"
    EMAIL = "email"
    APK_PACKAGE = "apk_package"
    FILE_SHA256 = "file_sha256"
    BRAND = "brand"
    NAME = "name"
    OTHER = "other"


class ExtractedEntity(BaseModel):
    """Represent ExtractedEntity."""

    type: EntityType
    extracted_value: str
    normalized_value: str = ""
    source_field: Literal["text", "document", "qr", "image", "web"] | None = None
    span: tuple[int, int] | None = None
    extractor_name: str = "legacy"
    extractor_version: str = "1"
    normalizer_name: str = "normalize_entity"
    normalizer_version: str = "1"
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)


class Pattern(BaseModel):
    """Represent Pattern."""

    pattern: str
    type: EntityType


class TextForms(BaseModel):
    """Represent TextForms."""

    raw_text: str = ""
    nfkc_text: str = ""
    format_stripped_text: str = ""
    confusable_skeleton: str = ""
    script_profile: list[str] = Field(default_factory=list)
    mixed_script: bool = False


class CanonicalMessage(BaseModel):
    """Represent CanonicalMessage."""

    submission_id: str
    text_forms: TextForms
    entities: list[ExtractedEntity]
    modalities: dict[str, Modality]
