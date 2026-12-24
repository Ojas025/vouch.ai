from datetime import datetime, timezone
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from vouch.utils import uuid7

NonEmptyString = Annotated[
    str,
    StringConstraints(min_length=1, strip_whitespace=True)
]

# ================ Web Investigation Request Models =============

class WebInvestigationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: NonEmptyString
    message: str = Field(min_length=1, max_length=10000)
    attachments: list["WebAttachment"] = Field(default_factory=list, max_length=5)


class WebAttachment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    file_name: str = Field(min_length=1, max_length=255, pattern=r"^[^/\\\x00]+$")
    mime_type: Literal[
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "image/jpeg",
        "image/png",
        "application/vnd.android.package-archive",
    ]
    file_size_bytes: int = Field(gt=0, le=25 * 1024 * 1024)
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{64}$")

class AgentPrompt(BaseModel):
    role: str
    display_name: str
    version: str
    content: str

# ================ WhatsApp Webhook Models =====================

class ProviderPayload(BaseModel):
    model_config = ConfigDict(extra="allow")


class WhatsAppMessage(ProviderPayload):
    id: NonEmptyString
    type: str
    from_: NonEmptyString = Field(default=None, alias="from")


class WhatsAppStatus(ProviderPayload):
    id: NonEmptyString
    status: str


class WhatsAppMetadata(ProviderPayload):
    display_phone_number: str | None = None
    phone_number_id: str | None = None


class WhatsAppValue(ProviderPayload):
    messaging_product: Literal["whatsapp"]
    metadata: WhatsAppMetadata | None = None

    messages: list[WhatsAppMessage] = Field(default_factory=list)
    statuses: list[WhatsAppStatus] = Field(default_factory=list)


class WhatsAppChange(ProviderPayload):
    field: Literal["messages"]
    value: WhatsAppValue


class WhatsAppEntry(ProviderPayload):
    id: NonEmptyString
    changes: list[WhatsAppChange] = Field(min_length=1)


class WhatsAppWebhookRequest(ProviderPayload):
    object: Literal["whatsapp_business_account"]
    entry: list[WhatsAppEntry] = Field(min_length=1)

# ================ Telegram Webhook Models =====================

class TelegramUser(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)

    id: int
    is_bot: bool
    first_name: str


class TelegramChat(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)

    id: int


class TelegramMessage(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)

    from_: TelegramUser | None = Field(default=None, alias="from")
    chat: TelegramChat


class TelegramWebhookRequest(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)

    update_id: int = Field(gt=0)
    message: TelegramMessage | None = None

# SSE Events

class SSEEventType(str, Enum):
    ACCEPTED = "accepted"
    QUEUED = "queued"
    PROCESSING = "processing"
    ARTIFACT_PROGRESS = "artifact_progress"
    COMPLETED = "completed"
    FAILED = "failed"

class InvestigationStage(str, Enum):
    RECEIVED = "received"
    QUEUED = "queued"
    STARTED = "started"
    ARTIFACTS = "artifacts"
    EXTRACTED = "extracted"
    PLANNING = "planning"
    INVESTIGATING = "investigating"
    EVIDENCE = "evidence"
    HYPOTHESES = "hypotheses"
    VERIFYING = "verifying"
    SYNTHESIZING = "synthesizing"
    RETRYING = "retrying"
    COMPLETED = "completed"
    FAILED = "failed"

class SSEEventEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Identity
    event_id: str = Field(default_factory=lambda: str(uuid7()))
    submission_id: str
    investigation_id: str | None = None
    event_type: SSEEventType

    # Timing
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )

    # Execution context
    task_id: str | None = None
    node_execution_id: str | None = None
    node_name: str | None = None

    # Client-facing information
    stage: InvestigationStage | None = None
    message: str | None = None

    # Developer-facing information
    details: dict[str, Any] = Field(default_factory=dict)

    # Internal delivery metadata
    recipient: str | None = Field(default=None, exclude=True)
