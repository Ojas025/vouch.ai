"""Provide the test ingestion adapters module."""

from datetime import UTC, datetime

import pytest

from vouch.ingestion import Channel
from vouch.preprocessing.adapter import adapt
from vouch.preprocessing.models import Modality


def _whatsapp_payload(message: dict) -> dict:  # ty: ignore[missing-type-argument]
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba-1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "15550001111",
                                "phone_number_id": "987654",
                            },
                            "messages": [message],
                        },
                    }
                ],
            }
        ],
    }


def _telegram_payload(message: dict) -> dict:  # ty: ignore[missing-type-argument]
    return {"update_id": 1001, "message": message}


def test_adapt_valid_web_payload() -> None:
    """Run test adapt valid web payload."""
    payload = {
        "event_id": 42,
        "message": "Check this link",
        "attachments": [
            {
                "file_id": "art-1",
                "file_name": "sample.pdf",
                "mime_type": "application/pdf",
                "file_size_bytes": 128,
                "sha256": "a" * 64,
            }
        ],
    }

    msg = adapt("web", "sub-web", "inv-web", payload)

    assert msg.channel is Channel.WEB  # noqa: SCT201
    assert msg.provider == "web"
    assert msg.submission_id == "sub-web"
    assert msg.investigation_id == "inv-web"
    assert msg.message_id == "42"
    assert msg.text == "Check this link"
    assert len(msg.media) == 1
    assert msg.media[0].kind is Modality.DOCUMENT
    assert msg.media[0].file_id == "art-1"
    assert msg.media[0].sha256 == "a" * 64


def test_adapt_valid_whatsapp_text_payload() -> None:
    """Run test adapt valid whatsapp text payload."""
    payload = _whatsapp_payload(
        {
            "from": "919999999999",
            "id": "wamid.1",
            "timestamp": "1700000000",
            "type": "text",
            "text": {"body": "Urgent KYC update"},
        }
    )

    msg = adapt("whatsapp", "sub-wa", "inv-wa", payload)

    assert msg.channel is Channel.WHATSAPP
    assert msg.provider == "whatsapp"
    assert msg.message_id == "wamid.1"
    assert msg.text == "Urgent KYC update"
    assert msg.sender_id == "919999999999"
    assert msg.recipient_id == "15550001111"
    assert msg.gateway_account_id == 987654
    assert msg.sent_at == datetime.fromtimestamp(1700000000, tz=UTC)
    assert msg.forwarded_origin is None


def test_adapt_whatsapp_caption_media_and_forwarded_origin() -> None:
    """Run test adapt whatsapp caption media and forwarded origin."""
    payload = _whatsapp_payload(
        {
            "from": "919999999999",
            "id": "wamid.2",
            "timestamp": "1700000100",
            "type": "document",
            "document": {
                "id": "media-1",
                "filename": "kyc.pdf",
                "mime_type": "application/pdf",
                "sha256": "b" * 64,
                "caption": "Please verify this PDF",
            },
            "context": {
                "from": "918888888888",
                "forwarded": True,
                "frequently_forwarded": True,
            },
        }
    )

    msg = adapt("whatsapp", "sub-wa-2", "inv-wa-2", payload)

    assert msg.text == "Please verify this PDF"
    assert msg.caption == "Please verify this PDF"
    assert msg.forwarded_origin == "918888888888"
    assert msg.is_frequently_forwarded is True
    assert len(msg.media) == 1
    assert msg.media[0].kind is Modality.DOCUMENT
    assert msg.media[0].file_id == "media-1"
    assert msg.media[0].file_name == "kyc.pdf"


def test_adapt_valid_telegram_text_payload() -> None:
    """Run test adapt valid telegram text payload."""
    payload = _telegram_payload(
        {
            "message_id": 7,
            "from": {"id": 111},
            "chat": {"id": 222, "type": "private"},
            "date": 1700000200,
            "text": "Suspicious message",
        }
    )

    msg = adapt("telegram", "sub-tg", "inv-tg", payload)

    assert msg.channel is Channel.TELEGRAM
    assert msg.provider == "telegram"
    assert msg.message_id == "7"
    assert msg.text == "Suspicious message"
    assert msg.sender_id == "111"
    assert msg.recipient_id == "222"
    assert msg.gateway_account_id == 222
    assert msg.sent_at == datetime.fromtimestamp(1700000200, tz=UTC)


def test_adapt_telegram_photo_document_and_forwarded_origin() -> None:
    """Run test adapt telegram photo document and forwarded origin."""
    payload = _telegram_payload(
        {
            "message_id": 8,
            "from": {"id": 111},
            "chat": {"id": 222, "type": "private"},
            "date": 1700000300,
            "caption": "Forwarded media",
            "forward_origin": {"type": "channel", "chat": {"id": -100999}},
            "photo": [
                {"file_id": "small-photo", "width": 100, "height": 100, "file_size": 1000},
                {"file_id": "large-photo", "width": 800, "height": 600, "file_size": 50000},
            ],
            "document": {
                "file_id": "doc-1",
                "file_name": "invoice.pdf",
                "mime_type": "application/pdf",
                "file_size": 2048,
            },
        }
    )

    msg = adapt("telegram", "sub-tg-2", "inv-tg-2", payload)

    assert msg.text == "Forwarded media"
    assert msg.caption == "Forwarded media"
    assert msg.forwarded_origin == "-100999"
    by_kind = {item.kind: item for item in msg.media}
    assert set(by_kind) == {Modality.IMAGE, Modality.DOCUMENT}
    assert by_kind[Modality.IMAGE].file_id == "large-photo"
    assert by_kind[Modality.DOCUMENT].file_id == "doc-1"
    assert by_kind[Modality.DOCUMENT].file_name == "invoice.pdf"


def test_adapt_rejects_unsupported_channel() -> None:
    """Run test adapt rejects unsupported channel."""
    with pytest.raises(ValueError, match="unsupported channel"):
        adapt("sms", "sub-1", "inv-1", {"message": "hi"})


@pytest.mark.parametrize(
    ("channel", "payload"),
    [
        ("whatsapp", {"entry": []}),
        (
            "whatsapp",
            _whatsapp_payload(
                {
                    "from": "919999999999",
                    "id": "wamid.bad-ts",
                    "timestamp": "not-a-timestamp",
                    "type": "text",
                    "text": {"body": "hi"},
                }
            ),
        ),
        ("telegram", {}),
        (
            "telegram",
            _telegram_payload(
                {
                    "message_id": 9,
                    "from": {"id": 1},
                    "chat": {"id": 2},
                    "date": "bad-date",
                    "text": "hi",
                }
            ),
        ),
        ("web", {"message": "missing event_id"}),
    ],
)
def test_adapt_rejects_malformed_payloads_and_invalid_timestamps(
    channel: str,
    payload: dict,  # ty: ignore[missing-type-argument]
) -> None:
    """Run test adapt rejects malformed payloads and invalid timestamps."""
    with pytest.raises(ValueError):
        adapt(channel, "sub-bad", "inv-bad", payload)
