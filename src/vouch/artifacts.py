import asyncio
import hashlib
from pathlib import Path
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.postgresql import insert

from vouch.db.models import Artifacts, Entities, EntityAcquisitions
from vouch.minio_client import upload_file
from vouch.utils import uuid7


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