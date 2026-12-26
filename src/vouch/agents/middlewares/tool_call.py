"""Provide the tool call module."""

import json
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from vouch.logger import get_logger
from vouch.observability.context import task_id
from vouch.tools.gateway import ToolGateway
from vouch.tools.models import (
    ToolCallRequest as GatewayRequest,
)

logger = get_logger(__name__)


class ToolCallMiddleware(AgentMiddleware[Any, Any]):
    """Represent ToolCallMiddleware."""

    def __init__(self, gateway: ToolGateway) -> None:
        """Initialize the   init   instance."""
        self.gateway = gateway

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        # Translate langchain request into GatewayRequest
        """Implement the awrap tool call operation."""
        context = request.runtime.context

        if (
            context is None
            or not context.agent_role.value
            or task_id.get() is None
            or not context.investigation_id
        ):
            logger.warning("Missing context information for tool call")
            raise ValueError("Missing context information for tool call")

        gateway_request = GatewayRequest(
            tool_name=request.tool_call["name"],
            arguments=request.tool_call["args"],
            agent_role=context.agent_role.value,
            task_id=str(context.task_id),
        )

        if request.tool_call["id"] is None:
            raise ValueError("Tool call ID is missing")

        # Invoke the tool via the gateway
        response = await self.gateway.invoke(
            str(context.investigation_id), request.tool_call["id"], gateway_request
        )

        if response.is_error:
            error = (
                response.failure_reason.value
                if response.failure_reason is not None
                else "UNKNOWN_ERROR"
            )

            payload: dict[str, Any] = {
                "ok": False,
                "error": error,
            }

        else:
            payload = {
                "ok": True,
                "result": response.result.model_dump(mode="json"),
            }

        return ToolMessage(
            content=json.dumps(payload),
            name=request.tool_call["name"],
            tool_call_id=request.tool_call["id"],
            status="error" if response.is_error else "success",
        )
