"""Provide the models module."""

from collections.abc import Callable
from enum import StrEnum
from typing import Any

from pydantic import BaseModel


class ToolSideEffects(StrEnum):
    """Represent ToolSideEffects."""

    READ_ONLY = "read_only"
    NETWORK = "network"
    WRITE = "write"
    DESTRUCTIVE = "destructive"


class ToolDefinition(BaseModel):
    """Represent a callable tool and its input/output models."""

    tool_name: str
    description: str
    handler: Callable  # ty: ignore[missing-type-argument]
    args_model: type[BaseModel]
    output_model: type[BaseModel]
    version: str = "1.0"
    side_effects: ToolSideEffects = ToolSideEffects.READ_ONLY
    timeout_sec: float = 10.0
    max_calls_per_investigation: int = 10


class ToolCallRequest(BaseModel):
    """Represent a request emitted by an agent.

    - Agent emits ToolCallRequest
    - Request flow:
        Agent -> ToolCallRequest -> Proxy -> Tool layer.
    """

    tool_name: str
    arguments: dict  # ty: ignore[missing-type-argument]
    agent_role: str
    task_id: str


class ToolFailureReason(StrEnum):
    """Represent ToolFailureReason."""

    TOOL_NOT_FOUND = "tool_not_found"
    UNAUTHORIZED_TOOL_ACCESS = "unauthorized_tool_access"
    RATE_LIMIT_REACHED = "rate_limit_reached"
    INVALID_ARGUMENTS = "invalid_arguments"
    INVESTIGATION_BUDGET_EXCEEDED = "investigation_budget_exceeded"
    TOOL_BUDGET_EXCEEDED = "budget_exceeded"
    TOOL_TIMEOUT = "tool_timeout"
    TOOL_ERROR = "tool_error"
    OUTPUT_VALIDATION_FAILED = "output_validation_failed"
    APPROVAL_REJECTED = "approval_rejected"
    NETWORK_DISALLOWED = "network_disallowed"
    INVESTIGATION_HALTED = "investigation_halted"


class DecisionEffect(StrEnum):
    """Represent DecisionEffect."""

    PERMIT = "permit"
    DENY = "deny"
    APPROVAL_REQUIRED = "approval_required"


class AuthorizationDecision(BaseModel):
    """Represent AuthorizationDecision."""

    effect: DecisionEffect
    reason: ToolFailureReason | None = None
    requires_approval: bool = False


class ToolCallResponse(BaseModel):
    """Represent ToolCallResponse."""

    is_error: bool = False
    failure_reason: ToolFailureReason | None = None
    result: Any = None
    elapsed_ms: float = 0.0
    tool_call_id: str
