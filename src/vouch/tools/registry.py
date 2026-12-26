"""Provide the registry module."""

from typing import Any

from pydantic import BaseModel

from vouch.tools.models import ToolDefinition


class ToolRegistry:
    """Represent ToolRegistry."""

    def __init__(self) -> None:
        """Initialize the   init   instance."""
        self._tools: dict[str, ToolDefinition] = {}

    def resolve(self, tool_name: str) -> ToolDefinition | None:
        """Implement the resolve operation."""
        return self._tools.get(tool_name, None)

    def schemas_from_prompt(self) -> list[dict]:  # ty: ignore[missing-type-argument]
        """Emit {name, description, tool_schema} for agent runtime injection."""
        return [
            {
                "name": tool.tool_name,
                "description": tool.description,
                "tool_schema": tool.args_model,
            }
            for tool in self._tools.values()
        ]

    def register(self, tools: list[ToolDefinition]) -> None:
        """Implement the register operation."""
        for tool in tools:
            if tool.tool_name in self._tools:
                raise ValueError(f"duplicate tool: {tool.tool_name}")

            self._tools[tool.tool_name] = tool

    async def invoke(self, tool_name: str, args: BaseModel) -> Any:  # noqa: ANN401
        """Implement the invoke operation."""
        return await self._tools[tool_name].handler(args)
