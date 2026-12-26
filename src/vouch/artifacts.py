"""Provide the artifacts module."""

import asyncio
import base64
import hashlib
import hmac
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vouch.db.models import Artifacts, Entities, EntityAcquisitions
from vouch.logger import get_logger
from vouch.minio_client import delete_file, upload_file
from vouch.utils import uuid7

logger = get_logger(__name__)


MAX_ARTIFACT_SIZE_BYTES = 25 * 1024 * 1024


class ArtifactValidationError(ValueError):
    """Represent ArtifactValidationError."""

    pass


@dataclass(frozen=True)
class AcquiredArtifact:
    """Represent AcquiredArtifact."""

    path: Path
    file_name: str
    mime_type: str
    source: str = "unknown"
    provider_sha256: str | None = None

    @property
    def file_size_bytes(self) -> int:
        """Implement the file size bytes operation."""
        return self.path.stat().st_size


@dataclass(frozen=True)
class PersistedArtifact:
    """Represent PersistedArtifact."""

    artifact_id: UUID
    sha256_digest: str
    storage_uri: str
    file_size_bytes: int


def validate_acquired_artifact(artifact: AcquiredArtifact) -> AcquiredArtifact:
    """Run validate acquired artifact."""
    if not artifact.path.is_file():
        raise ArtifactValidationError("artifact file is missing")

    if artifact.file_size_bytes <= 0 or artifact.file_size_bytes > MAX_ARTIFACT_SIZE_BYTES:
        raise ArtifactValidationError("artifact size is outside the allowed limit")

    if "/" in artifact.file_name or "\\" in artifact.file_name or "\x00" in artifact.file_name:
        raise ArtifactValidationError("artifact filename is invalid")

    with artifact.path.open("rb") as file:
        signature = file.read(8)

    signatures = {
        "application/pdf": signature.startswith(b"%PDF-"),
        "image/png": signature.startswith(b"\x89PNG\r\n\x1a\n"),
        "image/jpeg": signature.startswith(b"\xff\xd8\xff"),
        "application/vnd.android.package-archive": signature.startswith(b"PK\x03\x04"),
    }
    if not signatures.get(artifact.mime_type, False):
        raise ArtifactValidationError("artifact MIME type does not match its content")

    if artifact.provider_sha256:
        digest = _file_digest(artifact.path)
        encoded_digest = base64.b64encode(bytes.fromhex(digest)).decode("ascii")
        if not (
            hmac.compare_digest(digest, artifact.provider_sha256.lower())
            or hmac.compare_digest(encoded_digest, artifact.provider_sha256)
        ):
            raise ArtifactValidationError("artifact digest does not match its source digest")

    return artifact


async def persist_acquired_artifact(
    session_factory: async_sessionmaker[AsyncSession],
    artifact: AcquiredArtifact,
    modality: str,
) -> PersistedArtifact:
    """Persist acquired media as a content-addressed artifact row."""
    validate_acquired_artifact(artifact)
    digest = await asyncio.to_thread(_file_digest, artifact.path)

    async with session_factory() as session:
        existing = await session.scalar(select(Artifacts).where(Artifacts.sha256_digest == digest))
        if existing is not None:
            return PersistedArtifact(
                existing.artifact_id,
                existing.sha256_digest,
                existing.storage_uri,
                existing.file_size_bytes,
            )

    storage_uri = await upload_file(artifact.path)

    try:
        async with session_factory() as session, session.begin():
            stmt = (
                insert(Artifacts)
                .values(
                    artifact_id=uuid7(),
                    sha256_digest=digest,
                    storage_uri=storage_uri,
                    modality=modality,
                    mime_type=artifact.mime_type,
                    file_size_bytes=artifact.file_size_bytes,
                    file_name=artifact.file_name,
                    status="stored",
                )
                .on_conflict_do_nothing(index_elements=["sha256_digest"])
                .returning(Artifacts)
            )
            persisted = (await session.execute(stmt)).scalar_one_or_none()

            if persisted is None:
                persisted = await session.scalar(
                    select(Artifacts).where(Artifacts.sha256_digest == digest)
                )
                if persisted is None:
                    raise RuntimeError("artifact persistence race lost without canonical row")
    except Exception:
        object_key = _storage_object_key(storage_uri)
        try:
            await delete_file(object_key)
        except Exception:
            logger.warning(
                "failed to clean up uploaded artifact after persistence error",
                extra={"event": "artifact.cleanup_failed", "object_key": object_key},
                exc_info=True,
            )
        raise  # noqa: SCT102

    return PersistedArtifact(
        persisted.artifact_id,
        persisted.sha256_digest,
        persisted.storage_uri,
        persisted.file_size_bytes,
    )


def _storage_object_key(storage_uri: str) -> str:
    parts = storage_uri.split("/", 3)
    return parts[3] if storage_uri.startswith("s3://") and len(parts) == 4 else storage_uri  # noqa: SCT103


def _file_digest(file_path: Path) -> str:
    """Digest is computed from the stored bytes because provider-reported hashes may be absent."""
    hasher = hashlib.sha256()
    with file_path.open("rb") as file:
        for chunk in iter(lambda: file.read(8192), b""):
            hasher.update(chunk)
    return hasher.hexdigest()  # noqa: SCT102


async def persist_artifact(
    session: AsyncSession,
    file_path: Path,
    investigation_id: UUID,
    acquisition_type: str,
    primary_source_type: str,
    modality: str,
    mime_type: str | None,
    source_submission_id: UUID | None = None,
    source_tool_call_id: UUID | None = None,
    source_entity_id: UUID | None = None,
    node_execution_id: UUID | None = None,
) -> UUID:
    """Run persist artifact."""
    data = await asyncio.to_thread(file_path.read_bytes)
    digest = hashlib.sha256(data).hexdigest()
    file_size_bytes = len(data)

    storage_uri = await upload_file(file_path)

    artifact_id = uuid7()
    stmt = (
        insert(Artifacts)
        .values(
            artifact_id=artifact_id,
            sha256_digest=digest,
            storage_uri=storage_uri,
            modality=modality,
            mime_type=mime_type,
            file_size_bytes=file_size_bytes,
        )
        .on_conflict_do_update(
            index_elements=["sha256_digest"],
            set_={"sha256_digest": digest},
        )
        .returning(Artifacts.artifact_id)
    )
    canonical_artifact_id = (await session.execute(stmt)).scalar_one()

    stmt = (
        insert(Entities)
        .values(
            entity_id=uuid7(),
            investigation_id=investigation_id,
            entity_type="artifact",
            identity_key=digest,
            payload={"filename": file_path.name},
            artifact_id=canonical_artifact_id,
        )
        .on_conflict_do_update(
            index_elements=["investigation_id", "entity_type", "identity_key"],
            set_={"artifact_id": canonical_artifact_id},
        )
        .returning(Entities.entity_id)
    )
    entity_id = (await session.execute(stmt)).scalar_one()

    source_map = {
        "submission": source_submission_id,
        "artifact": canonical_artifact_id,
        "tool_call": source_tool_call_id,
        "entity": source_entity_id,
    }

    if primary_source_type not in source_map:
        raise ValueError(
            f"Unknown primary_source_type: {primary_source_type!r}. "
            f"Must be one of: {', '.join(source_map.keys())}"
        )

    primary_source_id = source_map[primary_source_type]
    if primary_source_id is None:
        raise ValueError(
            f"primary_source_type is {primary_source_type!r} "
            f"but no {primary_source_type} id was provided"
        )

    dedupe_input = f"{investigation_id}|{entity_id}|{acquisition_type}|{primary_source_type}|{primary_source_id}"
    dedupe_key = hashlib.sha256(dedupe_input.encode()).hexdigest()

    stmt = (
        insert(EntityAcquisitions)
        .values(
            acquisition_id=uuid7(),
            investigation_id=investigation_id,
            entity_id=entity_id,
            acquisition_type=acquisition_type,
            primary_source_type=primary_source_type,
            dedupe_key=dedupe_key,
            source_submission_id=source_submission_id,
            source_artifact_id=canonical_artifact_id,
            source_tool_call_id=source_tool_call_id,
            source_entity_id=source_entity_id,
            node_execution_id=node_execution_id,
        )
        .on_conflict_do_nothing(
            index_elements=["investigation_id", "dedupe_key"],
        )
    )
    await session.execute(stmt)

    await session.flush()

    return canonical_artifact_id
