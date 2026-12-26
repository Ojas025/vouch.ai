"""Provide the gateway module."""

import asyncio
import contextlib
import time
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ValidationError
from redis.asyncio.client import Redis
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql import func, update

from vouch.agents.models import AgentProfile, AgentRole
from vouch.agents.registry import PROFILES
from vouch.api.models import SSEEventEnvelope, SSEEventType
from vouch.db.models import Investigations, InvestigationToolBudgets, ToolCalls
from vouch.events import publish_sse_event
from vouch.ingestion import Channel
from vouch.logger import get_logger
from vouch.observability.audit import AuditEvent, auditor
from vouch.observability.context import bind_correlation, current_correlation
from vouch.observability.spans import (
    ATTR_ATTEMPT_NO,
    ATTR_TOOL_CALL_ID,
    ATTR_TOOL_NAME,
    ATTR_TOOL_VERSION,
    SPAN_TOOL_EXECUTE,
    span,
)
from vouch.tools import policy
from vouch.tools.budget import BudgetManager
from vouch.tools.exceptions import RetryableToolError
from vouch.tools.models import (
    DecisionEffect,
    ToolCallRequest,
    ToolCallResponse,
    ToolFailureReason,
    ToolSideEffects,
)
from vouch.tools.rate_limit import RateLimiter
from vouch.tools.registry import ToolRegistry

logger = get_logger(__name__)


class ToolAdmissionResponse(BaseModel):
    """Represent ToolAdmissionResponse."""

    is_permitted: bool
    result: Any | None = None
    failure_reason: ToolFailureReason | None = None
    attempts: int
    status: str


class ToolGateway:
    """Represent ToolGateway."""

    def __init__(
        self,
        registry: ToolRegistry,
        budget_manager: BudgetManager,
        rate_limiter: RateLimiter,
        session_factory: async_sessionmaker[AsyncSession],
        max_output_chars: int = 10000,
        redis: Redis | None = None,
    ) -> None:
        """Initialize the   init   instance."""
        self.max_output_chars = max_output_chars
        self.registry = registry
        self.rate_limiter = rate_limiter
        self.session_factory = session_factory
        self.budget_manager = budget_manager
        self.redis = redis

        self._halted: dict[str, Any] = {}

    async def is_exhausted(
        self, investigation_id: str, tool_limits: dict[str, int] | None = None
    ) -> bool:
        """Check if the budget for an investigation is exhausted."""
        if self._halted.get(investigation_id, False):
            return True

        try:
            async with self.session_factory() as session, session.begin():
                # Check investigation tool limit
                investigation = await session.get(Investigations, investigation_id)
                if investigation is None:
                    return True

                if investigation.tool_calls_used >= investigation.tool_call_limit:
                    return True

                if tool_limits is None:
                    return False

                for tool_name, limit in tool_limits.items():
                    budget = await session.scalar(
                        select(InvestigationToolBudgets).where(
                            InvestigationToolBudgets.investigation_id == investigation_id,
                            InvestigationToolBudgets.tool_name == tool_name,
                        )
                    )
                    if budget is not None and budget.tool_calls_used >= limit:
                        return True

        except Exception:  # noqa: BLE001
            # Log the exception if needed
            return False

        return False

    async def _get_or_update_tool_call(
        self,
        investigation_id: str,
        tool_call_id: str,
        tool_name: str,
        tool_version: str,
        agent_role: str,
        task_id: str,
        arguments: dict,  # ty: ignore[missing-type-argument]
    ) -> ToolAdmissionResponse | None:
        investigation_uuid = UUID(str(investigation_id))
        tool_call_uuid = UUID(str(tool_call_id))
        task_uuid = UUID(str(task_id)) if task_id else None
        async with self.session_factory() as session, session.begin():
            try:
                result = await session.execute(
                    insert(ToolCalls)
                    .values(
                        investigation_id=investigation_uuid,
                        tool_call_id=tool_call_uuid,
                        tool_name=tool_name,
                        tool_version=tool_version,
                        agent_role=agent_role,
                        task_id=task_uuid,
                        arguments=arguments,
                        status="running",
                        attempts=1,
                        is_error=True,
                        result=None,
                        duration_ms=0,
                    )
                    .on_conflict_do_update(
                        index_elements=[
                            "investigation_id",
                            "tool_call_id",
                        ],
                        set_={
                            "attempts": ToolCalls.attempts + 1,
                            "status": "running",
                            "arguments": arguments,
                            "is_error": True,
                            "failure_reason": None,
                            "result": None,
                            "duration_ms": 0,
                            "updated_at": func.now(),
                        },
                        where=(ToolCalls.status == "retryable_failed"),
                    )
                    .returning(ToolCalls.tool_call_id, ToolCalls.attempts, ToolCalls.status)
                )

                row = result.mappings().one_or_none()
                if row is not None:
                    return ToolAdmissionResponse(
                        is_permitted=True, attempts=row["attempts"], status=row["status"]
                    )

                # Conflict existed, not eligible for another attempt
                existing = await session.scalar(
                    select(ToolCalls).where(
                        ToolCalls.investigation_id == investigation_uuid,
                        ToolCalls.tool_call_id == tool_call_uuid,
                    )
                )

                if existing is None:
                    raise RuntimeError("ToolCall record unexpectedly missing")

                if existing.status == "completed":
                    return ToolAdmissionResponse(
                        is_permitted=False,
                        attempts=existing.attempts,
                        status=existing.status,
                        result=existing.result,
                    )

                if existing.status == "failed":
                    return ToolAdmissionResponse(
                        is_permitted=False,
                        attempts=existing.attempts,
                        status=existing.status,
                        failure_reason=ToolFailureReason(existing.failure_reason),
                    )

                if existing.status == "running":
                    return ToolAdmissionResponse(
                        is_permitted=False, attempts=existing.attempts, status=existing.status
                    )

            except Exception as e:
                logger.error(
                    "Failed to register tool call",
                    extra={
                        "event": "tool_call.register_failed",
                        "tool_call_id": tool_call_id,
                        "tool_name": tool_name,
                        "tool_version": tool_version,
                        "agent_role": agent_role,
                        "task_id": task_id,
                    },
                    exc_info=True,
                )
                raise e

    async def _update_tool_call_result(
        self,
        tool_call_id: str,
        elapsed_ms: float,
        result: Any = None,  # noqa: ANN401
        is_retryable: bool = False,
        failure_reason: ToolFailureReason | None = None,
    ) -> None:
        tool_call_uuid = UUID(str(tool_call_id))
        status = (
            "completed"
            if failure_reason is None
            else ("retryable_failed" if is_retryable else "failed")
        )

        async with self.session_factory() as session, session.begin():
            try:
                tool_call = (
                    await session.execute(
                        update(ToolCalls)
                        .where(ToolCalls.tool_call_id == tool_call_uuid)
                        .values(
                            result=result.model_dump(mode="json")
                            if isinstance(result, BaseModel)
                            else result,
                            is_error=failure_reason is not None,
                            failure_reason=failure_reason.value if failure_reason else None,
                            status=status,
                            duration_ms=round(elapsed_ms),
                            completed_at=func.now(),
                            updated_at=func.now(),
                        )
                        .returning(ToolCalls.tool_call_id, ToolCalls.status)
                    )
                ).scalar_one_or_none()

                if tool_call is None:
                    raise RuntimeError("ToolCall record not found for update")

            except Exception as e:
                logger.error(
                    "Failed to update tool call result",
                    extra={
                        "event": "tool_call.update_result_failed",
                        "tool_call_id": tool_call_id,
                        "failure_reason": failure_reason,
                        "elapsed_ms": elapsed_ms,
                    },
                    exc_info=True,
                )
                raise e

    async def invoke(  # noqa: C901,PLR0912,PLR0915
        self, investigation_id: str, tool_call_id: str, req: ToolCallRequest
    ) -> ToolCallResponse:
        """Implement the invoke operation."""

        def _failed_response(reason: ToolFailureReason, elapsed_ms: float = 0.0) -> Any:  # noqa: ANN401
            return ToolCallResponse(
                is_error=True,
                failure_reason=reason,
                tool_call_id=tool_call_id,
                elapsed_ms=elapsed_ms,
            )

        # Swallows everything: it runs inside the except-handlers below.
        attempt_no = 1

        def _emit(event: AuditEvent, **fields: Any) -> None:  # noqa: ANN401
            with (
                bind_correlation(
                    investigation_id=investigation_id,
                    task_id=req.task_id,
                    tool_call_id=tool_call_id,
                ),
                contextlib.suppress(Exception),
            ):
                auditor.emit(
                    event,
                    tool_call_id=tool_call_id,
                    tool_name=req.tool_name,
                    actor_type="AGENT",
                    actor_id=req.agent_role,
                    investigation_id=investigation_id,
                    attempt_no=fields.pop("attempt_no", attempt_no),
                    **fields,
                )

        _emit(AuditEvent.TOOL_CALL_REQUESTED, attempt_no=1)

        # Check Investigations if tool call was already made
        # If not, register tool call
        resp = await self._get_or_update_tool_call(
            investigation_id,
            tool_call_id,
            req.tool_name,
            "1.0",
            req.agent_role,
            req.task_id,
            arguments=req.arguments,
        )
        attempt_no = resp.attempts if resp is not None else 1
        if resp is not None and resp.is_permitted is False:  # noqa: SCT101
            if resp.status == "completed":
                return ToolCallResponse(
                    result=resp.result, tool_call_id=tool_call_id, elapsed_ms=0.0
                )

            if resp.status == "failed":
                if resp.failure_reason is not None:
                    return _failed_response(resp.failure_reason)  # ty: ignore[unsound-return]

            elif resp.status == "running":
                raise RetryableToolError("Tool call is already running")

        # Resolve tool from registry
        tool = self.registry.resolve(req.tool_name)
        if not tool:
            _emit(
                AuditEvent.TOOL_CALL_FAILED,
                dispatched=False,
                reason_code=ToolFailureReason.TOOL_NOT_FOUND,
                error_category="tool_not_found",
            )
            return _failed_response(ToolFailureReason.TOOL_NOT_FOUND)  # ty: ignore[unsound-return]

        try:
            # Validate tool arguments
            validated_args = tool.args_model.model_validate(req.arguments)
        except ValidationError as e:
            _emit(
                AuditEvent.TOOL_CALL_FAILED,
                dispatched=False,
                reason_code=ToolFailureReason.INVALID_ARGUMENTS,
                error_category=type(e).__name__,
            )
            return _failed_response(ToolFailureReason.INVALID_ARGUMENTS)  # ty: ignore[unsound-return]
        except Exception as e:
            _emit(
                AuditEvent.TOOL_CALL_FAILED,
                dispatched=False,
                reason_code=ToolFailureReason.TOOL_ERROR,
                error_category=type(e).__name__,
            )
            raise

        agent_profile: AgentProfile = PROFILES[AgentRole(req.agent_role)]

        # Check tool use permissions
        try:
            decision = policy.authorize(
                agent_profile.allowed_tools, agent_profile.network_policy, req.tool_name
            )
        except Exception as e:
            _emit(
                AuditEvent.TOOL_CALL_FAILED,
                dispatched=False,
                reason_code=ToolFailureReason.TOOL_ERROR,
                error_category=type(e).__name__,
            )
            raise

        _emit(
            AuditEvent.TOOL_CALL_AUTHORIZATION_DECIDED,
            tool_side_effects=tool.side_effects,
            tool_version=tool.version,
            authorization_decision=decision.effect,
            policy_id=policy.POLICY_ID,
            policy_version=policy.POLICY_VERSION,
        )

        if decision.effect == DecisionEffect.DENY:
            denied_reason = decision.reason or ToolFailureReason.UNAUTHORIZED_TOOL_ACCESS
            _emit(
                AuditEvent.TOOL_CALL_FAILED,
                dispatched=False,
                reason_code=denied_reason,
                error_category=decision.effect.value,
            )

            if decision.reason is not None:
                return _failed_response(decision.reason)  # ty: ignore[unsound-return]

            return _failed_response(ToolFailureReason.UNAUTHORIZED_TOOL_ACCESS)  # ty: ignore[unsound-return]

        # Check rate limits
        try:
            rate_allowed = self.rate_limiter.allow()
        except Exception as e:
            _emit(
                AuditEvent.TOOL_CALL_FAILED,
                dispatched=False,
                reason_code=ToolFailureReason.TOOL_ERROR,
                error_category=type(e).__name__,
            )
            raise

        if not rate_allowed:
            _emit(
                AuditEvent.TOOL_CALL_FAILED,
                dispatched=False,
                reason_code=ToolFailureReason.RATE_LIMIT_REACHED,
                error_category="rate_limiter",
            )
            await self._update_tool_call_result(
                tool_call_id,
                elapsed_ms=0.0,
                failure_reason=ToolFailureReason.RATE_LIMIT_REACHED,
                is_retryable=True,
            )
            raise RetryableToolError("Rate limit reached")

        # Check investigation budget
        if self._halted.get(investigation_id, False):
            budget_failure = ToolFailureReason.INVESTIGATION_BUDGET_EXCEEDED
        else:
            budget_failure = await self.budget_manager.try_consume(
                investigation_id,
                tool_name=req.tool_name,
                limit=tool.max_calls_per_investigation,
            )

        if budget_failure is not None:
            if budget_failure == ToolFailureReason.INVESTIGATION_BUDGET_EXCEEDED:
                self._halted[investigation_id] = True
                _emit(AuditEvent.INVESTIGATION_HALTED)
                return _failed_response(ToolFailureReason.INVESTIGATION_BUDGET_EXCEEDED)  # noqa: SCT103  # ty: ignore[unsound-return]

            _emit(
                AuditEvent.TOOL_CALL_FAILED,
                dispatched=False,
                reason_code=budget_failure,
                error_category="budget_exceeded",
            )
            return _failed_response(budget_failure)  # noqa: SCT103  # ty: ignore[unsound-return]

        # First point at which dispatched=True is truthful.
        _emit(
            AuditEvent.TOOL_CALL_EXECUTION_STARTED,
            tool_side_effects=tool.side_effects,
            tool_version=tool.version,
            dispatched=True,
        )

        logger.debug(
            "dispatching tool call",
            extra={
                "event": "tool_call.dispatch",
                "component": "tools.gateway",
                "tool_call_id": tool_call_id,
                "tool_name": req.tool_name,
            },
        )

        started = time.monotonic()
        sub_id = current_correlation().get("submission_id")
        if self.redis is not None and sub_id is not None:
            await publish_sse_event(
                self.redis,
                sub_id,
                Channel.WEB,
                SSEEventEnvelope(
                    submission_id=sub_id,
                    investigation_id=investigation_id,
                    task_id=req.task_id,
                    event_type=SSEEventType.PROCESSING,
                    message=None,
                    details={
                        "agent": req.agent_role,
                        "tool_name": req.tool_name,
                        "status": "started",
                    },
                ),
            )

        try:
            # Execute tool handler
            with (
                bind_correlation(
                    investigation_id=investigation_id,
                    task_id=req.task_id,
                    tool_call_id=tool_call_id,
                ),
                span(
                    SPAN_TOOL_EXECUTE,
                    {
                        ATTR_TOOL_NAME: req.tool_name,
                        ATTR_TOOL_VERSION: tool.version,
                        ATTR_TOOL_CALL_ID: tool_call_id,
                        ATTR_ATTEMPT_NO: attempt_no,
                    },
                ),
            ):
                # Re-baselined so elapsed_ms measures the tool, not the span.
                started = time.monotonic()

                response = await asyncio.wait_for(
                    self.registry.invoke(req.tool_name, validated_args), tool.timeout_sec
                )

        except asyncio.CancelledError:
            _emit(
                AuditEvent.TOOL_CALL_CANCELLED,
                dispatched=True,
                error_category="cancelled",
                duration_ms=(time.monotonic() - started) * 1000,
            )
            raise

        except TimeoutError as e:
            elapsed = (time.monotonic() - started) * 1000

            _emit(
                AuditEvent.TOOL_CALL_TIMED_OUT,
                dispatched=True,
                reason_code=ToolFailureReason.TOOL_TIMEOUT,
                error_category=type(e).__name__,
                duration_ms=elapsed,
            )
            if tool.side_effects in (ToolSideEffects.WRITE, ToolSideEffects.DESTRUCTIVE):  # noqa: SCT101
                await self._update_tool_call_result(
                    tool_call_id, elapsed_ms=elapsed, failure_reason=ToolFailureReason.TOOL_TIMEOUT
                )
                return _failed_response(ToolFailureReason.TOOL_TIMEOUT, elapsed_ms=elapsed)  # ty: ignore[unsound-return]

            await self._update_tool_call_result(
                tool_call_id,
                elapsed_ms=elapsed,
                failure_reason=ToolFailureReason.TOOL_TIMEOUT,
                is_retryable=True,
            )
            raise RetryableToolError("Tool call timed out") from e

        except RetryableToolError as e:
            elapsed = (time.monotonic() - started) * 1000

            _emit(
                AuditEvent.TOOL_CALL_FAILED,
                dispatched=True,
                reason_code=ToolFailureReason.TOOL_ERROR,
                error_category=type(e).__name__,
                duration_ms=elapsed,
            )
            await self._update_tool_call_result(
                tool_call_id,
                elapsed_ms=elapsed,
                failure_reason=ToolFailureReason.TOOL_ERROR,
                is_retryable=True,
            )
            raise

        except Exception as e:  # noqa: BLE001
            elapsed = (time.monotonic() - started) * 1000

            _emit(
                AuditEvent.TOOL_CALL_FAILED,
                dispatched=True,
                reason_code=ToolFailureReason.TOOL_ERROR,
                error_category=type(e).__name__,
                duration_ms=elapsed,
            )
            await self._update_tool_call_result(
                tool_call_id,
                elapsed_ms=elapsed,
                failure_reason=ToolFailureReason.TOOL_ERROR,
                is_retryable=False,
            )
            return _failed_response(ToolFailureReason.TOOL_ERROR, elapsed_ms=elapsed)  # noqa: SCT103  # ty: ignore[unsound-return]

        finally:
            elapsed_ms = (time.monotonic() - started) * 1000

        try:
            # Valid response
            validated = tool.output_model.model_validate(response)

        except ValidationError as e:
            _emit(
                AuditEvent.TOOL_CALL_FAILED,
                dispatched=True,
                reason_code=ToolFailureReason.OUTPUT_VALIDATION_FAILED,
                error_category=type(e).__name__,
                duration_ms=elapsed_ms,
            )

            await self._update_tool_call_result(
                tool_call_id,
                failure_reason=ToolFailureReason.OUTPUT_VALIDATION_FAILED,
                elapsed_ms=elapsed_ms,
            )
            return _failed_response(ToolFailureReason.OUTPUT_VALIDATION_FAILED)  # noqa: SCT103  # ty: ignore[unsound-return]

        # Record output and settle budget

        _emit(
            AuditEvent.TOOL_CALL_COMPLETED,
            dispatched=True,
            tool_side_effects=tool.side_effects,
            tool_version=tool.version,
            duration_ms=elapsed_ms,
        )
        await self._update_tool_call_result(tool_call_id, result=validated, elapsed_ms=elapsed_ms)
        if self.redis is not None and sub_id is not None:  # noqa: SCT101
            await publish_sse_event(
                self.redis,
                sub_id,
                Channel.WEB,
                SSEEventEnvelope(
                    submission_id=sub_id,
                    investigation_id=investigation_id,
                    task_id=req.task_id,
                    event_type=SSEEventType.PROCESSING,
                    message=None,
                    details={
                        "agent": req.agent_role,
                        "tool_name": req.tool_name,
                        "status": "completed",
                        "duration_ms": round(elapsed_ms, 1),
                    },
                ),
            )

        # Return ToolCallResponse
        return ToolCallResponse(result=validated, tool_call_id=tool_call_id, elapsed_ms=elapsed_ms)
