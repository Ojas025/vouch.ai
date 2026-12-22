from datetime import datetime
from enum import Enum
import uuid

from sqlalchemy import (
    TIMESTAMP,
    Boolean,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql.sqltypes import UUID
from sqlalchemy.dialects.postgresql import JSONB

from vouch.db.base import Base
from vouch.utils import uuid7

"""
    Submission (case file)
        Investigation xN | why: "initial", "re-evidence", "manual"
            BranchJob xN | per modality, per artifact
                attempt xN | retry, wall-clock, sandbox violation
"""

class Submission(Base):
    """An incoming event that the application has accepted."""

    __tablename__ = "submissions"
    __table_args__ = (
        UniqueConstraint(
            "channel",
            "provider_account_id",
            "provider_event_id",
            name="uq_submission"
        ),
    )

    # Primary Key
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid7,
    )

    payload: Mapped[str] = mapped_column(Text)
    sha256_digest: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String(20), server_default="received")

    channel: Mapped[str]
    provider_account_id: Mapped[str] = mapped_column(String, nullable=False)
    recipient_id: Mapped[str | None] = mapped_column(String, nullable=True)
    provider_event_id: Mapped[str] = mapped_column(String, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now()
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now()
    )

class OutboxEvent(Base):
    __tablename__ = "outbox_events"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid7,
    )

    submission_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("submissions.id"),
        nullable=False,
    )

    channel: Mapped[str] = mapped_column(String(20))
    payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # W3C context of the request that created this row; null on older rows.
    trace_context: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    status: Mapped[str] = mapped_column(
        String(30),
        default="pending",
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

class Investigations(Base):
    """An investigation that your application intends to execute. Possible multiple per submission."""

    __tablename__ = "investigations"
    __table_args__ = (
        CheckConstraint(
            """
            status IN (
                'received',
                'processing',
                'completed',
                'dead',
                'failed',
                'retry'
            )
            """,
            name="ck_inv_execution_status"
        ),

        CheckConstraint(
            """
            attempts >= 0 AND max_attempts > 0
            AND attempts <= max_attempts
            """,
            name="ck_inv_execution_attempts"
        ),

        CheckConstraint(
            """
            (
                status = 'processing'
                AND lease_owner IS NOT NULL
                AND lease_expires_at IS NOT NULL
                AND lease_renewed_at IS NOT NULL
            ) OR
            (
                status <> 'processing'
                AND lease_owner IS NULL
                AND lease_expires_at IS NULL
                AND lease_renewed_at IS NULL
            )
            """,
            name="ck_inv_lease_consistency"
        ),

        CheckConstraint(
            """
            status <> 'retry'
            OR not_before IS NOT NULL
            """
        ),

        CheckConstraint(
            """
            tool_call_limit >= 0 AND tool_calls_used >= 0
            """,
            name="ck_valid_tool_call_limits"
        ),

        UniqueConstraint("investigation_id", "submission_id", name="uq_investigation_submission"),

        Index(
            "uq_initial_inv_per_submission",
            "submission_id",
            unique=True,
            postgresql_where=text("reason = 'initial'"),
        )
    )

    investigation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid7,
    )

    submission_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("submissions.id"),
    )

    payload: Mapped[str] = mapped_column(Text)
    sha256_digest: Mapped[str] = mapped_column(String)

    reason: Mapped[str] = mapped_column(String(20))  # "initial" | "re-evidence" | "manual"
    status: Mapped[str] = mapped_column(String(20), server_default="received")

    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, server_default=text("3"))
    not_before: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True
    )

    tool_call_limit: Mapped[int] = mapped_column(Integer, server_default=text("30"))
    tool_calls_used: Mapped[int] = mapped_column(Integer, server_default=text("0"))

    tool_budgets: Mapped[list["InvestigationToolBudgets"]] = relationship(
        back_populates="investigation",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    lease_owner: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=True,
    )
    lease_renewed_at: Mapped[datetime | None] = mapped_column(
        TIMESTAMP(timezone=True),
        nullable=True,
    )
    fencing_token: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))

    result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True
    )

class SupersessionReason(str, Enum):
    COMPLEMENTS = "complements"
    CONTRADICTS = "contradicts"
    SUPPORTS = "supports"
    SUPERSEDES = "supersedes"

class Ledger(Base):
    __tablename__ = "evidence_ledger"
    __table_args__ = (
        UniqueConstraint("investigation_id", "evidence_id", name="uq_evidence_investigation_id"),
        UniqueConstraint("investigation_id", "dedupe_key", name="uq_evidence_investigation_dedupe"),
        ForeignKeyConstraint(["investigation_id", "node_execution_id"], ["node_executions.investigation_id", "node_executions.node_execution_id"], name="fk_evidence_node_execution_investigation"),
        ForeignKeyConstraint(["investigation_id", "task_id"], ["tasks.investigation_id", "tasks.task_id"], name="fk_evidence_task_investigation"),
        ForeignKeyConstraint(["investigation_id", "tool_call_id"], ["tool_calls.investigation_id", "tool_calls.tool_call_id"], name="fk_evidence_tool_call_investigation"),
        ForeignKeyConstraint(["investigation_id", "supersedes_evidence_id"], ["evidence_ledger.investigation_id", "evidence_ledger.evidence_id"], name="fk_evidence_supersedes_investigation"),
        CheckConstraint(
            "supersedes_evidence_id IS NULL OR supersedes_evidence_id <> evidence_id",
            name="ck_evidence_not_self_superseded",
        ),

        Index(
            "idx_evidence_ledger_investigation",
            "investigation_id",
        ),

        Index("idx_evidence_ledger_task", "task_id"),
    )

    evidence_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid7,
    )

    investigation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("investigations.investigation_id"),
        nullable=False,
    )

    # 1. What the evidence asserts
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_entities: Mapped[list["EvidenceEntities"]] = relationship(
        back_populates="evidence",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    trust: Mapped[str] = mapped_column(String(30), nullable=False)
    task_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)

    tool_call_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    node_execution_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)

    supersedes_evidence_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    supersession_reason: Mapped[str | None] = mapped_column(String(30), nullable=True)

    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

class Origin(Enum):
    ORIGINAL = "original"
    DERIVED = "derived"

class Artifacts(Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        CheckConstraint(
            "sha256_digest ~ '^[0-9a-f]{64}$'",
            name="ck_artifacts_sha256_digest",
        ),
    )

    artifact_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True
    )

    sha256_digest: Mapped[str] = mapped_column(
        String,
        unique=True,
    )

    modality: Mapped[str] = mapped_column(String(20), nullable=False)

    mime_type: Mapped[str | None] = mapped_column(String(100), nullable=True)

    file_size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)

    file_name: Mapped[str | None] = mapped_column(String(255), nullable=True)

    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="stored")

    failure_reason: Mapped[str | None] = mapped_column(String(100), nullable=True)

    storage_uri: Mapped[str] = mapped_column(Text, nullable=False)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

class ToolCalls(Base):
    __tablename__ = "tool_calls"
    __table_args__ = (
        UniqueConstraint("investigation_id", "tool_call_id", name="uq_tool_call_investigation_id"),
        CheckConstraint(
            "failure_reason IS NULL OR failure_reason IN ("
            "'tool_not_found', 'unauthorized_tool_access', 'rate_limit_reached', "
            "'invalid_arguments', 'budget_exceeded', 'tool_timeout', 'tool_error', "
            "'output_validation_failed', 'approval_rejected', 'network_disallowed')",
            name="ck_tool_calls_failure_reason",
        ),
        CheckConstraint(
            "(is_error = false AND result IS NOT NULL AND failure_reason IS NULL)"
            " OR (is_error = true AND result IS NULL)",
            name="ck_tool_calls_terminal_state",
        ),
        CheckConstraint(
            "(status IN ('running', 'retryable_failed') AND completed_at IS NULL)"
            " OR (status IN ('completed', 'failed') AND completed_at IS NOT NULL)",
            name="ck_tool_calls_completed_at_state",
        ),
        ForeignKeyConstraint(
            ["investigation_id", "task_id"],
            ["tasks.investigation_id", "tasks.task_id"],
            name="fk_tool_call_task_investigation",
        ),
        Index(
            "idx_tool_calls_investigation",
            "investigation_id",
            "completed_at",
        ),
        Index(
            "idx_tool_calls_task",
            "task_id",
            postgresql_where=text("task_id IS NOT NULL"),
        ),
    )

    tool_call_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid7,
    )

    investigation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("investigations.investigation_id"),
        nullable=False,
    )

    task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        nullable=True,
    )

    idempotency_key: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        unique=True,
    )

    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default=text("'running'")) # completed, failed, retryable_failed

    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))

    agent_role: Mapped[str] = mapped_column(String(30), nullable=False)

    tool_name: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_version: Mapped[str] = mapped_column(String(16), nullable=False)

    arguments: Mapped[dict] = mapped_column(JSONB, nullable=False)

    is_error: Mapped[bool] = mapped_column(Boolean, nullable=False)
    failure_reason: Mapped[str | None] = mapped_column(String(30), nullable=True)
    result: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    result_truncated: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default=text("false"),
    )

    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

class Entities(Base):
    __tablename__ = "entities"
    __table_args__ = (
        UniqueConstraint("investigation_id", "entity_id", name="uq_entity_investigation_id"),
        CheckConstraint(
            "entity_type IN ("
            "'artifact', 'phone', 'upi_vpa', 'ifsc', 'amount', 'url', 'email', 'apk_package', "
            "'file_sha256', 'brand', 'name', 'domain', 'ipv4', 'ipv6', "
            "'certificate_fingerprint', 'other')",
            name="ck_entities_entity_type",
        ),
        UniqueConstraint(
            "investigation_id",
            "entity_type",
            "identity_key",
            name="uq_entities_type_value",
        ),
    )

    entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid7,
    )

    entity_type: Mapped[str] = mapped_column(String(30), nullable=False)
    investigation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("investigations.investigation_id"), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    identity_key: Mapped[str] = mapped_column(String(64), nullable=False)
    artifact_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("artifacts.artifact_id"), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

class TaskRecords(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        UniqueConstraint("investigation_id", "task_id", name="uq_task_investigation_id"),
        ForeignKeyConstraint(
            ["investigation_id", "orchestrator_node_execution_id"],
            ["node_executions.investigation_id", "node_executions.node_execution_id"],
            name="fk_task_orchestrator_node_execution_investigation",
            use_alter=True,
        ),
    )

    task_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    investigation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("investigations.investigation_id"), nullable=False)
    orchestrator_node_execution_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    assigned_to: Mapped[str] = mapped_column(String(30), nullable=False)
    objective: Mapped[str] = mapped_column(Text, nullable=False)
    scoped_refs: Mapped[list] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    limits: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

class NodeExecutions(Base):
    __tablename__ = "node_executions"
    __table_args__ = (
        UniqueConstraint("investigation_id", "node_execution_id", name="uq_node_execution_investigation_id"),
        ForeignKeyConstraint(
            ["investigation_id", "task_id"],
            ["tasks.investigation_id", "tasks.task_id"],
            name="fk_node_execution_task_investigation",
        ),
    )

    node_execution_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid7)
    investigation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("investigations.investigation_id"), nullable=False)
    node_name: Mapped[str] = mapped_column(String(100), nullable=False)
    task_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

class EntityAcquisitions(Base):
    __tablename__ = "entity_acquisitions"
    __table_args__ = (
        UniqueConstraint("investigation_id", "dedupe_key", name="uq_entity_acquisition_dedupe"),
        CheckConstraint(
            "(primary_source_type = 'submission' AND source_submission_id IS NOT NULL)"
            " OR (primary_source_type = 'artifact' AND source_artifact_id IS NOT NULL)"
            " OR (primary_source_type = 'tool_call' AND source_tool_call_id IS NOT NULL)"
            " OR (primary_source_type = 'entity' AND source_entity_id IS NOT NULL)",
            name="ck_entity_acquisitions_primary_source",
        ),
        CheckConstraint("acquisition_type IN ('submitted','extracted','discovered')", name="ck_entity_acquisitions_type"),
        ForeignKeyConstraint(["investigation_id", "entity_id"], ["entities.investigation_id", "entities.entity_id"], name="fk_acquisition_entity_investigation"),
        ForeignKeyConstraint(["investigation_id", "source_entity_id"], ["entities.investigation_id", "entities.entity_id"], name="fk_acquisition_source_entity_investigation"),
        ForeignKeyConstraint(["investigation_id", "source_tool_call_id"], ["tool_calls.investigation_id", "tool_calls.tool_call_id"], name="fk_acquisition_source_tool_call_investigation"),
        ForeignKeyConstraint(["investigation_id", "node_execution_id"], ["node_executions.investigation_id", "node_executions.node_execution_id"], name="fk_acquisition_node_execution_investigation"),
        ForeignKeyConstraint(["investigation_id", "source_submission_id"], ["investigations.investigation_id", "investigations.submission_id"], name="fk_acquisition_submission_investigation"),
    )
    acquisition_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid7)
    investigation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("investigations.investigation_id"), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    acquisition_type: Mapped[str] = mapped_column(String(20), nullable=False)
    primary_source_type: Mapped[str] = mapped_column(String(20), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(64), nullable=False)
    source_submission_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("submissions.id"))
    source_artifact_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("artifacts.artifact_id"))
    source_tool_call_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    source_entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    node_execution_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    context: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

class EvidenceEntities(Base):
    __tablename__ = "evidence_entities"
    __table_args__ = (
        ForeignKeyConstraint(["investigation_id", "evidence_id"], ["evidence_ledger.investigation_id", "evidence_ledger.evidence_id"]),
        ForeignKeyConstraint(["investigation_id", "entity_id"], ["entities.investigation_id", "entities.entity_id"]),
    )
    investigation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("investigations.investigation_id"), primary_key=True)
    evidence_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)

    evidence: Mapped["Ledger"] = relationship(
        back_populates="evidence_entities",
    )

class EvidenceRelationships(Base):
    __tablename__ = "evidence_relationships"
    __table_args__ = (
        UniqueConstraint("source_evidence_id", "target_evidence_id", name="uq_relationship"),
        CheckConstraint("relationship_type IN ('supports','contradicts','complements')", name="ck_evidence_relationship_type"),
        CheckConstraint("source_evidence_id <> target_evidence_id", name="ck_evidence_relationship_not_self"),
        ForeignKeyConstraint(["investigation_id", "source_evidence_id"], ["evidence_ledger.investigation_id", "evidence_ledger.evidence_id"]),
        ForeignKeyConstraint(["investigation_id", "target_evidence_id"], ["evidence_ledger.investigation_id", "evidence_ledger.evidence_id"]),
    )
    relationship_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid7)
    investigation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("investigations.investigation_id"), nullable=False)
    source_evidence_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    target_evidence_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    relationship_type: Mapped[str] = mapped_column(String(20), nullable=False)

class InvestigationToolBudgets(Base):
    __tablename__ = "investigation_tool_budgets"
    __table_args__ = (
        UniqueConstraint(
            "investigation_id",
            "tool_name",
            name="uq_investigation_tool_budget",
        ),
        CheckConstraint(
            "tool_calls_used >= 0",
            name="ck_tool_budget_calls_used_nonnegative",
        ),
    )

    investigation_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "investigations.investigation_id",
            ondelete="CASCADE",
        ),
        primary_key=True,
        nullable=False,
    )

    tool_name: Mapped[str] = mapped_column(String(64), primary_key=True, nullable=False)

    tool_calls_used: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
    )

    investigation: Mapped["Investigations"] = relationship(
        back_populates="tool_budgets",
    )
