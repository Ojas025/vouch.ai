from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4
import datetime
import time

from langgraph.types import Send
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from vouch.agents.llm import LLMClient
from vouch.agents.middlewares.tool_call import ToolCallMiddleware
from vouch.agents.models import AgentRole, EntityCandidate, EvidenceCandidateBatch, HypothesesOutput, InvestigationState, OrchestratorOutput, Status, Synthesis, SynthesisOutput, Task, TaskExecutionInput, TaskPlan, VerifierOutput, WorkerResult
from vouch.agents.registry import PROFILES, TOOLSETS
from vouch.agents.utils import load_prompt
from vouch.context import WorkerContext
from vouch.db.models import Artifacts, Entities, EntityAcquisitions, NodeExecutions, Submission, TaskRecords, ToolCalls
from vouch.decision import DecisionRecord, DecisionStatus, Verdict
from vouch.ledger.models import Evidence, EvidenceDraft
from vouch.logger import get_logger
from vouch.metrics import record_counter, record_duration
from vouch.observability.context import bind_correlation
from vouch.observability.spans import ATTR_INVESTIGATION_ID, ATTR_NODE_EXECUTION_ID, ATTR_TASK_ID, SPAN_NODE_EXECUTE, SPAN_TASK_EXECUTE, span

from langgraph.graph import StateGraph, START, END
from langchain.agents import create_agent
from langchain.agents.middleware import ToolRetryMiddleware
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from vouch.preprocessing.entities import normalize_entity
from vouch.security import EntityRef, Provenance, TrustLevel
from vouch.tools.exceptions import RetryableToolError

"""
Anything that the model MUST do -> a tool
Anything that MUST happen -> node code
"""

logger = get_logger(__name__)

@dataclass
class AgentRuntimeContext:
    investigation_id: UUID
    agent_role: AgentRole
    task_id: UUID | None = None

def build_agent(ctx: WorkerContext, role: AgentRole):
    """Build a LangChain agent for the given role."""
    try:
        tools = []
        for tool in TOOLSETS[role]:
            t = ctx.tool_registry.resolve(tool)
            if t is not None:
                tools.append(t.handler)

        profile = PROFILES[role]

    except ValueError:
        logger.exception("Invalid model profile", extra={"event": "agent.profile_invalid", "component": "agents", "role": str(role), "outcome": "failure"})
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
                on_failure="continue"
            ),
            ToolCallMiddleware(gateway=ctx.tool_gateway),
        ],
        context_schema=AgentRuntimeContext
    )

async def materialize_drafts(ctx, submission_id: UUID, investigation_id: UUID, node_execution_id: UUID, candidates: EvidenceCandidateBatch, task: Task):
    drafts: list[EvidenceDraft] = []
    refs: dict[str, set[str]] = {}
    entity_candidates: dict[tuple[str, str], EntityCandidate] = {}
    entity_source_refs: dict[tuple[str, str], list] = {}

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
                insert(Entities).values(
                    entity_type=entity_type,
                    investigation_id=investigation_id,
                    payload={"observed_value": entity.observed_value},
                    identity_key=identity_key,
                ).on_conflict_do_nothing(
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
            entity_ids[(entity_type, identity_key)] = entity_id

        for source_type, source_ids in refs.items():
            if source_type not in id_column:
                continue
            column = id_column[source_type]
            source_uuids = [UUID(source_id) for source_id in source_ids]
            result = await session.scalars(
                select(column).where(column.in_(source_uuids))
            )
            valid_refs[source_type] = {str(source_id) for source_id in result.all()}

        for entity_type, entity in entity_candidates.items():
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
            r for r in candidate.source_refs
            if r.source_id in valid_refs.get(r.source_type, set())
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
            entity_ids[(entity.entity_type.value, normalize_entity(entity.entity_type, entity.observed_value))]
            for entity in candidate.entity_candidates
        ]
        tool_call_refs = [
            UUID(ref.source_id)
            for ref in sr
            if ref.source_type == "tool_call"
        ]

        drafts.append(EvidenceDraft(
            investigation_id=investigation_id,
            kind=candidate.kind,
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
                observed_at=datetime.datetime.now(datetime.timezone.utc),
            ),
        ))

    return drafts

def validate_and_accept_drafts(drafts: list[EvidenceDraft]) -> list[Evidence]:
    """
    Validate and accept a batch of EvidenceDrafts, returning a list of accepted Evidence.
    """
    accepted: list[Evidence] = []

    for draft in drafts:
        # Validate the draft
        if not draft.source_refs:
            logger.warning("Draft has no source references", extra={"event": "evidence.draft_missing_sources", "component": "agents", "outcome": "skipped"})
            continue

        if not draft.payload.strip():
            logger.warning("Draft has empty payload", extra={"event": "evidence.draft_empty", "component": "agents", "outcome": "skipped"})
            continue

        if draft.node_execution_id is None:
            logger.warning("Draft has no node execution provenance", extra={"event": "evidence.draft_missing_provenance", "component": "agents", "outcome": "skipped"})
            continue

        # Additional validation logic can be added here (e.g., schema checks, trust level checks)

        # Accept the draft as Evidence
        evidence = Evidence(
            evidence_id=str(uuid4()),
            investigation_id=draft.investigation_id,
            node_execution_id=draft.node_execution_id,
            task_id=draft.task_id,
            tool_call_id=draft.tool_call_id,
            kind=draft.kind,
            payload=draft.payload,
            entity_ids=draft.entity_ids,
            trust=draft.trust,
            observed_at=draft.provenance.observed_at,
        )

        accepted.append(evidence)

    return accepted

def validate_tasks(tasks: list[Task]) -> bool:
    """
    Validate the proposed task set from the orchestrator agent.
    Ensure that tasks are well-formed, within budget, and do not conflict with each other.
    """

    # Check for duplicate task IDs
    task_ids = [task.task_id for task in tasks]
    if len(task_ids) != len(set(task_ids)):
        logger.warning("Duplicate task IDs found in proposed tasks.")
        return False

    # Check for valid assigned_to roles
    for task in tasks:
        if task.assigned_to not in AgentRole:
            logger.warning("Task has invalid assigned role", extra={"event": "task.assigned_role_invalid", "component": "agents", "role": str(task.assigned_to), "outcome": "rejected"})
            return False

    # Additional validation logic can be added here (e.g., budget checks, recursion limits)

    return True

async def build_graph(ctx: WorkerContext):
    """
    Build and compile the LangGraph investigation workflow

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

    agents = {
        role: build_agent(ctx, role)
        for role in AgentRole
    }

    async def run_persisted_node(node_name: str, investigation_id: UUID, operation, task_id: UUID | None = None):
        started_at = datetime.datetime.now(datetime.timezone.utc)
        async with ctx.session_factory() as session:
            async with session.begin():
                node_execution_id = (
                    await session.execute(
                        insert(NodeExecutions).values(
                            investigation_id=investigation_id,
                            node_name=node_name,
                            task_id=task_id,
                            status="running",
                            started_at=started_at,
                        ).returning(NodeExecutions.node_execution_id)
                    )
                ).scalar_one()

        started = time.perf_counter()
        try:
            with bind_correlation(
                investigation_id=str(investigation_id),
                task_id=str(task_id) if task_id else None,
                node_execution_id=str(node_execution_id),
                entry_point="graph",
            ):
                with span(
                    SPAN_TASK_EXECUTE if task_id else SPAN_NODE_EXECUTE,
                    {
                        ATTR_INVESTIGATION_ID: str(investigation_id),
                        ATTR_NODE_EXECUTION_ID: str(node_execution_id),
                        **({ATTR_TASK_ID: str(task_id)} if task_id else {}),
                    },
                ):
                    result = await operation(node_execution_id)
                status = "completed"
                record_counter("vouch.node.executions", "Graph node executions", attributes={"node": node_name, "outcome": "completed"})
                return result
        except BaseException:
            status = "failed"
            record_counter("vouch.node.executions", "Graph node executions", attributes={"node": node_name, "outcome": "failed"})
            raise
        finally:
            record_duration("vouch.node.duration", "Graph node execution duration", (time.perf_counter() - started) * 1000, attributes={"node": node_name})
            async with ctx.session_factory() as session:
                async with session.begin():
                    await session.execute(
                        update(NodeExecutions)
                        .where(NodeExecutions.node_execution_id == node_execution_id)
                        .values(
                            status=status,
                            finished_at=datetime.datetime.now(datetime.timezone.utc),
                        )
                    )

    async def execute_task(state: TaskExecutionInput):
        task: Task = state["task"]

        async def operation(node_execution_id: UUID):
            agent = agents[task.assigned_to]
            result = await agent.ainvoke(
                {
                    "messages": [{
                        "role": "user", "content": task.model_dump_json(indent=2)
                    }]
                },
                context=AgentRuntimeContext(
                    investigation_id=state["investigation_id"],
                    agent_role=task.assigned_to,
                    task_id=task.task_id,
                ),
            )

            batch = EvidenceCandidateBatch.model_validate(result["structured_response"])
            drafts = await materialize_drafts(
                ctx,
                state["submission_id"],
                state["investigation_id"],
                node_execution_id,
                batch,
                task,
            )

            return {
                "drafts": drafts,
                "worker_results": [WorkerResult(
                    task_id=task.task_id,
                    agent=task.assigned_to,
                    status=Status.COMPLETED,
                    candidate_count=len(batch.candidates),
                    errors=[],
                )],
            }

        return await run_persisted_node(
            task.assigned_to.value,
            state["investigation_id"],
            operation,
            task.task_id,
        )

    async def ledger_writer(state: InvestigationState):
        try:
            drafts = state["drafts"]

            accepted: list[Evidence] = validate_and_accept_drafts(drafts)
            await ctx.ledger.append_evidence_batch(accepted)

        except Exception as e:
            logger.exception("Ledger write failed", extra={"event": "ledger.write_failed", "component": "agents", "investigation_id": str(state["investigation_id"]), "error_category": type(e).__name__, "outcome": "failure"})
            raise

        return {
            "drafts": [],
            "accepted_evidences": [e.evidence_id for e in accepted],

        }

    async def hypothesis(state: InvestigationState):
        async def operation(_: UUID):
            result = await agents[AgentRole.HYPOTHESIS_AGENT].ainvoke(
                {
                    "messages": [{
                        "role": "user",
                        "content": "Generate hypotheses based on the following evidence: {}".format(
                            state["accepted_evidences"],
                        )
                    }]
                },
                context=AgentRuntimeContext(
                    investigation_id=state["investigation_id"],
                    agent_role=AgentRole.HYPOTHESIS_AGENT,
                ),
            )
            structured = HypothesesOutput.model_validate(result["structured_response"])
            return {"hypotheses": structured.hypotheses}

        return await run_persisted_node("hypotheses_agent", state["investigation_id"], operation)

    async def verifier(state: InvestigationState):
        async def operation(_: UUID):
            result = await agents[AgentRole.VERIFIER].ainvoke(
                {
                    "messages": [{
                        "role": "user",
                        "content": "Verify the following evidence: {} and hypotheses: {}\n\nOriginal request: {}".format(
                            state["accepted_evidences"],
                            state["hypotheses"],
                            state["original_request"]
                        )
                    }]
                },
                context=AgentRuntimeContext(
                    investigation_id=state["investigation_id"],
                    agent_role=AgentRole.VERIFIER,
                ),
            )
            structured = VerifierOutput.model_validate(result["structured_response"])
            return {
                "verdict": structured.verdict,
                "hypotheses": [],
                "accepted_evidences": [],
                "verifier_assessments": structured.verifier_assessments,
            }

        return await run_persisted_node("verifier", state["investigation_id"], operation)

    async def synthesis(state: InvestigationState):
        async def operation(_: UUID):
            result = await agents[AgentRole.SYNTHESIS].ainvoke(
                {
                    "messages": [{
                        "role": "user",
                        "content": "Based on the following verdict, it's supporting and refuting claims, and the original request, synthesize a final report: {}".format(
                            state["verdict"],
                        )
                    }]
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
                        status=DecisionStatus.DECIDED if structured.decision != "inconclusive" else DecisionStatus.INSUFFICIENT_EVIDENCE,
                        verdicts=[state["verdict"]] if state["verdict"] else [],
                        resolved_hypotheses_ids=[],
                        unresolved_hypotheses_ids=[],
                        contradictions=[],
                        evidence_confidence="medium",
                        evidence_freshness="mixed",
                        decided_at=datetime.datetime.now(datetime.timezone.utc),
                    ),
                    response=structured.response,
                )
            }

        return await run_persisted_node("synthesis", state["investigation_id"], operation)

    async def orchestrator(state: InvestigationState):
        async def operation(node_execution_id: UUID):
            if state["iterations"] == 0:
                msg = state["original_request"]
            else:
                msg = "Original request: {}\n\nCurrent findings: {}".format(
                    state["original_request"],
                    state["verifier_assessments"]
                )

            result = await agents[AgentRole.ORCHESTRATOR].ainvoke(
                {
                    "messages": [{
                        "role": "user",
                        "content": msg,
                    }]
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
                async with ctx.session_factory() as session:
                    async with session.begin():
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

            return {
                "task_plan": TaskPlan(
                    investigation_id=state["investigation_id"],
                    tasks=tasks,
                    disposition=disposition,
                ),
                "orchestrator_node_execution_id": node_execution_id,
                "iterations": state["iterations"] + 1,
            }

        return await run_persisted_node("orchestrator", state["investigation_id"], operation)

    def delegate_tasks(state: InvestigationState):
        plan = state["task_plan"]

        if not plan or not plan.tasks:
            logger.warning("No tasks to delegate", extra={"event": "task.delegation_empty", "component": "agents", "investigation_id": str(state["investigation_id"]), "outcome": "skipped"})
            return []

        return [
            Send("execute_task", {
                "investigation_id": state["investigation_id"],
                "submission_id": state["submission_id"],
                "task": task,
                "input_message": state["original_request"]
            })
            for task in plan.tasks
        ]

    def task_validation_routing(state: InvestigationState):
        plan = state["task_plan"]

        if not plan:
            return "no_actionable_tasks"

        if not plan.tasks:
            return "no_actionable_tasks"

        if plan.disposition == "dispatch":
            return "delegate_tasks"
        else:
            return plan.disposition

    try:
        # Use a connection pool for checkpointer as multiple concurrent investigations may be running and writing to the same Postgres database.
        checkpointer = AsyncPostgresSaver(ctx.db_pool)
        await checkpointer.setup()

        builder = StateGraph(InvestigationState)

        builder.add_node("orchestrator", orchestrator)
        builder.add_node("delegate_tasks", delegate_tasks)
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
                "delegate_tasks": "delegate_tasks",
                "no_actionable_tasks": "verifier",
                "blocked": "verifier",
                "malformed_tasks": "verifier"
            })
        builder.add_edge("delegate_tasks", "execute_task")
        builder.add_edge("execute_task", "ledger_writer")
        builder.add_edge("ledger_writer", "hypotheses_agent")
        builder.add_edge("hypotheses_agent", "verifier")
        builder.add_conditional_edges(
            "verifier",
            lambda state: "synthesis" if state["verdict"] is not None else "continue",
            {
                "synthesis": "synthesis",
                "continue": "orchestrator"
            }
        )
        builder.add_edge("synthesis", END)

        return builder.compile(checkpointer=checkpointer)

    except Exception as e:
        logger.exception("Agent graph construction failed", extra={"event": "graph.build_failed", "component": "agents", "error_category": type(e).__name__, "outcome": "failure"})
        raise
