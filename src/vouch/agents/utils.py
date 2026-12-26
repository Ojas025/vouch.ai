"""Provide the utils module."""

import datetime
import time
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

import frontmatter
from langchain_core.prompts import ChatPromptTemplate
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert

from vouch.db.models import NodeExecutions
from vouch.logger import get_logger
from vouch.metrics import record_counter, record_duration
from vouch.observability.context import bind_correlation
from vouch.observability.spans import (
    ATTR_INVESTIGATION_ID,
    ATTR_NODE_EXECUTION_ID,
    ATTR_TASK_ID,
    SPAN_NODE_EXECUTE,
    SPAN_TASK_EXECUTE,
    span,
)

if TYPE_CHECKING:
    from vouch.context import WorkerContext

logger = get_logger(__name__)


def load_prompt(path: Path, **kwargs: Any) -> Any:  # noqa: ANN401
    """Run load prompt."""
    try:
        document = frontmatter.load(path)

        # Role prompts carry per-run placeholders ({investigation_id}, {task}, ...)
        # that are injected via messages at invoke time; only format when the
        # caller actually supplies values.
        if not kwargs:
            return document.content

        prompt = ChatPromptTemplate.from_messages([("system", document.content)])

        return prompt.format(**kwargs)
    except Exception as e:
        logger.exception(
            "Prompt loading failed",
            extra={
                "event": "prompt.load_failed",
                "component": "agents",
                "path": str(path),
                "error_category": type(e).__name__,
                "outcome": "failure",
            },
        )
        raise


def agent_node(
    ctx: "WorkerContext",
    node_name: str | Callable[[Any], str],
    *,
    task_id: Callable[[Any], UUID] | None = None,
) -> Any:  # noqa: ANN401
    """Bracket a graph node with its NodeExecutions row, span and metrics.

    node_name and task_id may be callables when they only resolve from state
    at execution time. The body reads the generated node_execution_id from
    the correlation context instead of receiving it as an argument.
    """

    def decorator(func: Any) -> Any:  # noqa: ANN401
        @wraps(func)
        async def wrapper(state: Any) -> Any:  # noqa: ANN401
            name = node_name(state) if callable(node_name) else node_name
            resolved_task_id = task_id(state) if task_id else None
            investigation_id = state["investigation_id"]

            started_at = datetime.datetime.now(datetime.UTC)
            async with ctx.session_factory() as session, session.begin():
                node_execution_id = (
                    await session.execute(
                        insert(NodeExecutions)
                        .values(
                            investigation_id=investigation_id,
                            node_name=name,
                            task_id=resolved_task_id,
                            status="running",
                            started_at=started_at,
                        )
                        .returning(NodeExecutions.node_execution_id)
                    )
                ).scalar_one()

            started = time.perf_counter()
            try:
                with bind_correlation(
                    investigation_id=str(investigation_id),
                    task_id=str(resolved_task_id) if resolved_task_id else None,
                    node_execution_id=str(node_execution_id),
                    entry_point="graph",
                ):
                    with span(
                        SPAN_TASK_EXECUTE if resolved_task_id else SPAN_NODE_EXECUTE,
                        {
                            ATTR_INVESTIGATION_ID: str(investigation_id),
                            ATTR_NODE_EXECUTION_ID: str(node_execution_id),
                            **({ATTR_TASK_ID: str(resolved_task_id)} if resolved_task_id else {}),
                        },
                    ):
                        result = await func(state)
                    status = "completed"  # noqa: SCT102
                    record_counter(
                        "vouch.node.executions",
                        "Graph node executions",
                        attributes={"node": name, "outcome": "completed"},
                    )
                    return result  # noqa: SCT103
            except BaseException:
                status = "failed"
                record_counter(
                    "vouch.node.executions",
                    "Graph node executions",
                    attributes={"node": name, "outcome": "failed"},
                )
                raise
            finally:
                record_duration(
                    "vouch.node.duration",
                    "Graph node execution duration",
                    (time.perf_counter() - started) * 1000,
                    attributes={"node": name},
                )
                async with ctx.session_factory() as session, session.begin():  # noqa: SCT101
                    await session.execute(
                        update(NodeExecutions)
                        .where(NodeExecutions.node_execution_id == node_execution_id)
                        .values(
                            status=status,
                            finished_at=datetime.datetime.now(datetime.UTC),
                        )
                    )

        return wrapper

    return decorator
