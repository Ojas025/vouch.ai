"""repair persistence schema

Revision ID: e81f4c2a9b10
Revises: d7b4a2f1c9e8
Create Date: 2026-12-21 00:00:00.000000

"""
from alembic import op
import sqlalchemy as sa

revision = 'e81f4c2a9b10'
down_revision = 'd7b4a2f1c9e8'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # investigations: restore FK to submissions and enforce uniqueness
    with op.batch_alter_table('investigations') as batch_op:
        batch_op.create_foreign_key(
            'fk_investigations_submission_id',
            'submissions',
            ['submission_id'],
            ['id'],
        )
        batch_op.create_unique_constraint(
            'uq_investigations_investigation_id_submission_id',
            ['investigation_id', 'submission_id'],
        )

    # artifacts: align columns with the intended persistence schema
    inspector = sa.inspect(op.get_bind())
    artifact_cols = {c['name'] for c in inspector.get_columns('artifacts')}

    with op.batch_alter_table('artifacts') as batch_op:
        if 'submission_id' in artifact_cols:
            for fk in inspector.get_foreign_keys('artifacts'):
                if fk.get('constrained_columns') == ['submission_id']:
                    batch_op.drop_constraint(
                        fk['name'], type_='foreignkey', if_exists=True
                    )
                    break
            batch_op.drop_column('submission_id')

        if 'minio_status' in artifact_cols:
            batch_op.drop_column('minio_status')

        if 'file_name' in artifact_cols:
            batch_op.drop_column('file_name')

        if 'digest_verified' in artifact_cols:
            batch_op.drop_column('digest_verified')

        if 'size_bytes' in artifact_cols:
            batch_op.alter_column(
                'size_bytes',
                new_column_name='file_size_bytes',
                existing_type=sa.BigInteger(),
            )

    # artifacts: drop rows that cannot reference stored content, then require it
    if 'storage_uri' in artifact_cols:
        op.execute('DELETE FROM artifacts WHERE storage_uri IS NULL')
        with op.batch_alter_table('artifacts') as batch_op:
            batch_op.alter_column(
                'storage_uri',
                existing_type=sa.String(),
                nullable=False,
            )

    op.add_column(
        'entity_acquisitions',
        sa.Column('primary_source_type', sa.String(length=20), nullable=True),
    )
    op.add_column(
        'entity_acquisitions',
        sa.Column('dedupe_key', sa.String(length=64), nullable=True),
    )
    op.execute(
        """
        UPDATE entity_acquisitions SET primary_source_type = CASE
            WHEN source_submission_id IS NOT NULL THEN 'submission'
            WHEN source_artifact_id IS NOT NULL THEN 'artifact'
            WHEN source_tool_call_id IS NOT NULL THEN 'tool_call'
            WHEN source_entity_id IS NOT NULL THEN 'entity'
        END
        """
    )
    op.execute(
        "UPDATE entity_acquisitions SET dedupe_key = repeat(md5(acquisition_id::text), 2)"
    )
    op.alter_column(
        'entity_acquisitions', 'primary_source_type', nullable=False
    )
    op.alter_column('entity_acquisitions', 'dedupe_key', nullable=False)
    op.drop_constraint(
        'ck_entity_acquisitions_one_source', 'entity_acquisitions', type_='check'
    )
    op.create_check_constraint(
        'ck_entity_acquisitions_primary_source',
        """
        (primary_source_type = 'submission' AND source_submission_id IS NOT NULL)
        OR (primary_source_type = 'artifact' AND source_artifact_id IS NOT NULL)
        OR (primary_source_type = 'tool_call' AND source_tool_call_id IS NOT NULL)
        OR (primary_source_type = 'entity' AND source_entity_id IS NOT NULL)
        """,
        table_name='entity_acquisitions',
    )
    op.create_unique_constraint(
        'uq_entity_acquisition_dedupe',
        'entity_acquisitions',
        ['investigation_id', 'dedupe_key'],
    )

    # evidence_ledger: payload becomes a structured JSONB finding object
    op.execute(
        "ALTER TABLE evidence_ledger "
        "ALTER COLUMN payload TYPE JSONB USING jsonb_build_object('finding', payload)"
    )

    op.add_column(
        'evidence_ledger',
        sa.Column('content_hash', sa.String(length=64), nullable=True),
    )
    op.add_column(
        'evidence_ledger',
        sa.Column('dedupe_key', sa.String(length=64), nullable=True),
    )
    op.execute(
        "UPDATE evidence_ledger SET content_hash = repeat(md5(payload::text), 2)"
    )
    op.execute(
        """
        UPDATE evidence_ledger SET dedupe_key = repeat(md5(
            investigation_id::text || ':' || payload::text || ':'
            || coalesce(task_id::text, '') || ':' || coalesce(tool_call_id::text, '')
        ), 2)
        """
    )
    op.alter_column('evidence_ledger', 'content_hash', nullable=False)
    op.alter_column('evidence_ledger', 'dedupe_key', nullable=False)
    op.create_unique_constraint(
        'uq_evidence_investigation_dedupe',
        'evidence_ledger',
        ['investigation_id', 'dedupe_key'],
    )
    op.create_check_constraint(
        'ck_evidence_not_self_superseded',
        'supersedes_evidence_id IS NULL OR supersedes_evidence_id <> evidence_id',
        table_name='evidence_ledger',
    )

    # evidence_relationships 'supersedes' rows: lossless copy onto evidence_ledger
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM evidence_relationships
                WHERE relationship_type = 'supersedes'
                GROUP BY source_evidence_id
                HAVING count(*) > 1
            ) THEN
                RAISE EXCEPTION
                    'duplicate supersedes relationships for a source evidence id';
            END IF;
        END $$;
        """
    )
    op.execute(
        """
        UPDATE evidence_ledger e
        SET supersedes_evidence_id = r.target_evidence_id,
            supersession_reason = COALESCE(e.supersession_reason, 'correction')
        FROM evidence_relationships r
        WHERE r.relationship_type = 'supersedes'
          AND r.source_evidence_id = e.evidence_id
          AND r.investigation_id = e.investigation_id
          AND (
              e.supersedes_evidence_id IS NULL
              OR e.supersedes_evidence_id = r.target_evidence_id
          )
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM evidence_relationships r
                LEFT JOIN evidence_ledger e
                  ON e.evidence_id = r.source_evidence_id
                 AND e.investigation_id = r.investigation_id
                WHERE r.relationship_type = 'supersedes'
                  AND (
                      e.evidence_id IS NULL
                      OR e.supersedes_evidence_id IS DISTINCT FROM r.target_evidence_id
                  )
            ) THEN
                RAISE EXCEPTION
                    'supersedes relationship does not match copied evidence value';
            END IF;
        END $$;
        """
    )
    op.execute(
        "DELETE FROM evidence_relationships WHERE relationship_type = 'supersedes'"
    )

    op.drop_constraint(
        'ck_evidence_relationship_type',
        'evidence_relationships',
        type_='check',
    )
    op.create_check_constraint(
        'ck_evidence_relationship_type',
        "relationship_type IN ('supports', 'contradicts', 'complements')",
        table_name='evidence_relationships',
    )

    op.execute(
        """
        ALTER TABLE evidence_ledger
        ADD CONSTRAINT fk_evidence_supersedes_investigation
        FOREIGN KEY (investigation_id, supersedes_evidence_id)
        REFERENCES evidence_ledger (investigation_id, evidence_id)
        """
    )

    # tasks: composite FK to node_executions replaces the c3 simple FK
    op.drop_constraint(
        'tasks_orchestrator_node_execution_id_fkey', 'tasks', type_='foreignkey'
    )
    op.create_foreign_key(
        'fk_task_orchestrator_node_execution_investigation',
        'tasks',
        'node_executions',
        ['investigation_id', 'orchestrator_node_execution_id'],
        ['investigation_id', 'node_execution_id'],
    )

    # node_executions: composite FK to tasks (d7 has no simple task FK to drop)
    op.create_foreign_key(
        'fk_node_execution_task_investigation',
        'node_executions',
        'tasks',
        ['investigation_id', 'task_id'],
        ['investigation_id', 'task_id'],
    )

    # tool_calls: composite FK to tasks replaces the c3 simple task FK
    op.drop_constraint(
        'tool_calls_task_id_fkey', 'tool_calls', type_='foreignkey'
    )
    op.create_foreign_key(
        'fk_tool_call_task_investigation',
        'tool_calls',
        'tasks',
        ['investigation_id', 'task_id'],
        ['investigation_id', 'task_id'],
    )

    # entity_acquisitions: drop simple FKs; submission/artifact simple FKs stay
    for fk_name in (
        'entity_acquisitions_entity_id_fkey',
        'entity_acquisitions_source_entity_id_fkey',
        'entity_acquisitions_source_tool_call_id_fkey',
        'entity_acquisitions_node_execution_id_fkey',
    ):
        op.drop_constraint(fk_name, 'entity_acquisitions', type_='foreignkey')

    op.create_foreign_key(
        'fk_acquisition_source_tool_call_investigation',
        'entity_acquisitions',
        'tool_calls',
        ['investigation_id', 'source_tool_call_id'],
        ['investigation_id', 'tool_call_id'],
    )
    op.create_foreign_key(
        'fk_acquisition_node_execution_investigation',
        'entity_acquisitions',
        'node_executions',
        ['investigation_id', 'node_execution_id'],
        ['investigation_id', 'node_execution_id'],
    )
    op.create_foreign_key(
        'fk_acquisition_submission_investigation',
        'entity_acquisitions',
        'investigations',
        ['investigation_id', 'source_submission_id'],
        ['investigation_id', 'submission_id'],
    )

    # tool_calls: non-terminal rows must not carry a completion timestamp
    op.execute(
        "UPDATE tool_calls SET completed_at = NULL "
        "WHERE status IN ('running', 'retryable_failed')"
    )
    op.alter_column(
        'tool_calls',
        'completed_at',
        existing_type=sa.DateTime(timezone=True),
        existing_nullable=False,
        server_default=None,
        nullable=True,
    )
    op.create_check_constraint(
        'ck_tool_calls_completed_at_state',
        "(status IN ('running', 'retryable_failed') AND completed_at IS NULL)"
        " OR (status IN ('completed', 'failed') AND completed_at IS NOT NULL)",
        table_name='tool_calls',
    )


def downgrade() -> None:
    raise RuntimeError('irreversible repair migration')
