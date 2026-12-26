"""Frozen schema replacement for the data model hierarchy."""

from alembic import op

revision = "c3a24f71b201"
down_revision = "a49c768cba37"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Run upgrade."""
    op.execute(  # noqa: SCT201
        "DROP TABLE IF EXISTS evidence_relationships, evidence_entities, entity_acquisitions, evidence_ledger, node_executions, tasks, tool_calls, entities, artifacts CASCADE"
    )
    op.execute(
        "CREATE TABLE artifacts (\n\tartifact_id UUID NOT NULL, \n\tsha256_digest VARCHAR NOT NULL, \n\tmodality VARCHAR(20) NOT NULL, \n\tmime_type VARCHAR(100), \n\tsize_bytes BIGINT NOT NULL, \n\tfile_name TEXT, \n\tstorage_uri TEXT, \n\tdigest_verified BOOLEAN DEFAULT false NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (artifact_id), \n\tCONSTRAINT ck_artifacts_sha256_digest CHECK (sha256_digest ~ '^[0-9a-f]{64}$'), \n\tUNIQUE (sha256_digest)\n)"
    )
    op.execute(
        "CREATE TABLE entities (\n\tentity_id UUID NOT NULL, \n\tentity_type VARCHAR(30) NOT NULL, \n\tinvestigation_id UUID NOT NULL, \n\tpayload JSONB NOT NULL, \n\tidentity_key VARCHAR(64) NOT NULL, \n\tartifact_id UUID, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (entity_id), \n\tCONSTRAINT uq_entity_investigation_id UNIQUE (investigation_id, entity_id), \n\tCONSTRAINT ck_entities_entity_type CHECK (entity_type IN ('artifact', 'phone', 'upi_vpa', 'ifsc', 'amount', 'url', 'email', 'apk_package', 'file_sha256', 'brand', 'name', 'domain', 'ipv4', 'ipv6', 'certificate_fingerprint', 'other')), \n\tCONSTRAINT uq_entities_type_value UNIQUE (investigation_id, entity_type, identity_key), \n\tFOREIGN KEY(investigation_id) REFERENCES investigations (investigation_id), \n\tFOREIGN KEY(artifact_id) REFERENCES artifacts (artifact_id)\n)"
    )
    op.execute(
        "CREATE TABLE node_executions (\n\tnode_execution_id UUID NOT NULL, \n\tinvestigation_id UUID NOT NULL, \n\tnode_name VARCHAR(100) NOT NULL, \n\ttask_id UUID, \n\tstatus VARCHAR(20) NOT NULL, \n\tstarted_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tfinished_at TIMESTAMP WITH TIME ZONE, \n\tPRIMARY KEY (node_execution_id), \n\tCONSTRAINT uq_node_execution_investigation_id UNIQUE (investigation_id, node_execution_id), \n\tFOREIGN KEY(investigation_id) REFERENCES investigations (investigation_id)\n)"
    )
    op.execute(
        "CREATE TABLE tasks (\n\ttask_id UUID NOT NULL, \n\tinvestigation_id UUID NOT NULL, \n\torchestrator_node_execution_id UUID NOT NULL, \n\tassigned_to VARCHAR(30) NOT NULL, \n\tobjective TEXT NOT NULL, \n\tscoped_refs JSONB DEFAULT '[]'::jsonb NOT NULL, \n\tlimits JSONB, \n\tPRIMARY KEY (task_id), \n\tCONSTRAINT uq_task_investigation_id UNIQUE (investigation_id, task_id), \n\tFOREIGN KEY(investigation_id) REFERENCES investigations (investigation_id), \n\tFOREIGN KEY(orchestrator_node_execution_id) REFERENCES node_executions (node_execution_id)\n)"
    )
    op.execute(
        "CREATE TABLE tool_calls (\n\ttool_call_id UUID NOT NULL, \n\tinvestigation_id UUID NOT NULL, \n\ttask_id UUID, \n\tidempotency_key VARCHAR(64), \n\tstatus VARCHAR(20) DEFAULT 'running' NOT NULL, \n\tattempts INTEGER DEFAULT 0 NOT NULL, \n\tagent_role VARCHAR(30) NOT NULL, \n\ttool_name VARCHAR(64) NOT NULL, \n\ttool_version VARCHAR(16) NOT NULL, \n\targuments JSONB NOT NULL, \n\tis_error BOOLEAN NOT NULL, \n\tfailure_reason VARCHAR(30), \n\tresult JSONB, \n\tresult_truncated BOOLEAN DEFAULT false NOT NULL, \n\tduration_ms INTEGER NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tcompleted_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (tool_call_id), \n\tCONSTRAINT uq_tool_call_investigation_id UNIQUE (investigation_id, tool_call_id), \n\tCONSTRAINT ck_tool_calls_failure_reason CHECK (failure_reason IS NULL OR failure_reason IN ('tool_not_found', 'unauthorized_tool_access', 'rate_limit_reached', 'invalid_arguments', 'budget_exceeded', 'tool_timeout', 'tool_error', 'output_validation_failed', 'approval_rejected', 'network_disallowed')), \n\tCONSTRAINT ck_tool_calls_terminal_state CHECK ((is_error = false AND result IS NOT NULL AND failure_reason IS NULL) OR (is_error = true AND result IS NULL)), \n\tFOREIGN KEY(investigation_id) REFERENCES investigations (investigation_id), \n\tFOREIGN KEY(task_id) REFERENCES tasks (task_id), \n\tUNIQUE (idempotency_key)\n)"
    )
    op.execute(
        "CREATE INDEX idx_tool_calls_investigation ON tool_calls (investigation_id, completed_at)"
    )
    op.execute("CREATE INDEX idx_tool_calls_task ON tool_calls (task_id) WHERE task_id IS NOT NULL")
    op.execute(
        "CREATE TABLE entity_acquisitions (\n\tacquisition_id UUID NOT NULL, \n\tinvestigation_id UUID NOT NULL, \n\tentity_id UUID NOT NULL, \n\tacquisition_type VARCHAR(20) NOT NULL, \n\tsource_submission_id UUID, \n\tsource_artifact_id UUID, \n\tsource_tool_call_id UUID, \n\tsource_entity_id UUID, \n\tnode_execution_id UUID, \n\tcontext JSONB DEFAULT '{}'::jsonb NOT NULL, \n\tPRIMARY KEY (acquisition_id), \n\tCONSTRAINT ck_entity_acquisitions_one_source CHECK (num_nonnulls(source_submission_id, source_artifact_id, source_tool_call_id, source_entity_id) = 1), \n\tCONSTRAINT ck_entity_acquisitions_type CHECK (acquisition_type IN ('submitted','extracted','discovered')), \n\tCONSTRAINT fk_acquisition_entity_investigation FOREIGN KEY(investigation_id, entity_id) REFERENCES entities (investigation_id, entity_id), \n\tCONSTRAINT fk_acquisition_source_entity_investigation FOREIGN KEY(investigation_id, source_entity_id) REFERENCES entities (investigation_id, entity_id), \n\tFOREIGN KEY(investigation_id) REFERENCES investigations (investigation_id), \n\tFOREIGN KEY(entity_id) REFERENCES entities (entity_id), \n\tFOREIGN KEY(source_submission_id) REFERENCES submissions (id), \n\tFOREIGN KEY(source_artifact_id) REFERENCES artifacts (artifact_id), \n\tFOREIGN KEY(source_tool_call_id) REFERENCES tool_calls (tool_call_id), \n\tFOREIGN KEY(source_entity_id) REFERENCES entities (entity_id), \n\tFOREIGN KEY(node_execution_id) REFERENCES node_executions (node_execution_id)\n)"
    )
    op.execute(
        "CREATE TABLE evidence_ledger (\n\tevidence_id UUID NOT NULL, \n\tinvestigation_id UUID NOT NULL, \n\tpayload TEXT NOT NULL, \n\ttrust VARCHAR(30) NOT NULL, \n\ttask_id UUID, \n\ttool_call_id UUID, \n\tnode_execution_id UUID NOT NULL, \n\tobserved_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tdedupe_key VARCHAR(64) NOT NULL, \n\tcontent_hash VARCHAR(64) NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (evidence_id), \n\tCONSTRAINT uq_evidence_ledger_investigation_dedupe_key UNIQUE (investigation_id, dedupe_key), \n\tCONSTRAINT uq_evidence_investigation_id UNIQUE (investigation_id, evidence_id), \n\tCONSTRAINT fk_evidence_node_execution_investigation FOREIGN KEY(investigation_id, node_execution_id) REFERENCES node_executions (investigation_id, node_execution_id), \n\tCONSTRAINT fk_evidence_task_investigation FOREIGN KEY(investigation_id, task_id) REFERENCES tasks (investigation_id, task_id), \n\tCONSTRAINT fk_evidence_tool_call_investigation FOREIGN KEY(investigation_id, tool_call_id) REFERENCES tool_calls (investigation_id, tool_call_id), \n\tFOREIGN KEY(investigation_id) REFERENCES investigations (investigation_id), \n\tFOREIGN KEY(task_id) REFERENCES tasks (task_id), \n\tFOREIGN KEY(tool_call_id) REFERENCES tool_calls (tool_call_id), \n\tFOREIGN KEY(node_execution_id) REFERENCES node_executions (node_execution_id)\n)"
    )
    op.execute(
        "CREATE INDEX idx_evidence_ledger_investigation ON evidence_ledger (investigation_id)"
    )
    op.execute("CREATE INDEX idx_evidence_ledger_task ON evidence_ledger (task_id)")
    op.execute(
        "CREATE TABLE evidence_entities (\n\tinvestigation_id UUID NOT NULL, \n\tevidence_id UUID NOT NULL, \n\tentity_id UUID NOT NULL, \n\tPRIMARY KEY (investigation_id, evidence_id, entity_id), \n\tFOREIGN KEY(investigation_id, evidence_id) REFERENCES evidence_ledger (investigation_id, evidence_id), \n\tFOREIGN KEY(investigation_id, entity_id) REFERENCES entities (investigation_id, entity_id), \n\tFOREIGN KEY(investigation_id) REFERENCES investigations (investigation_id)\n)"
    )
    op.execute(
        "CREATE TABLE evidence_relationships (\n\trelationship_id UUID NOT NULL, \n\tinvestigation_id UUID NOT NULL, \n\tsource_evidence_id UUID NOT NULL, \n\ttarget_evidence_id UUID NOT NULL, \n\trelationship_type VARCHAR(20) NOT NULL, \n\tPRIMARY KEY (relationship_id), \n\tCONSTRAINT ck_evidence_relationship_type CHECK (relationship_type IN ('supports','contradicts','complements','supersedes')), \n\tCONSTRAINT ck_evidence_relationship_not_self CHECK (source_evidence_id <> target_evidence_id), \n\tFOREIGN KEY(investigation_id, source_evidence_id) REFERENCES evidence_ledger (investigation_id, evidence_id), \n\tFOREIGN KEY(investigation_id, target_evidence_id) REFERENCES evidence_ledger (investigation_id, evidence_id), \n\tFOREIGN KEY(investigation_id) REFERENCES investigations (investigation_id)\n)"
    )


def downgrade() -> None:
    """Run downgrade."""
    op.execute(
        "DROP TABLE IF EXISTS evidence_relationships, evidence_entities, entity_acquisitions, evidence_ledger, node_executions, tasks, tool_calls, entities, artifacts CASCADE"
    )
