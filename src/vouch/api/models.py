from enum import Enum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

NonEmptyString = Annotated[
    str,
    StringConstraints(min_length=1, strip_whitespace=True)
]

# ================ Web Investigation Request Models =============

class WebInvestigationRequest(BaseModel):
    event_id: NonEmptyString
    message: str = Field(min_length=1, max_length=10000)

    attachments: list["WebAttachment"] = Field(default_factory=list)


class WebAttachment(BaseModel):
    file_name: NonEmptyString
    mime_type: NonEmptyString
    file_size_bytes: int = Field(default=0, ge=0)
    sha256: str | None = None
    file_path: str | None = None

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
