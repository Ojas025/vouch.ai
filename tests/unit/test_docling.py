"""Provide the test docling module."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Never

import pytest

import vouch.docling as docling
from vouch.ingestion import AttachmentMetadata


class FakeConverter:
    """Represent FakeConverter."""

    def __init__(self, text: str) -> None:
        """Initialize the   init   instance."""
        self.text = text

    def convert(self, path: Path) -> Any:  # noqa: ANN401
        """Implement the convert operation."""
        return SimpleNamespace(document=SimpleNamespace(export_to_markdown=lambda: self.text))


@pytest.mark.asyncio
async def test_rich_extraction_does_not_use_vlm(monkeypatch: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """Run test rich extraction does not use vlm."""
    path = tmp_path / "notice.pdf"
    path.write_bytes(b"%PDF-1.7")
    monkeypatch.setattr(docling, "DocumentConverter", lambda: FakeConverter("x" * 80))

    class UnexpectedVLM:
        async def ainvoke(self, messages: Any) -> Never:  # noqa: ANN401
            raise AssertionError("VLM should not run")

    monkeypatch.setattr(docling, "vlm_client", UnexpectedVLM())

    results = await docling.parse_attachments_with_fallback(
        [
            AttachmentMetadata(
                file_path=path,
                file_name="notice.pdf",
                mime_type="application/pdf",
                status="downloaded",
            )
        ]
    )

    assert results[0].text == "x" * 80
    assert results[0].status == "processed"
    assert results[0].used_vlm is False


@pytest.mark.asyncio
async def test_weak_image_extraction_uses_vlm(monkeypatch: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """Run test weak image extraction uses vlm."""
    path = tmp_path / "photo.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\nimage")
    monkeypatch.setattr(docling, "DocumentConverter", lambda: FakeConverter("short"))

    class FakeVLM:
        async def ainvoke(self, messages: Any) -> Any:  # noqa: ANN401
            return docling.VLMExtraction(text="visual evidence")

    monkeypatch.setattr(docling, "vlm_client", FakeVLM())

    results = await docling.parse_attachments_with_fallback(
        [
            AttachmentMetadata(
                file_path=path,
                file_name="photo.png",
                mime_type="image/png",
                status="downloaded",
            )
        ]
    )

    assert results[0].text == "visual evidence"
    assert results[0].status == "processed"
    assert results[0].used_vlm is True


@pytest.mark.asyncio
async def test_vlm_failure_marks_extraction_incomplete(monkeypatch: Any, tmp_path: Path) -> None:  # noqa: ANN401
    """Run test vlm failure marks extraction incomplete."""
    path = tmp_path / "photo.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\nimage")
    monkeypatch.setattr(docling, "DocumentConverter", lambda: FakeConverter("short"))

    class FailedVLM:
        async def ainvoke(self, messages: Any) -> Never:  # noqa: ANN401
            raise RuntimeError("model unavailable")

    monkeypatch.setattr(docling, "vlm_client", FailedVLM())

    results = await docling.parse_attachments_with_fallback(
        [
            AttachmentMetadata(
                file_path=path,
                file_name="photo.png",
                mime_type="image/png",
                status="downloaded",
            )
        ]
    )

    assert results[0].status == "incomplete"
    assert results[0].error == "RuntimeError"
