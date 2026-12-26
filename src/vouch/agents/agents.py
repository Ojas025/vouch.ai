"""Provide the agents module."""

import asyncio
import datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from langchain.agents import create_agent
from langchain.agents.middleware import ToolRetryMiddleware
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from vouch.agents.llm import LLMClient
from vouch.agents.middlewares.tool_call import ToolCallMiddleware
from vouch.agents.models import (
    AgentRole,
    EntityCandidate,
    EvidenceCandidateBatch,
    HypothesesOutput,
    InvestigationState,
    OrchestratorOutput,
    Status,
    Synthesis,
    SynthesisOutput,
    Task,
    TaskExecutionInput,
    TaskLimits,
    TaskPlan,
    VerifierOutput,
    WorkerResult,
)
from vouch.agents.registry import PROFILES, TOOLSETS
from vouch.agents.utils import agent_node, load_prompt
from vouch.api.models import InvestigationStage, SSEEventEnvelope, SSEEventType
from vouch.context import WorkerContext
from vouch.db.models import (
    Artifacts,
    Entities,
    EntityAcquisitions,
    Submission,
    TaskRecords,
    ToolCalls,
)
from vouch.decision import DecisionRecord, DecisionStatus
from vouch.events import publish_sse_event
from vouch.ingestion import Channel
from vouch.ledger.models import Evidence, EvidenceDraft
from vouch.logger import get_logger
from vouch.observability.context import current_correlation
from vouch.preprocessing.entities import normalize_entity
from vouch.security import EntityRef, Provenance, TrustLevel
from vouch.tools.exceptions import RetryableToolError

"""
Anything that the model MUST do -> a tool
Anything that MUST happen -> node code
"""

logger = get_logger(__name__)

DEFAULT_LIMITS = TaskLimits()
MAX_TASKS_PER_ITERATION = 5


@dataclass
class AgentRuntimeContext:
    """Represent AgentRuntimeContext."""

    investigation_id: UUID
    agent_role: AgentRole
    task_id: UUID | None = None


def build_agent(ctx: WorkerContext, role: AgentRole) -> Any:  # noqa: ANN401
    """Build a LangChain agent for the given role."""
    try:
        tools = []
        for tool in TOOLSETS[role]:
            t = ctx.tool_registry.resolve(tool)
            if t is not None:
                tools.append(t.handler)

        profile = PROFILES[role]

    except ValueError:
        logger.exception(
            "Invalid model profile",
            extra={
                "event": "agent.profile_invalid",
                "component": "agents",
                "role": str(role),
                "outcome": "failure",
            },
        )
        raise

    system_prompt_path = Path(__file__).parent / "prompts" / f"{role.value}.prompt.md"
    system_prompt = load_prompt(system_prompt_path)
    client = LLMClient(profile.llm_profile, system_prompt=system_prompt)

    return create_agent(
        model=client.base_model,
        tools=tools,
        name=role.value,
        system_prompt=system_prompt,
        response_format=profile.llm_profile.output_model,
        middleware=[
            ToolRetryMiddleware(
                max_retries=2,
                retry_on=(RetryableToolError,),
                backoff_factor=2.0,
                initial_delay=1.0,
                max_delay=10.0,
                jitter=True,
                on_failure="continue",
            ),
            ToolCallMiddleware(gateway=ctx.tool_gateway),
        ],
        context_schema=AgentRuntimeContext,
    )


async def materialize_drafts(  # noqa: C901
    ctx: Any,  # noqa: ANN401
    submission_id: UUID,
    investigation_id: UUID,
    node_execution_id: UUID,
    candidates: EvidenceCandidateBatch,
    task: Task,
) -> Any:  # noqa: ANN401
    """Run materialize drafts."""
    drafts: list[EvidenceDraft] = []
    refs: dict[str, set[str]] = {}
    entity_candidates: dict[tuple[str, str], EntityCandidate] = {}
    entity_source_refs: dict[tuple[str, str], list] = {}  # ty: ignore[missing-type-argument]

    for candidate in candidates.candidates:
        for ref in candidate.source_refs:
            refs.setdefault(ref.source_type, set()).add(ref.source_id)

        for entity in candidate.entity_candidates:
            normalized_value = normalize_entity(entity.entity_type, entity.observed_value)
            key = (entity.entity_type.value, normalized_value)
            entity_candidates[key] = entity
            entity_source_refs.setdefault(key, []).extend(entity.source_refs)

    valid_refs: dict[str, set[str]] = {}
    id_column = {
        "submission": Submission.id,
        "artifact": Artifacts.artifact_id,
        "tool_call": ToolCalls.tool_call_id,
        "entity": Entities.entity_id,
    }
    entity_ids: dict[tuple[str, str], UUID] = {}

    async with ctx.session_factory() as session:
        for (entity_type, identity_key), entity in entity_candidates.items():
            await session.execute(
                insert(Entities)
                .values(
                    entity_type=entity_type,
                    investigation_id=investigation_id,
                    payload={"observed_value": entity.observed_value},
                    identity_key=identity_key,
                )
                .on_conflict_do_nothing(
                    index_elements=[
                        Entities.investigation_id,
                        Entities.entity_type,
                        Entities.identity_key,
                    ]
                )
            )

            entity_id = await session.scalar(
                select(Entities.entity_id).where(
                    Entities.investigation_id == investigation_id,
                    Entities.entity_type == entity_type,
                    Entities.identity_key == identity_key,
                )
            )
            if entity_id is None:
                raise RuntimeError("Materialized entity could not be loaded")
            entity_ids[(entity_type, identity_key)] = entity_id  # noqa: SCT102

        for source_type, source_ids in refs.items():
            if source_type not in id_column:
                continue
            column = id_column[source_type]  # noqa: SCT102
            source_uuids = [UUID(source_id) for source_id in source_ids]
            result = await session.scalars(select(column).where(column.in_(source_uuids)))
            valid_refs[source_type] = {str(source_id) for source_id in result.all()}

        for entity_type in entity_candidates:
            materialized_entity_id = entity_ids[entity_type]
            for source_ref in entity_source_refs[entity_type]:
                source_id = UUID(source_ref.source_id)
                source_column = {
                    "submission": "source_submission_id",
                    "artifact": "source_artifact_id",
                    "tool_call": "source_tool_call_id",
                    "entity": "source_entity_id",
                }.get(source_ref.source_type)
                if source_column is None:
                    continue

                await session.execute(
                    insert(EntityAcquisitions).values(
                        investigation_id=investigation_id,
                        entity_id=materialized_entity_id,
                        acquisition_type="extracted",
                        node_execution_id=node_execution_id,
                        context={"source_ref": source_ref.source_id},
                        **{source_column: source_id},
                    )
                )

        await session.commit()

    for candidate in candidates.candidates:
        sr = [
            r for r in candidate.source_refs if r.source_id in valid_refs.get(r.source_type, set())
        ]

        existing = {
            (e.entity_type.value, normalize_entity(e.entity_type, e.observed_value))
            for e in candidate.entity_candidates
        }

        en = [
            EntityRef(
                type=entity.entity_type,
                normalized_value=normalized_value,
            )
            for (entity_type, normalized_value), entity in entity_candidates.items()
            if (entity_type, normalized_value) in existing
        ]

        linked_entity_ids = [
            entity_ids[
                (
                    entity.entity_type.value,
                    normalize_entity(entity.entity_type, entity.observed_value),
                )
            ]
            for entity in candidate.entity_candidates
        ]
        tool_call_refs = [UUID(ref.source_id) for ref in sr if ref.source_type == "tool_call"]

        drafts.append(
            EvidenceDraft(
                investigation_id=investigation_id,
                payload=candidate.finding,
                source_refs=sr,
                entity_refs=en,
                entity_ids=linked_entity_ids,
                node_execution_id=node_execution_id,
                task_id=task.task_id,
                tool_call_id=tool_call_refs[0] if tool_call_refs else None,
                trust=TrustLevel.UNTRUSTED_ARTIFACT,
                provenance=Provenance(
                    producer_type="AGENT",
                    producer_id=task.assigned_to.value,
                    tool_name=task.assigned_to.value,
                    tool_version="1.0",
                    model_id=PROFILES[task.assigned_to].llm_profile.model,
                    observed_at=datetime.datetime.now(datetime.UTC),
                ),
            )
        )

    return drafts


def validate_and_accept_drafts(drafts: list[EvidenceDraft]) -> list[Evidence]:
    """Validate and accept a batch of EvidenceDrafts, returning a list of accepted Evidence."""
    accepted: list[Evidence] = []

    for draft in drafts:
        # Validate the draft
        if not draft.source_refs:
            logger.warning(
                "Draft has no source references",
                extra={
                    "event": "evidence.draft_missing_sources",
                    "component": "agents",
                    "outcome": "skipped",
                },
            )
            continue

        if not draft.payload.strip():
            logger.warning(
                "Draft has empty payload",
                extra={
                    "event": "evidence.draft_empty",
                    "component": "agents",
                    "outcome": "skipped",
                },
            )
            continue

        if draft.node_execution_id is None:
            logger.warning(
                "Draft has no node execution provenance",
                extra={
                    "event": "evidence.draft_missing_provenance",
                    "component": "agents",
                    "outcome": "skipped",
                },
            )
            continue

        # Additional validation logic can be added here (e.g., schema checks, trust level checks)

        # Accept the draft as Evidence
        evidence = Evidence(
            evidence_id=str(uuid4()),
            investigation_id=draft.investigation_id,
            node_execution_id=draft.node_execution_id,
            task_id=draft.task_id,
            tool_call_id=draft.tool_call_id,
            payload=draft.payload,
            entity_ids=draft.entity_ids,
            trust=draft.trust,
            observed_at=draft.provenance.observed_at,
        )

        accepted.append(evidence)

    return accepted


def validate_tasks(tasks: list[Task]) -> bool:
    """Validate the proposed task set from the orchestrator agent.

    Ensure that tasks are well-formed, within budget, and do not conflict with each other.
    """
    if len(tasks) > MAX_TASKS_PER_ITERATION and MAX_TASKS_PER_ITERATION > 0:
        logger.warning(
            "Too many tasks proposed by orchestrator",
            extra={
                "event": "task.plan_too_many",
                "component": "agents",
                "proposed_count": len(tasks),
                "max_allowed": MAX_TASKS_PER_ITERATION,
                "outcome": "rejected",
            },
        )
        return False

    # Check for duplicate task IDs
    task_ids = [task.task_id for task in tasks]
    if len(task_ids) != len(set(task_ids)):
        logger.warning("Duplicate task IDs found in proposed tasks.")
        return False

    # Check for valid assigned_to roles
    for task in tasks:
        if task.assigned_to not in AgentRole:
            logger.warning(
                "Task has invalid assigned role",
                extra={
                    "event": "task.assigned_role_invalid",
                    "component": "agents",
                    "role": str(task.assigned_to),
                    "outcome": "rejected",
                },
            )
            return False

    # Additional validation logic can be added here (e.g., budget checks, recursion limits)

    return True


async def is_budget_halted(ctx: WorkerContext, investigation_id: str) -> bool:
    """Run is budget halted."""
    return await ctx.tool_gateway.is_exhausted(investigation_id)


async def build_graph(ctx: WorkerContext) -> Any:  # noqa: C901,PLR0915, ANN401
    """Build and compile the LangGraph investigation workflow.

    Agent responsibilities:
        - Orchestrator: Plan the investigation, assign tasks to agents
        - Task Executor: Execute tasks, generate evidence candidates
        - Ledger Writer: Validate and commit evidence to the ledger
        - Hypothesis Agent: Generate hypotheses based on evidence
        - Verifier: Verify evidence and hypotheses, adversarially challenge claims, point out gaps
        - Synthesis: Synthesize findings, generate final report

    Invariants:
        - An agent cannot expand it's own investigation scope.
        - Untrusted model output cannot directly become accepted evidence.
        - Every piece of evidence must have a source and provenance.
        - Parallel agents must not have conflicting responsibilities, or interfere with each other's state.
        - Repeated execution must not accidentally create duplicate evidence or claims.
        - Every investigation loop must respect resource budgets.
        - A hypotheses must be distinguished from a claim, and a claim must be distinguished from a fact.
        - An inconclusive investigation must be a legitimate outcome, not a failure of the system.
        - Model-generated decisions must pass through application-enforced constraints.
    """
    agents = {role: build_agent(ctx, role) for role in AgentRole}

    @agent_node(
        ctx,
        node_name=lambda state: state["task"].assigned_to.value,
        task_id=lambda state: state["task"].task_id,
    )
    async def execute_task(state: TaskExecutionInput) -> Any:  # noqa: ANN401
        task: Task = state["task"]
        node_execution_id = UUID(current_correlation()["node_execution_id"])

        agent = agents[task.assigned_to]
        await publish_sse_event(
            ctx.redis,
            str(state["submission_id"]),
            Channel.WEB,
            SSEEventEnvelope(
                submission_id=str(state["submission_id"]),
                investigation_id=str(state["investigation_id"]),
                task_id=str(task.task_id),
                node_execution_id=str(node_execution_id),
                node_name=task.assigned_to.value,
                event_type=SSEEventType.PROCESSING,
                stage=InvestigationStage.INVESTIGATING,
                message=None,
                details={"agent": task.assigned_to.value, "status": "started"},
            ),
        )

        try:
            result = await asyncio.wait_for(
                agent.ainvoke(
                    {"messages": [{"role": "user", "content": task.model_dump_json(indent=2)}]},
                    context=AgentRuntimeContext(
                        investigation_id=state["investigation_id"],
                        agent_role=task.assigned_to,
                        task_id=task.task_id,
                    ),
                ),
                timeout=(task.limits or DEFAULT_LIMITS).max_runtime_s,
            )
        except TimeoutError:
            logger.warning(
                "Task execution timed out",
                extra={
                    "event": "task.timeout",
                    "component": "agents",
                    "investigation_id": str(state["investigation_id"]),
                    "task_id": str(task.task_id),
                    "role": task.assigned_to.value,
                    "outcome": "timeout",
                },
            )
            await publish_sse_event(
                ctx.redis,
                str(state["submission_id"]),
                Channel.WEB,
                SSEEventEnvelope(
                    submission_id=str(state["submission_id"]),
                    investigation_id=str(state["investigation_id"]),
                    task_id=str(task.task_id),
                    node_execution_id=str(node_execution_id),
                    node_name=task.assigned_to.value,
                    event_type=SSEEventType.PROCESSING,
                    stage=InvestigationStage.INVESTIGATING,
                    message=None,
                    details={
                        "agent": task.assigned_to.value,
                        "status": "timeout",
                        "candidate_count": 0,
                    },
                ),
            )
            return {  # noqa: SCT103
                "drafts": [],
                "worker_results": [
                    WorkerResult(
                        task_id=task.task_id,
                        agent=task.assigned_to,
                        status=Status.FAILED,
                        candidate_count=0,
                        errors=["Task execution timed out"],
                    )
                ],
            }

        batch = EvidenceCandidateBatch.model_validate(result["structured_response"])
        drafts = await materialize_drafts(
            ctx,
            state["submission_id"],
            state["investigation_id"],
            node_execution_id,
            batch,
            task,
        )
        await publish_sse_event(
            ctx.redis,
            str(state["submission_id"]),
            Channel.WEB,
            SSEEventEnvelope(
                submission_id=str(state["submission_id"]),
                investigation_id=str(state["investigation_id"]),
                task_id=str(task.task_id),
                node_execution_id=str(node_execution_id),
                node_name=task.assigned_to.value,
                event_type=SSEEventType.PROCESSING,
                stage=InvestigationStage.INVESTIGATING,
                message=None,
                details={
                    "agent": task.assigned_to.value,
                    "status": "completed",
                    "candidate_count": len(batch.candidates),
                },
            ),
        )

        return {
            "drafts": drafts,
            "worker_results": [
                WorkerResult(
                    task_id=task.task_id,
                    agent=task.assigned_to,
                    status=Status.COMPLETED,
                    candidate_count=len(batch.candidates),
                    errors=[],
                )
            ],
        }

    async def ledger_writer(state: InvestigationState) -> Any:  # noqa: ANN401
        if any(result.status == Status.FAILED for result in state["worker_results"]):
            return {"drafts": [], "accepted_evidences": []}

        try:
            drafts = state["drafts"]

            accepted: list[Evidence] = validate_and_accept_drafts(drafts)
            await ctx.ledger.append_evidence_batch(accepted)

        except Exception as e:
            logger.exception(
                "Ledger write failed",
                extra={
                    "event": "ledger.write_failed",
                    "component": "agents",
                    "investigation_id": str(state["investigation_id"]),
                    "error_category": type(e).__name__,
                    "outcome": "failure",
                },
            )
            raise

        if accepted:
            await publish_sse_event(
                ctx.redis,
                str(state["submission_id"]),
                Channel.WEB,
                SSEEventEnvelope(
                    submission_id=str(state["submission_id"]),
                    investigation_id=str(state["investigation_id"]),
                    node_name="ledger_writer",
                    event_type=SSEEventType.PROCESSING,
                    stage=InvestigationStage.EVIDENCE,
                    message=f"Added {len(accepted)} findings to the review.",
                    details={"evidence_count": len(accepted)},
                    recipient=state.get("recipient_id"),
                ),
            )

        return {
            "drafts": [],
            "accepted_evidences": [e.evidence_id for e in accepted],
        }

    @agent_node(ctx, "hypotheses_agent")
    async def hypothesis(state: InvestigationState) -> Any:  # noqa: ANN401
        if any(result.status == Status.FAILED for result in state["worker_results"]):
            return {"hypotheses": []}

        snapshot = await ctx.ledger.get_snapshot(str(state["investigation_id"]))

        result = await agents[AgentRole.HYPOTHESIS_AGENT].ainvoke(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": f"Generate hypotheses based on the following snapshot of the evidences: {snapshot}",
                    }
                ]
            },
            context=AgentRuntimeContext(
                investigation_id=state["investigation_id"],
                agent_role=AgentRole.HYPOTHESIS_AGENT,
            ),
        )

        structured = HypothesesOutput.model_validate(result["structured_response"])
        await publish_sse_event(
            ctx.redis,
            str(state["submission_id"]),
            Channel.WEB,
            SSEEventEnvelope(
                submission_id=str(state["submission_id"]),
                investigation_id=str(state["investigation_id"]),
                node_name="hypotheses_agent",
                event_type=SSEEventType.PROCESSING,
                stage=InvestigationStage.HYPOTHESES,
                message=None,
                details={"hypothesis_count": len(structured.hypotheses)},
            ),
        )

        return {"hypotheses": structured.hypotheses}

    @agent_node(ctx, "verifier")
    async def verifier(state: InvestigationState) -> Any:  # noqa: ANN401
        if any(result.status == Status.FAILED for result in state["worker_results"]):
            return {"verdict": None, "verifier_assessments": []}

        result = await agents[AgentRole.VERIFIER].ainvoke(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": "Verify the following hypotheses: {}\n\nOriginal request: {}\n\nQuery the ledger to inspect a particular evidence based on the referenced id".format(
                            state["hypotheses"], state["original_request"]
                        ),
                    }
                ]
            },
            context=AgentRuntimeContext(
                investigation_id=state["investigation_id"],
                agent_role=AgentRole.VERIFIER,
            ),
        )

        structured = VerifierOutput.model_validate(result["structured_response"])
        verdict_counts = {"valid": 0, "invalid": 0, "inconclusive": 0}
        for assessment in structured.verifier_assessments:
            verdict_counts[assessment.status] = verdict_counts.get(assessment.status, 0) + 1
        await publish_sse_event(  # noqa: SCT102
            ctx.redis,
            str(state["submission_id"]),
            Channel.WEB,
            SSEEventEnvelope(
                submission_id=str(state["submission_id"]),
                investigation_id=str(state["investigation_id"]),
                node_name="verifier",
                event_type=SSEEventType.PROCESSING,
                stage=InvestigationStage.VERIFYING,
                message=(
                    f"Double-checking claims: {verdict_counts['valid']} supported, "
                    f"{verdict_counts['inconclusive']} uncertain."
                ),
                details={"verdict_counts": verdict_counts},
                recipient=state.get("recipient_id"),
            ),
        )

        return {
            "verdict": structured.verdict,
            "hypotheses": [],
            "accepted_evidences": [],
            "verifier_assessments": structured.verifier_assessments,
        }

    @agent_node(ctx, "synthesis")
    async def synthesis(state: InvestigationState) -> Any:  # noqa: ANN401
        await publish_sse_event(
            ctx.redis,
            str(state["submission_id"]),
            Channel.WEB,
            SSEEventEnvelope(
                submission_id=str(state["submission_id"]),
                investigation_id=str(state["investigation_id"]),
                node_name="synthesis",
                event_type=SSEEventType.PROCESSING,
                stage=InvestigationStage.SYNTHESIZING,
                message="Writing up your answer.",
                recipient=state.get("recipient_id"),
            ),
        )
        if any(result.status == Status.FAILED for result in state["worker_results"]):  # noqa: SCT101
            structured = SynthesisOutput(
                response="Investigation could not complete because one or more tasks timed out.",
                decision="inconclusive",
            )
        else:
            result = await agents[AgentRole.SYNTHESIS].ainvoke(
                {
                    "messages": [
                        {
                            "role": "user",
                            "content": "Based on the following verdict and assessment, it's supporting and refuting claims, and the original request, synthesize a final report: {}\n\n{} based on the original request - {}".format(
                                state["verdict"],
                                state["verifier_assessments"],
                                state["original_request"],
                            ),
                        }
                    ]
                },
                context=AgentRuntimeContext(
                    investigation_id=state["investigation_id"],
                    agent_role=AgentRole.SYNTHESIS,
                ),
            )

            structured = SynthesisOutput.model_validate(result["structured_response"])

        return {
            "synthesis": Synthesis(
                decision=DecisionRecord(
                    decision_id=uuid4(),
                    investigation_id=state["investigation_id"],
                    status=DecisionStatus.DECIDED
                    if structured.decision != "inconclusive"
                    else DecisionStatus.INSUFFICIENT_EVIDENCE,
                    verdicts=[state["verdict"]] if state["verdict"] else [],
                    resolved_hypotheses_ids=structured.resolved_hypotheses_ids,
                    unresolved_hypotheses_ids=structured.unresolved_hypotheses_ids,
                    contradictions=structured.contradictions,
                    decided_at=datetime.datetime.now(datetime.UTC),
                ),
                evidence_refs=structured.evidence_refs,
                response=structured.response,
            )
        }

    @agent_node(ctx, "orchestrator")
    async def orchestrator(state: InvestigationState) -> Any:  # noqa: ANN401
        node_execution_id = UUID(current_correlation()["node_execution_id"])

        if state["iterations"] == 0:
            msg = state["original_request"]
        else:
            if (state["iterations"] >= DEFAULT_LIMITS.max_iterations) or await is_budget_halted(
                ctx, str(state["investigation_id"])
            ):
                return {
                    "task_plan": TaskPlan(
                        investigation_id=state["investigation_id"],
                        tasks=[],
                        disposition="exhausted",
                    ),
                    "orchestrator_node_execution_id": node_execution_id,
                    "iterations": state["iterations"],
                }

            msg = "Original request: {}\n\nCurrent findings: {}".format(
                state["original_request"], state["verifier_assessments"]
            )

        result = await agents[AgentRole.ORCHESTRATOR].ainvoke(
            {
                "messages": [
                    {
                        "role": "user",
                        "content": msg,
                    }
                ]
            },
            context=AgentRuntimeContext(
                investigation_id=state["investigation_id"],
                agent_role=AgentRole.ORCHESTRATOR,
            ),
        )
        structured = OrchestratorOutput.model_validate(result["structured_response"])
        tasks = structured.tasks if validate_tasks(structured.tasks) else []
        disposition = structured.disposition if tasks or not structured.tasks else "malformed_tasks"

        if not tasks:
            logger.warning(
                "Orchestrator produced no actionable tasks",
                extra={
                    "event": "task.plan_empty",
                    "component": "agents",
                    "investigation_id": state["investigation_id"],
                    "reason": disposition,
                    "outcome": "empty",
                },
            )
        else:
            async with ctx.session_factory() as session, session.begin():
                for task in tasks:
                    await session.execute(
                        insert(TaskRecords).values(
                            task_id=task.task_id,
                            investigation_id=state["investigation_id"],
                            orchestrator_node_execution_id=node_execution_id,
                            assigned_to=task.assigned_to.value,
                            objective=task.objective,
                            scoped_refs=list(task.scoped_refs),
                            limits=task.limits.model_dump(mode="json") if task.limits else None,
                        )
                    )

        await publish_sse_event(
            ctx.redis,
            str(state["submission_id"]),
            Channel.WEB,
            SSEEventEnvelope(
                submission_id=str(state["submission_id"]),
                investigation_id=str(state["investigation_id"]),
                node_execution_id=str(node_execution_id),
                node_name="orchestrator",
                event_type=SSEEventType.PROCESSING,
                stage=InvestigationStage.PLANNING,
                message="Deciding what needs a closer look." if tasks else None,
                details={
                    "task_count": len(tasks),
                    "delegated_to": [task.assigned_to.value for task in tasks],
                    "disposition": disposition,
                },
                recipient=state.get("recipient_id"),
            ),
        )

        return {
            "task_plan": TaskPlan(
                investigation_id=state["investigation_id"],
                tasks=tasks,
                disposition=disposition,
            ),
            "orchestrator_node_execution_id": node_execution_id,
            "iterations": state["iterations"] + 1,
        }

    def delegate_tasks(state: InvestigationState) -> Any:  # noqa: ANN401
        plan = state["task_plan"]

        if not plan or not plan.tasks:
            logger.warning(
                "No tasks to delegate",
                extra={
                    "event": "task.delegation_empty",
                    "component": "agents",
                    "investigation_id": str(state["investigation_id"]),
                    "outcome": "skipped",
                },
            )
            return []

        return [
            Send(
                "execute_task",
                {
                    "investigation_id": state["investigation_id"],
                    "submission_id": state["submission_id"],
                    "task": task,
                    "input_message": state["original_request"],
                },
            )
            for task in plan.tasks
        ]

    def task_validation_routing(state: InvestigationState) -> Any:  # noqa: ANN401
        plan = state["task_plan"]

        if not plan:
            return "no_actionable_tasks"

        if plan.disposition == "exhausted":
            return "exhausted"

        if plan.disposition == "dispatch":
            return delegate_tasks(state)
        return plan.disposition  # noqa: SCT102

    async def verifier_routing(state: InvestigationState) -> str:
        if any(result.status == Status.FAILED for result in state["worker_results"]):
            return "synthesis"

        if state["verdict"] is not None:
            return "synthesis"

        if state["iterations"] >= DEFAULT_LIMITS.max_iterations or await is_budget_halted(
            ctx, str(state["investigation_id"])
        ):
            return "synthesis"

        return "orchestrator"

    try:
        # Use a connection pool for checkpointer as multiple concurrent investigations may be running and writing to the same Postgres database.
        checkpointer = AsyncPostgresSaver(ctx.db_pool)
        await checkpointer.setup()

        builder = StateGraph(InvestigationState)  # ty: ignore[invalid-argument-type]

        builder.add_node("orchestrator", orchestrator)
        builder.add_node("execute_task", execute_task)
        builder.add_node("ledger_writer", ledger_writer)
        builder.add_node("hypotheses_agent", hypothesis)
        builder.add_node("verifier", verifier)
        builder.add_node("synthesis", synthesis)

        builder.add_edge(START, "orchestrator")
        builder.add_conditional_edges(
            "orchestrator",
            task_validation_routing,
            {
                "no_actionable_tasks": "verifier",
                "blocked": "verifier",
                "malformed_tasks": "verifier",
                "exhausted": "synthesis",
            },
        )
        builder.add_edge("execute_task", "ledger_writer")
        builder.add_edge("ledger_writer", "hypotheses_agent")
        builder.add_edge("hypotheses_agent", "verifier")
        builder.add_conditional_edges(
            "verifier",
            verifier_routing,
            {
                "synthesis": "synthesis",
                "continue": "orchestrator",
                "exhausted": "synthesis",
            },
        )
        builder.add_edge("synthesis", END)

        return builder.compile(checkpointer=checkpointer)

    except Exception as e:
        logger.exception(
            "Agent graph construction failed",
            extra={
                "event": "graph.build_failed",
                "component": "agents",
                "error_category": type(e).__name__,
                "outcome": "failure",
            },
        )
        raise
