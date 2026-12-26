"""Provide the test artifact persistence module."""

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

import vouch.artifacts as artifacts_module
from vouch.artifacts import (
    AcquiredArtifact,
    ArtifactValidationError,
    persist_acquired_artifact,
)
from vouch.utils import uuid7


@dataclass
class FakeArtifactRow:
    """Represent FakeArtifactRow."""

    artifact_id: UUID
    sha256_digest: str
    storage_uri: str
    modality: str
    mime_type: str | None
    file_size_bytes: int
    file_name: str | None
    status: str


class _ScalarResult:
    def __init__(self, row: FakeArtifactRow | None) -> None:
        self._row = row

    def scalar_one_or_none(self) -> FakeArtifactRow | None:
        return self._row


class _FakeTransaction:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:  # noqa: ANN401
        return False


class FakeArtifactStore:
    """Represent FakeArtifactStore."""

    def __init__(
        self,
        race_winner: FakeArtifactRow | None = None,
        persist_error: Exception | None = None,
    ) -> None:
        """Initialize the   init   instance."""
        self.rows_by_digest: dict[str, FakeArtifactRow] = {}
        self.insert_attempts = 0
        self._race_winner = race_winner
        self._persist_error = persist_error

    def session_factory(self) -> "_FakeSession":
        """Implement the session factory operation."""
        return _FakeSession(self)

    def add(self, row: FakeArtifactRow) -> None:
        """Implement the add operation."""
        self.rows_by_digest[row.sha256_digest] = row


class _FakeSession:
    def __init__(self, store: FakeArtifactStore) -> None:
        self._store = store

    async def __aenter__(self) -> "_FakeSession":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:  # noqa: ANN401
        return False

    def begin(self) -> _FakeTransaction:
        return _FakeTransaction()

    async def scalar(self, stmt: Any) -> FakeArtifactRow | None:  # noqa: ANN401
        params = stmt.compile().params
        digest = next((v for k, v in params.items() if "sha256_digest" in k), None)
        return self._store.rows_by_digest.get(digest)  # noqa: SCT103

    async def execute(self, stmt: Any) -> _ScalarResult:  # noqa: ANN401
        self._store.insert_attempts += 1
        if self._store._persist_error is not None:  # noqa: SCT101
            raise self._store._persist_error

        params = stmt.compile().params
        digest = params["sha256_digest"]

        if self._store._race_winner is not None:
            winner = self._store._race_winner
            self._store._race_winner = None
            self._store.rows_by_digest[winner.sha256_digest] = winner
            return _ScalarResult(None)  # noqa: SCT103

        if digest in self._store.rows_by_digest:
            return _ScalarResult(None)

        row = FakeArtifactRow(
            artifact_id=params["artifact_id"],
            sha256_digest=digest,
            storage_uri=params["storage_uri"],
            modality=params["modality"],
            mime_type=params["mime_type"],
            file_size_bytes=params["file_size_bytes"],
            file_name=params["file_name"],
            status=params["status"],
        )
        self._store.rows_by_digest[digest] = row
        return _ScalarResult(row)  # noqa: SCT103


class FakeStorage:
    """Represent FakeStorage."""

    def __init__(
        self,
        upload_error: Exception | None = None,
        delete_error: Exception | None = None,
    ) -> None:
        """Initialize the   init   instance."""
        self.uploaded: list[str] = []
        self.deleted: list[str] = []
        self._upload_error = upload_error
        self._delete_error = delete_error

    async def upload(self, file_path: Path) -> str:
        """Implement the upload operation."""
        if self._upload_error is not None:
            raise self._upload_error
        key = f"sha256/{file_path.name}"  # noqa: SCT102
        self.uploaded.append(key)
        return f"s3://artifacts/{key}"  # noqa: SCT103

    async def delete(self, object_key: str) -> None:
        """Implement the delete operation."""
        self.deleted.append(object_key)
        if self._delete_error is not None:  # noqa: SCT101
            raise self._delete_error


@pytest.mark.asyncio
async def test_persist_new_valid_artifact_returns_identity_and_stores_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run test persist new valid artifact returns identity and stores metadata."""
    content = b"%PDF-1.7\npayload"
    path = tmp_path / "notice.pdf"
    path.write_bytes(content)
    store = FakeArtifactStore()
    storage = FakeStorage()
    monkeypatch.setattr(artifacts_module, "upload_file", storage.upload)
    monkeypatch.setattr(artifacts_module, "delete_file", storage.delete)

    result = await persist_acquired_artifact(
        store.session_factory,  # ty: ignore[invalid-argument-type]
        AcquiredArtifact(path=path, file_name="notice.pdf", mime_type="application/pdf"),
        modality="document",
    )

    expected_digest = hashlib.sha256(content).hexdigest()
    assert isinstance(result.artifact_id, UUID)
    assert result.sha256_digest == expected_digest
    assert result.sha256_digest == result.sha256_digest.lower()
    assert result.storage_uri == "s3://artifacts/sha256/notice.pdf"
    assert result.file_size_bytes == len(content)

    stored = store.rows_by_digest[expected_digest]
    assert stored.artifact_id == result.artifact_id
    assert stored.modality == "document"
    assert stored.mime_type == "application/pdf"
    assert stored.file_name == "notice.pdf"
    assert stored.status == "stored"
    assert storage.deleted == []


@pytest.mark.asyncio
async def test_persist_returns_existing_artifact_without_upload_or_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run test persist returns existing artifact without upload or delete."""
    content = b"%PDF-1.7\nduplicate"  # noqa: SCT201
    path = tmp_path / "copy.pdf"
    path.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    existing = FakeArtifactRow(
        artifact_id=uuid7(),
        sha256_digest=digest,
        storage_uri="s3://artifacts/sha256/original.pdf",
        modality="document",
        mime_type="application/pdf",
        file_size_bytes=len(content),
        file_name="original.pdf",
        status="stored",
    )
    store = FakeArtifactStore()
    store.add(existing)
    storage = FakeStorage()
    monkeypatch.setattr(artifacts_module, "upload_file", storage.upload)
    monkeypatch.setattr(artifacts_module, "delete_file", storage.delete)

    result = await persist_acquired_artifact(
        store.session_factory,  # ty: ignore[invalid-argument-type]
        AcquiredArtifact(path=path, file_name="copy.pdf", mime_type="application/pdf"),
        modality="document",
    )

    assert result.artifact_id == existing.artifact_id
    assert result.storage_uri == existing.storage_uri
    assert len(store.rows_by_digest) == 1
    assert store.insert_attempts == 0
    assert storage.uploaded == []
    assert storage.deleted == []


@pytest.mark.asyncio
async def test_persist_handles_insert_race_by_returning_canonical_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run test persist handles insert race by returning canonical row."""
    content = b"%PDF-1.7\nrace"
    path = tmp_path / "loser.pdf"
    path.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    winner = FakeArtifactRow(
        artifact_id=uuid7(),
        sha256_digest=digest,
        storage_uri="s3://artifacts/sha256/winner.pdf",
        modality="document",
        mime_type="application/pdf",
        file_size_bytes=len(content),
        file_name="winner.pdf",
        status="stored",
    )
    store = FakeArtifactStore(race_winner=winner)
    storage = FakeStorage()
    monkeypatch.setattr(artifacts_module, "upload_file", storage.upload)
    monkeypatch.setattr(artifacts_module, "delete_file", storage.delete)

    result = await persist_acquired_artifact(
        store.session_factory,  # ty: ignore[invalid-argument-type]
        AcquiredArtifact(path=path, file_name="loser.pdf", mime_type="application/pdf"),
        modality="document",
    )

    assert result.artifact_id == winner.artifact_id
    assert result.storage_uri == winner.storage_uri
    assert len(store.rows_by_digest) == 1


@pytest.mark.asyncio
async def test_persist_propagates_upload_failure_without_creating_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run test persist propagates upload failure without creating record."""
    path = tmp_path / "notice.pdf"
    path.write_bytes(b"%PDF-1.7\ncontent")
    store = FakeArtifactStore()
    storage = FakeStorage(upload_error=RuntimeError("storage unavailable"))
    monkeypatch.setattr(artifacts_module, "upload_file", storage.upload)
    monkeypatch.setattr(artifacts_module, "delete_file", storage.delete)

    with pytest.raises(RuntimeError, match="storage unavailable"):
        await persist_acquired_artifact(
            store.session_factory,  # ty: ignore[invalid-argument-type]
            AcquiredArtifact(path=path, file_name="notice.pdf", mime_type="application/pdf"),
            modality="document",
        )

    assert store.rows_by_digest == {}
    assert store.insert_attempts == 0
    assert storage.deleted == []


@pytest.mark.asyncio
async def test_persist_cleans_up_upload_when_metadata_persistence_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run test persist cleans up upload when metadata persistence fails."""
    path = tmp_path / "notice.pdf"
    path.write_bytes(b"%PDF-1.7\ncontent")
    store = FakeArtifactStore(persist_error=RuntimeError("db write failed"))
    storage = FakeStorage()
    monkeypatch.setattr(artifacts_module, "upload_file", storage.upload)
    monkeypatch.setattr(artifacts_module, "delete_file", storage.delete)

    with pytest.raises(RuntimeError, match="db write failed"):
        await persist_acquired_artifact(
            store.session_factory,  # ty: ignore[invalid-argument-type]
            AcquiredArtifact(path=path, file_name="notice.pdf", mime_type="application/pdf"),
            modality="document",
        )

    assert store.rows_by_digest == {}
    assert storage.uploaded == ["sha256/notice.pdf"]
    assert storage.deleted == ["sha256/notice.pdf"]


@pytest.mark.asyncio
async def test_persist_preserves_original_error_when_cleanup_also_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run test persist preserves original error when cleanup also fails."""
    path = tmp_path / "notice.pdf"
    path.write_bytes(b"%PDF-1.7\ncontent")
    store = FakeArtifactStore(persist_error=RuntimeError("db write failed"))
    storage = FakeStorage(delete_error=RuntimeError("cleanup failed"))
    monkeypatch.setattr(artifacts_module, "upload_file", storage.upload)
    monkeypatch.setattr(artifacts_module, "delete_file", storage.delete)

    with pytest.raises(RuntimeError, match="db write failed"):
        await persist_acquired_artifact(
            store.session_factory,  # ty: ignore[invalid-argument-type]
            AcquiredArtifact(path=path, file_name="notice.pdf", mime_type="application/pdf"),
            modality="document",
        )

    assert store.rows_by_digest == {}
    assert storage.deleted == ["sha256/notice.pdf"]


@pytest.mark.asyncio
async def test_persist_does_not_upload_or_create_record_when_validation_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run test persist does not upload or create record when validation fails."""
    path = tmp_path / "bad.png"
    path.write_bytes(b"not-a-png")
    store = FakeArtifactStore()
    storage = FakeStorage()
    monkeypatch.setattr(artifacts_module, "upload_file", storage.upload)
    monkeypatch.setattr(artifacts_module, "delete_file", storage.delete)

    with pytest.raises(ArtifactValidationError):
        await persist_acquired_artifact(
            store.session_factory,  # ty: ignore[invalid-argument-type]
            AcquiredArtifact(path=path, file_name="bad.png", mime_type="image/png"),
            modality="image",
        )

    assert store.rows_by_digest == {}
    assert storage.uploaded == []


@pytest.mark.asyncio
async def test_persist_reuses_canonical_identity_for_identical_bytes_under_different_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run test persist reuses canonical identity for identical bytes under different names."""
    content = b"%PDF-1.7\nshared-bytes"
    first_path = tmp_path / "first.pdf"
    second_path = tmp_path / "second.pdf"
    first_path.write_bytes(content)
    second_path.write_bytes(content)
    store = FakeArtifactStore()
    storage = FakeStorage()
    monkeypatch.setattr(artifacts_module, "upload_file", storage.upload)
    monkeypatch.setattr(artifacts_module, "delete_file", storage.delete)

    first = await persist_acquired_artifact(
        store.session_factory,  # ty: ignore[invalid-argument-type]
        AcquiredArtifact(path=first_path, file_name="first.pdf", mime_type="application/pdf"),
        modality="document",
    )
    second = await persist_acquired_artifact(
        store.session_factory,  # ty: ignore[invalid-argument-type]
        AcquiredArtifact(path=second_path, file_name="second.pdf", mime_type="application/pdf"),
        modality="document",
    )

    assert second.artifact_id == first.artifact_id
    assert second.sha256_digest == first.sha256_digest
    assert second.storage_uri == first.storage_uri
    assert len(store.rows_by_digest) == 1
    assert len(storage.uploaded) == 1
