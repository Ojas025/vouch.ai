"""Provide the test web upload module."""

from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from vouch.api import server
from vouch.artifacts import PersistedArtifact


@pytest.mark.asyncio
async def test_web_multipart_upload_persists_attachment_metadata(monkeypatch: Any) -> None:  # noqa: ANN401
    """Run test web multipart upload persists attachment metadata."""
    ingest = AsyncMock(
        return_value=type(
            "Ingestion", (), {"submission_id": "submission-1", "is_duplicate": False}
        )()
    )
    persist = AsyncMock(
        return_value=PersistedArtifact(
            uuid4(),
            "a" * 64,
            "s3://vouch-artifacts/sha256/a",
            13,
        )
    )
    monkeypatch.setattr(server.ingestion_service, "ingest", ingest)
    monkeypatch.setattr(server, "persist_acquired_artifact", persist)

    transport = httpx.ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/investigate",
            data={"event_id": "web-1", "message": "inspect this"},
            files={"attachments": ("notice.pdf", b"%PDF-1.7\ntext", "application/pdf")},
        )

    assert response.status_code == 202
    assert response.json()["submission_id"] == "submission-1"
    payload = ingest.await_args.args[3]  # ty: ignore[missing-union-attribute]
    assert payload["attachments"][0]["artifact_id"]
    assert payload["attachments"][0]["blob_ref"] == "s3://vouch-artifacts/sha256/a"
    assert "content" not in payload["attachments"][0]


@pytest.mark.asyncio
async def test_web_multipart_upload_rejects_invalid_file(monkeypatch: Any) -> None:  # noqa: ANN401
    """Run test web multipart upload rejects invalid file."""
    monkeypatch.setattr(server.ingestion_service, "ingest", AsyncMock())

    transport = httpx.ASGITransport(app=server.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/v1/investigate",
            data={"event_id": "web-2", "message": "inspect this"},
            files={"attachments": ("notice.pdf", b"not a PDF", "application/pdf")},
        )

    assert response.status_code == 422
