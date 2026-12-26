"""Provide the test preprocessing module."""

from datetime import UTC, datetime
from typing import Any

import pytest

from vouch.ingestion import AttachmentMetadata, Channel, IncomingMessage
from vouch.preprocessing.entities import extract_entities
from vouch.preprocessing.models import EntityType, Modality
from vouch.preprocessing.preprocess import get_media_kind, preprocess


def _make_message(text: str, media: list[AttachmentMetadata] | None = None) -> IncomingMessage:
    now = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    return IncomingMessage(  # noqa: SCT103
        submission_id="sub-1",
        channel=Channel.WHATSAPP,
        investigation_id="inv-1",
        provider="whatsapp",
        message_id="msg-1",
        text=text,
        timestamp=now,
        sender_id="sender-1",
        recipient_id="recipient-1",
        gateway_account_id=12345,
        sent_at=now,
        received_at=now,
        is_frequently_forwarded=False,
        payload_digest="digest-1",
        media=media or [],
    )


def test_preprocess_normalizes_nfkc_strips_invisible_chars_and_folds_confusables() -> None:
    # Fullwidth "Ａ", zero-width space "\u200b", bell control char "\x07", Cyrillic "а" (U+0430).  # noqa: RUF003
    """Run test preprocess normalizes nfkc strips invisible chars and folds confusables."""
    raw = "Ａ\u200b\x07p\u0430y"  # noqa: RUF001

    result = preprocess(_make_message(raw))

    assert result.submission_id == "sub-1"
    assert result.text_forms.raw_text == raw
    assert result.text_forms.nfkc_text == "A\u200b\x07p\u0430y"
    assert result.text_forms.format_stripped_text == "Ap\u0430y"
    assert result.text_forms.confusable_skeleton == "Apay"


def test_preprocess_detects_mixed_script_and_records_script_profile() -> None:
    # Latin "pay" mixed with Cyrillic "а" (U+0430) and "р" (U+0440).  # noqa: RUF003
    """Run test preprocess detects mixed script and records script profile."""
    msg = _make_message("p\u0430y\u0440al")

    result = preprocess(msg)

    assert result.text_forms.mixed_script is True
    assert "Latin" in result.text_forms.script_profile
    assert "Cyrillic" in result.text_forms.script_profile


def test_preprocess_marks_single_script_text_as_not_mixed() -> None:
    """Run test preprocess marks single script text as not mixed."""
    result = preprocess(_make_message("plain ascii text"))

    assert result.text_forms.mixed_script is False
    assert result.text_forms.script_profile == ["Latin"]


def test_extract_entities_extracts_and_normalizes_all_supported_types() -> None:
    """Run test extract entities extracts and normalizes all supported types."""
    text = (
        "Send INR 1,500.50 to PayUser@OKAXIS using IFSC SBIN0001234, "
        "email Help.Desk@Example.COM, or visit https://example.com/verify?ref=42"
    )

    entities = extract_entities(text)
    by_type = {(entity.type, entity.normalized_value) for entity in entities}

    assert (EntityType.IFSC, "SBIN0001234") in by_type
    assert (EntityType.UPI_VPA, "payuser@okaxis") in by_type
    assert (EntityType.EMAIL, "help.desk@example.com") in by_type
    assert (EntityType.URL, "https://example.com/verify?ref=42") in by_type
    assert (EntityType.AMOUNT, "INR 1,500.50") in by_type


def test_extract_entities_does_not_emit_duplicate_upi_for_email() -> None:
    """Run test extract entities does not emit duplicate upi for email."""
    entities = extract_entities("Contact security@bank.example for details.")

    email_entities = [e for e in entities if e.type == EntityType.EMAIL]
    upi_entities = [e for e in entities if e.type == EntityType.UPI_VPA]

    assert [e.normalized_value for e in email_entities] == ["security@bank.example"]
    assert upi_entities == []


def test_extract_entities_strips_trailing_url_punctuation_preserving_path_and_query() -> None:
    """Run test extract entities strips trailing url punctuation preserving path and query."""
    text = "Check (https://example.com/path/to?a=1&b=2)., then stop!"

    entities = extract_entities(text)
    urls = [e.normalized_value for e in entities if e.type == EntityType.URL]

    assert urls == ["https://example.com/path/to?a=1&b=2"]


@pytest.mark.parametrize(
    ("file_name", "mime_type", "expected"),
    [
        ("notice.pdf", "application/pdf", Modality.DOCUMENT),
        (
            "letter.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            Modality.DOCUMENT,
        ),
        ("photo.png", "image/png", Modality.IMAGE),
        ("photo.jpg", "image/jpeg", Modality.IMAGE),
        ("installer.apk", "application/octet-stream", Modality.APK),
        ("payload.bin", "application/vnd.android.package-archive", Modality.APK),
        ("archive.zip", "application/zip", Modality.UNKNOWN),
    ],
)
def test_get_media_kind_maps_supported_and_unknown_types(
    file_name: str, mime_type: str, expected: Modality
) -> None:
    """Run test get media kind maps supported and unknown types."""
    assert get_media_kind(file_name, mime_type) is expected


def test_preprocess_populates_modalities_and_entities_on_canonical_message() -> None:
    """Run test preprocess populates modalities and entities on canonical message."""
    media = [
        AttachmentMetadata(
            kind=Modality.UNKNOWN,
            status="pending",
            file_id="f-pdf",
            file_name="statement.pdf",
            mime_type="application/pdf",
        ),
        AttachmentMetadata(
            kind=Modality.UNKNOWN,
            status="pending",
            file_id="f-apk",
            file_name="app.apk",
            mime_type="application/octet-stream",
        ),
    ]

    result = preprocess(_make_message("Pay ₹500 to bob@upi", media=media))

    assert result.modalities == {"f-pdf": Modality.DOCUMENT, "f-apk": Modality.APK}
    assert {(e.type, e.normalized_value) for e in result.entities} == {
        (EntityType.AMOUNT, "₹500"),
        (EntityType.UPI_VPA, "bob@upi"),
    }


def test_preprocess_empty_text_returns_valid_canonical_message() -> None:
    """Run test preprocess empty text returns valid canonical message."""
    result = preprocess(_make_message(""))

    assert result.submission_id == "sub-1"
    assert result.text_forms.raw_text == ""
    assert result.entities == []
    assert result.modalities == {}


def test_extract_entities_sets_text_source_field() -> None:
    """Run test extract entities sets text source field."""
    entities = extract_entities("Pay ₹250 to alice@upi")

    assert entities
    assert all(entity.source_field == "text" for entity in entities)


def test_preprocess_duplicate_attachment_ids_keep_last_modality() -> None:
    """Run test preprocess duplicate attachment ids keep last modality."""
    media = [
        AttachmentMetadata(
            kind=Modality.UNKNOWN,
            status="pending",
            file_id="dup-1",
            file_name="first.pdf",
            mime_type="application/pdf",
        ),
        AttachmentMetadata(
            kind=Modality.UNKNOWN,
            status="pending",
            file_id="dup-1",
            file_name="second.png",
            mime_type="image/png",
        ),
    ]

    result = preprocess(_make_message("check files", media=media))

    assert result.modalities == {"dup-1": Modality.IMAGE}


class _FakeEntityExtractor:
    def __init__(self, response: object = None, error: Exception | None = None) -> None:
        self._response = response
        self._error = error

    async def ainvoke(self, messages: Any) -> Any:  # noqa: ANN401
        if self._error is not None:
            raise self._error
        return self._response  # noqa: SCT102


@pytest.mark.asyncio
async def test_llm_extraction_adds_only_grounded_non_duplicate_entities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run test llm extraction adds only grounded non duplicate entities."""
    import vouch.preprocessing.preprocess as preprocess_module
    from vouch.preprocessing.models import ExtractedEntity
    from vouch.preprocessing.preprocess import ExtractorOutput, extract_entities_using_llm

    text = "Pay bob@UPI or call +91-9876543210"
    canonical = preprocess(_make_message(text))
    fake_output = ExtractorOutput(
        entities=[
            ExtractedEntity(
                type=EntityType.UPI_VPA, extracted_value="bob@UPI", source_field="text"
            ),
            ExtractedEntity(
                type=EntityType.PHONE, extracted_value="+91-9876543210", source_field="text"
            ),
            ExtractedEntity(
                type=EntityType.PHONE, extracted_value="+91-0000000000", source_field="text"
            ),
        ]
    )
    monkeypatch.setattr(
        preprocess_module, "entity_extractor", _FakeEntityExtractor(response=fake_output)
    )

    await extract_entities_using_llm(text, canonical)

    values = [(e.type, e.normalized_value) for e in canonical.entities]
    assert values.count((EntityType.UPI_VPA, "bob@upi")) == 1
    assert (EntityType.PHONE, "+91-9876543210") in values
    assert (EntityType.PHONE, "+91-0000000000") not in values


@pytest.mark.asyncio
async def test_llm_extraction_raises_on_malformed_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run test llm extraction raises on malformed output."""
    from pydantic import ValidationError

    import vouch.preprocessing.preprocess as preprocess_module
    from vouch.preprocessing.preprocess import extract_entities_using_llm

    canonical = preprocess(_make_message("hello"))
    monkeypatch.setattr(
        preprocess_module,
        "entity_extractor",
        _FakeEntityExtractor(response={"entities": [{"bad": "shape"}]}),
    )

    with pytest.raises(ValidationError):
        await extract_entities_using_llm("hello", canonical)


@pytest.mark.asyncio
async def test_llm_extraction_propagates_provider_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run test llm extraction propagates provider failure."""
    import vouch.preprocessing.preprocess as preprocess_module
    from vouch.preprocessing.preprocess import extract_entities_using_llm

    canonical = preprocess(_make_message("hello"))
    monkeypatch.setattr(
        preprocess_module,
        "entity_extractor",
        _FakeEntityExtractor(error=RuntimeError("llm timeout")),
    )

    with pytest.raises(RuntimeError, match="llm timeout"):
        await extract_entities_using_llm("hello", canonical)
