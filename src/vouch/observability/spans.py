"""Span names and attributes for this service, and a helper that starts one.

A ``vouch.`` prefix: no convention covers an investigation engine. HTTP, DB and
Redis spans are absent because ``opentelemetry-instrument`` emits those.
"""

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode

from vouch.observability.context import current_correlation

INSTRUMENTATION_NAME = "vouch"

# Span names are stable: dashboards, alerts and trace queries key on these.
SPAN_INVESTIGATION_FANOUT = "vouch.investigation.fanout"
SPAN_TOOL_EXECUTE = "vouch.tool.execute"
SPAN_LLM_GENERATE = "vouch.llm.generate"
SPAN_FACT_LOOKUP = "vouch.fact.lookup"
SPAN_JOB_PROCESS = "vouch.job.process"
SPAN_HTTP_REQUEST = "vouch.http.request"
SPAN_OUTBOX_PUBLISH = "vouch.outbox.publish"
SPAN_TASK_EXECUTE = "vouch.task.execute"
SPAN_NODE_EXECUTE = "vouch.node.execute"
SPAN_TOOL_AUTHORIZE = "vouch.tool.authorize"

# Attribute keys. Identifiers and enums only, never payloads.
ATTR_TOOL_NAME = "vouch.tool.name"
ATTR_TOOL_VERSION = "vouch.tool.version"
ATTR_TOOL_CALL_ID = "vouch.tool.call_id"
ATTR_ATTEMPT_NO = "vouch.tool.attempt"
ATTR_DURATION_MS = "vouch.tool.duration_ms"
ATTR_MODALITY = "vouch.modality"
ATTR_ATTEMPT_SOURCE = "vouch.fact.source"
ATTR_FACT_SOURCE_COUNT = "vouch.fact.source_count"
ATTR_FACT_ERROR_COUNT = "vouch.fact.error_count"
ATTR_INVESTIGATION_ID = "vouch.investigation.id"
ATTR_JOB_ID = "vouch.job.id"
ATTR_JOB_IDEMPOTENCY_KEY = "vouch.job.idempotency_key"
ATTR_LLM_MODEL = "vouch.llm.model"
ATTR_REQUEST_ID = "vouch.request.id"
ATTR_SUBMISSION_ID = "vouch.submission.id"
ATTR_TASK_ID = "vouch.task.id"
ATTR_NODE_EXECUTION_ID = "vouch.node_execution.id"
ATTR_ENTRY_POINT = "vouch.entry_point"


@contextmanager
def span(
    name: str,
    attributes: dict[str, Any] | None = None,
    context: Any = None,  # noqa: ANN401
) -> Generator[trace.Span]:
    """Start a span as the current one; ``context`` adopts a remote parent.

    Record exceptions and mark the span failed so manual spans behave like
    instrumented library spans.
    """
    tracer = trace.get_tracer(INSTRUMENTATION_NAME)
    span_attributes = {f"vouch.{key}": value for key, value in current_correlation().items()}
    span_attributes.update(attributes or {})
    with tracer.start_as_current_span(name, attributes=span_attributes, context=context) as active:  # noqa: SCT101
        try:
            yield active
        except Exception as exc:
            active.record_exception(exc)
            active.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise
