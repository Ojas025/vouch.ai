"""Adapter for converting raw Telegram or Whatsapp payload into canonical MessageSubmission schema."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from vouch.ingestion import (
    AttachmentMetadata,
    Channel,
    IncomingMessage,
)
from vouch.preprocessing.models import Modality


def _adapt_whatsapp(
    raw_payload: dict[str, Any], submission_id: str, investigation_id: str
) -> IncomingMessage:
    """Adapt a Meta WhatsApp Cloud API webhook payload to IncomingMessage.

    Expected payload shape (abbreviated):
    {
      "object": "whatsapp_business_account",
      "entry": [{
        "id": "<waba_id>",
        "changes": [{
          "field": "messages",
          "value": {
            "messaging_product": "whatsapp",
            "metadata": {"display_phone_number": "...", "phone_number_id": "..."},
            "contacts": [{"profile": {"name": "..."}, "wa_id": "..."}],
            "messages": [{
              "from": "<sender_wa_id>",
              "id": "wamid.<...>",
              "timestamp": "<unix_seconds_str>",
              "type": "text" | "image" | "audio" | "document" | "video" | ...,
              "text":     {"body": "..."},
              "image":    {"id": "<media_id>", "mime_type": "...", "sha256": "...", "caption": "..."},
              "document": {"id": "<media_id>", "mime_type": "...", "sha256": "...", "filename": "...", "caption": "..."},
              "audio":    {"id": "<media_id>", "mime_type": "...", "sha256": "..."},
              "video":    {"id": "<media_id>", "mime_type": "...", "sha256": "...", "caption": "..."},
              "context":  {"from": "...", "id": "wamid...", "forwarded": true, "frequently_forwarded": true}
            }]
          }
        }]
      }]
    }
    """
    value = raw_payload["entry"][0]["changes"][0]["value"]
    msg = value["messages"][0]
    metadata = value["metadata"]

    media: list[AttachmentMetadata] = []
    for kind, key in (
        ("image", "image"),
        ("video", "video"),
        ("audio", "audio"),
        ("document", "document"),
    ):
        block = msg.get(key)
        if block:
            media.append(
                AttachmentMetadata(
                    kind=Modality(kind),
                    file_id=block["id"],
                    file_name=block.get("filename", ""),
                    mime_type=block["mime_type"],
                    file_size_bytes=block.get("file_size", 0),
                    sha256=block.get("sha256"),
                    status="pending",
                )
            )

    msg_type = msg.get("type")
    text = ""
    caption = ""
    if msg_type == "text":
        text = msg["text"]["body"]
    else:
        block = msg.get(msg_type, {})
        caption = block.get("caption", "")
        text = caption

    context = msg.get("context", {})
    # A forwarded message carries its origin in the context block; dropping it
    # would erase the single most valuable provenance field for an investigator.
    forwarded_origin = (
        str(context["from"])
        if context.get("from") and (context.get("forwarded") or context.get("frequently_forwarded"))
        else None
    )
    sent_at = datetime.fromtimestamp(int(msg["timestamp"]), tz=UTC)

    return IncomingMessage(
        submission_id=submission_id,
        channel=Channel.WHATSAPP,
        investigation_id=investigation_id,
        provider="whatsapp",
        message_id=msg["id"],
        text=text,
        caption=caption,
        timestamp=sent_at,
        sent_at=sent_at,
        received_at=datetime.now(tz=UTC),
        sender_id=msg["from"],
        recipient_id=metadata["display_phone_number"],
        gateway_account_id=int(metadata["phone_number_id"]),
        forwarded_origin=forwarded_origin,
        is_frequently_forwarded=bool(context.get("frequently_forwarded", False)),
        payload_digest=hashlib.sha256(
            json.dumps(raw_payload, sort_keys=True).encode("utf-8")
        ).hexdigest(),
        media=media,
    )


def _adapt_telegram(
    raw_payload: dict[str, Any], submission_id: str, investigation_id: str
) -> IncomingMessage:
    """Adapt a Telegram Bot API webhook update to IncomingMessage.

    Expected payload shape (abbreviated):
    {
      "update_id": 123456,
      "message": {
        "message_id": 42,
        "from": {"id": 123, "is_bot": false, "first_name": "...", "username": "..."},
        "chat": {"id": 123, "type": "private"},
        "date": 1700000000,
        "text": "...",                        # optional
        "caption": "...",                     # optional, with media
        "forward_origin": {"type": "user" | "channel" | "hidden_user", ...},  # optional
        "photo":    [{"file_id": "...", "width": 0, "height": 0, "file_size": 0}, ...],
        "document": {"file_id": "...", "file_name": "...", "mime_type": "...", "file_size": 0},
        "audio":    {"file_id": "...", "mime_type": "...", "file_size": 0},
        "voice":    {"file_id": "...", "mime_type": "...", "file_size": 0},
        "video":    {"file_id": "...", "mime_type": "...", "file_size": 0}
      }
    }
    """
    msg = raw_payload["message"]

    media: list[AttachmentMetadata] = []
    if msg.get("photo"):
        largest = max(msg["photo"], key=lambda p: p.get("width", 0) * p.get("height", 0))
        media.append(
            AttachmentMetadata(
                kind=Modality("image"),
                file_id=largest["file_id"],
                file_name="",
                mime_type="image/jpeg",
                file_size_bytes=largest.get("file_size", 0),
                status="pending",
            )
        )
    for kind, key in (  # noqa: SCT102
        ("document", "document"),
        ("audio", "audio"),
        ("voice", "voice"),
        ("video", "video"),
    ):
        block = msg.get(key)
        if block:
            media.append(
                AttachmentMetadata(
                    kind=Modality(kind),
                    file_id=block["file_id"],
                    file_name=block.get("file_name", ""),
                    mime_type=block.get("mime_type", ""),
                    file_size_bytes=block.get("file_size", 0),
                    status="pending",
                )
            )

    forwarded_origin = None
    origin = msg.get("forward_origin")
    if origin:
        if origin.get("type") == "user" and origin.get("sender_user"):
            forwarded_origin = str(origin["sender_user"]["id"])
        elif origin.get("type") == "channel" and origin.get("chat"):
            forwarded_origin = str(origin["chat"]["id"])

    sent_at = datetime.fromtimestamp(msg["date"], tz=UTC)

    return IncomingMessage(
        submission_id=submission_id,
        channel=Channel.TELEGRAM,
        investigation_id=investigation_id,
        provider="telegram",
        message_id=str(msg["message_id"]),
        text=msg.get("text", "") or msg.get("caption", ""),
        caption=msg.get("caption", ""),
        timestamp=sent_at,
        sent_at=sent_at,
        received_at=datetime.now(tz=UTC),
        sender_id=str(msg["from"]["id"]) if msg.get("from") else "",
        recipient_id=str(msg["chat"]["id"]),
        gateway_account_id=int(msg["chat"]["id"]),
        forwarded_origin=forwarded_origin,
        is_frequently_forwarded=False,
        payload_digest=hashlib.sha256(
            json.dumps(raw_payload, sort_keys=True).encode("utf-8")
        ).hexdigest(),
        media=media,
    )


def _adapt_web(
    raw_payload: dict[str, Any], submission_id: str, investigation_id: str
) -> IncomingMessage:
    """Adapt a web investigation request to IncomingMessage.

    Expected payload shape (abbreviated):
    {
      "event_id": 123456,
      "message": "...",
      "attachments": [{"file_name": "...", "mime_type": "...", "file_size_bytes": 0, "sha256": "..."}, ...]
    }
    """
    attachments = [
        AttachmentMetadata(
            kind=Modality.APK
            if att.get("mime_type") == "application/vnd.android.package-archive"
            else (
                Modality.IMAGE
                if att.get("mime_type", "").startswith("image/")
                else Modality.DOCUMENT
            ),
            file_id=att.get("file_id", att.get("artifact_id", "")),
            file_name=att.get("file_name", ""),
            mime_type=att.get("mime_type", ""),
            file_size_bytes=att.get("file_size_bytes", 0),
            sha256=att.get("sha256"),
            blob_ref=att.get("blob_ref"),
            artifact_id=att.get("artifact_id"),
            status=att.get("status", "pending"),
        )
        for att in raw_payload.get("attachments", [])
    ]

    sent_at = datetime.now(tz=UTC)

    return IncomingMessage(
        submission_id=submission_id,
        channel=Channel.WEB,
        investigation_id=investigation_id,
        provider="web",
        message_id=str(raw_payload["event_id"]),
        text=raw_payload.get("message", ""),
        caption="",
        timestamp=sent_at,
        sent_at=sent_at,
        received_at=datetime.now(tz=UTC),
        sender_id="",
        recipient_id="",
        gateway_account_id=0,
        forwarded_origin=None,
        is_frequently_forwarded=False,
        payload_digest=hashlib.sha256(
            json.dumps(raw_payload, sort_keys=True).encode("utf-8")
        ).hexdigest(),
        media=attachments,
    )


def adapt(channel: str, submission_id: str, investigation_id: str, payload: Any) -> IncomingMessage:  # noqa: ANN401
    """Dispatch on the event's channel.

    Anything that is not a supported provider channel is rejected loudly:
    falling through to the Telegram parser would turn an unknown channel into
    an opaque KeyError (or silently misparse a payload that happens to carry
    the same keys).
    """
    try:
        if channel == "whatsapp":
            return _adapt_whatsapp(payload, submission_id, investigation_id)
        if channel == "telegram":  # noqa: SCT102
            return _adapt_telegram(payload, submission_id, investigation_id)
        if channel == "web":  # noqa: SCT102
            return _adapt_web(payload, submission_id, investigation_id)
        raise ValueError(f"unsupported channel: {channel}")  # noqa: SCT102
    except ValueError:
        raise
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"malformed {channel} payload") from exc
