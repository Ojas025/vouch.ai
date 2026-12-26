"""Align the database schema with the current ORM models."""

from alembic import op

revision = "d7b4a2f1c9e8"
down_revision = "c3a24f71b201"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Run upgrade."""
    op.execute(
        "ALTER TABLE investigations "
        "ADD COLUMN IF NOT EXISTS tool_call_limit INTEGER DEFAULT 30 NOT NULL, "
        "ADD COLUMN IF NOT EXISTS tool_calls_used INTEGER DEFAULT 0 NOT NULL"
    )
    op.execute(
        "ALTER TABLE investigations ADD CONSTRAINT ck_valid_tool_call_limits "
        "CHECK (tool_call_limit >= 0 AND tool_calls_used >= 0)"
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS investigation_tool_budgets (
            investigation_id UUID NOT NULL,
            tool_name VARCHAR(64) NOT NULL,
            tool_calls_used INTEGER DEFAULT 0 NOT NULL,
            created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
            PRIMARY KEY (investigation_id, tool_name),
            CONSTRAINT uq_investigation_tool_budget UNIQUE (investigation_id, tool_name),
            CONSTRAINT ck_tool_budget_calls_used_nonnegative CHECK (tool_calls_used >= 0),
            CONSTRAINT fk_investigation_tool_budget_investigation
                FOREIGN KEY (investigation_id)
                REFERENCES investigations (investigation_id)
                ON DELETE CASCADE
        )
        """
    )

    op.execute(
        "ALTER TABLE evidence_ledger "
        "DROP CONSTRAINT IF EXISTS uq_evidence_ledger_investigation_dedupe_key"
    )
    op.execute("DROP INDEX IF EXISTS idx_evidence_ledger_watermark")

    for column in (
        "ledger_seq",
        "kind",
        "producer_type",
        "producer_id",
        "tool_name",
        "tool_version",
        "prompt_version",
        "model_id",
        "sandbox_id",
        "artifact_sha256",
        "dedupe_key",
        "entity_ids",
        "content_hash",
    ):
        op.execute(f"ALTER TABLE evidence_ledger DROP COLUMN IF EXISTS {column}")

    op.execute(
        "DO $$ BEGIN "
        "CREATE TYPE supersessionreason AS ENUM "
        "('COMPLEMENTS', 'CONTRADICTS', 'SUPPORTS', 'SUPERSEDES'); "
        "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
    )
    op.execute(
        "ALTER TABLE evidence_ledger "
        "ADD COLUMN IF NOT EXISTS supersedes_evidence_id UUID, "
        "ADD COLUMN IF NOT EXISTS supersession_reason supersessionreason"
    )
    op.execute(
        "ALTER TABLE evidence_ledger "
        "ADD CONSTRAINT fk_evidence_supersession_investigation "
        "FOREIGN KEY (investigation_id, supersedes_evidence_id) "
        "REFERENCES evidence_ledger (investigation_id, evidence_id)"
    )
    op.execute(
        "ALTER TABLE evidence_ledger "
        "ADD CONSTRAINT uq_evidence_supersession UNIQUE (supersedes_evidence_id)"
    )
    op.execute(
        "ALTER TABLE evidence_ledger "
        "ADD CONSTRAINT ck_evidence_no_self_supersession "
        "CHECK (supersedes_evidence_id <> evidence_id)"
    )
    op.execute(
        "ALTER TABLE evidence_ledger "
        "ADD CONSTRAINT ck_evidence_supersession_consistency "
        "CHECK ((supersedes_evidence_id IS NULL) = (supersession_reason IS NULL))"
    )


def downgrade() -> None:
    """Run downgrade."""
    op.execute(
        "ALTER TABLE evidence_ledger DROP CONSTRAINT IF EXISTS ck_evidence_supersession_consistency"
    )
    op.execute(
        "ALTER TABLE evidence_ledger DROP CONSTRAINT IF EXISTS ck_evidence_no_self_supersession"
    )
    op.execute("ALTER TABLE evidence_ledger DROP CONSTRAINT IF EXISTS uq_evidence_supersession")
    op.execute(
        "ALTER TABLE evidence_ledger DROP CONSTRAINT IF EXISTS fk_evidence_supersession_investigation"
    )
    op.execute("ALTER TABLE evidence_ledger DROP COLUMN IF EXISTS supersession_reason")
    op.execute("ALTER TABLE evidence_ledger DROP COLUMN IF EXISTS supersedes_evidence_id")
    op.execute("DROP TYPE IF EXISTS supersessionreason")

    op.execute("DROP TABLE IF EXISTS investigation_tool_budgets")
    op.execute("ALTER TABLE investigations DROP CONSTRAINT IF EXISTS ck_valid_tool_call_limits")
    op.execute("ALTER TABLE investigations DROP COLUMN IF EXISTS tool_calls_used")
    op.execute("ALTER TABLE investigations DROP COLUMN IF EXISTS tool_call_limit")
