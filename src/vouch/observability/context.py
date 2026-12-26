"""Per-task correlation identifiers for logs, audit events and spans.

ContextVars rather than a thread-local because the boundaries are asynchronous.
Snapshot at record creation: the JSON formatter runs where the context is gone.
"""

from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

request_id: ContextVar[str | None] = ContextVar("vouch_request_id", default=None)
submission_id: ContextVar[str | None] = ContextVar("vouch_submission_id", default=None)
investigation_id: ContextVar[str | None] = ContextVar("vouch_investigation_id", default=None)
job_id: ContextVar[str | None] = ContextVar("vouch_job_id", default=None)
task_id: ContextVar[str | None] = ContextVar("vouch_task_id", default=None)
node_execution_id: ContextVar[str | None] = ContextVar("vouch_node_execution_id", default=None)
tool_call_id: ContextVar[str | None] = ContextVar("vouch_tool_call_id", default=None)
entry_point: ContextVar[str | None] = ContextVar("vouch_entry_point", default=None)

CONTEXT_VARS = {
    "request_id": request_id,
    "submission_id": submission_id,
    "investigation_id": investigation_id,
    "job_id": job_id,
    "task_id": task_id,
    "node_execution_id": node_execution_id,
    "tool_call_id": tool_call_id,
    "entry_point": entry_point,
}


def current_correlation() -> dict[str, str]:
    """Snapshot of the bound identifiers for the calling task."""
    return {name: value for name, var in CONTEXT_VARS.items() if (value := var.get()) is not None}


@contextmanager
def bind_correlation(**fields: str | None) -> Generator[None]:
    """Bind execution identifiers for the block; tokens always reset."""
    tokens = [
        (CONTEXT_VARS[n], CONTEXT_VARS[n].set(v)) for n, v in fields.items() if n in CONTEXT_VARS
    ]
    try:
        yield
    finally:
        for var, token in tokens:
            var.reset(token)
