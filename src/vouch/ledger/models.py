"""Provide the models module."""

from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from vouch.security import EntityIdRef, EntityRef, Provenance, TrustLevel


class SourceRef(BaseModel):
    """Represent SourceRef."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_type: Literal["submission", "tool_call", "artifact", "entity"]
    source_id: str = Field(min_length=1, max_length=128)


class AcquisitionType(StrEnum):
    """Represent AcquisitionType."""

    SUBMITTED = "submitted"
    EXTRACTED = "extracted"
    DISCOVERED = "discovered"


class EntityAcquisition(BaseModel):
    """Represent EntityAcquisition."""

    acquisition_id: UUID
    investigation_id: UUID
    entity_id: UUID
    acquisition_type: AcquisitionType
    source_submission_id: UUID | None = None
    source_artifact_id: UUID | None = None
    source_tool_call_id: UUID | None = None
    source_entity_id: UUID | None = None
    node_execution_id: UUID | None = None
    context: dict = Field(default_factory=dict)  # ty: ignore[missing-type-argument]


class NodeExecution(BaseModel):
    """Represent NodeExecution."""

    node_execution_id: UUID
    investigation_id: UUID
    node_name: str
    task_id: UUID | None = None
    status: Literal["running", "completed", "failed"]
    started_at: datetime
    finished_at: datetime | None = None


class EvidenceRelationshipType(StrEnum):
    """Represent EvidenceRelationshipType."""

    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    COMPLEMENTS = "complements"
    SUPERSEDES = "supersedes"


class EvidenceRelationship(BaseModel):
    """Represent EvidenceRelationship."""

    relationship_id: UUID
    investigation_id: UUID
    source_evidence_id: UUID
    target_evidence_id: UUID
    relationship_type: EvidenceRelationshipType


class EvidenceDraft(BaseModel):
    """Application-validated evidence, awaiting ledger commit."""

    investigation_id: UUID
    payload: str = Field(min_length=1, max_length=1200)

    source_refs: list[SourceRef]
    entity_refs: list[EntityRef] = Field(default_factory=list)
    entity_ids: list[UUID] = Field(default_factory=list)
    node_execution_id: UUID | None = None
    task_id: UUID | None = None
    tool_call_id: UUID | None = None

    trust: TrustLevel
    provenance: Provenance


# --- Ledger records ---


class Evidence(BaseModel):
    """Append-only. Minted only by the ledger writer."""

    evidence_id: str
    investigation_id: UUID

    supersedes_evidence_id: UUID | None = None
    supersession_reason: str | None = None
    node_execution_id: UUID | None
    task_id: UUID | None = None
    tool_call_id: UUID | None = None
    entity_ids: list[UUID] = Field(default_factory=list)
    payload: str
    trust: TrustLevel
    observed_at: datetime


class LedgerItemSnapshot(BaseModel):
    """What agents read. Immutable; a new ledger write means a new snapshot, never a mutation."""

    investigation_id: str
    evidence_ids: list[Evidence]
    entities: list[EntityIdRef]
    created_at: datetime
