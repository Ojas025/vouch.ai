"""Provide the ingestion module."""

from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from vouch.preprocessing.models import Modality


class Channel(StrEnum):
    """Represent Channel."""

    WHATSAPP = "whatsapp"
    TELEGRAM = "telegram"
    WEB = "web"


class MediaDownloadMetadata(BaseModel):
    """Represent MediaDownloadMetadata."""

    url: str = ""
    mime_type: str = ""
    sha256: str | None = None
    file_size: int = 0
    id: str = ""


class AttachmentMetadata(BaseModel):
    """Represent AttachmentMetadata."""

    kind: Modality = Modality.UNKNOWN
    status: Literal["downloaded", "failed", "pending"]
    file_id: str = ""
    file_name: str = ""
    mime_type: str = ""
    file_size_bytes: int = 0
    sha256: str | None = None  # filled after fetching attachment
    blob_ref: str | None = None  # filled after fetching attachment
    artifact_id: str | None = None
    download_metadata: MediaDownloadMetadata | None = None
    file_path: Path | None = None
    storage_uri: str | None = None


class IncomingMessage(BaseModel):
    """Represent IncomingMessage."""

    submission_id: str
    channel: Channel
    investigation_id: str
    provider: str
    message_id: str
    text: str
    timestamp: datetime
    sender_id: str
    caption: str = ""
    recipient_id: str
    gateway_account_id: int

    sent_at: datetime
    received_at: datetime

    forwarded_origin: str | None = None  # user / channel id of the sender
    is_frequently_forwarded: bool

    payload_digest: str
    media: list[AttachmentMetadata] = Field(default_factory=list)
