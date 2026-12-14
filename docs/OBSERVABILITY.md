# Observability

Operational logs, security audit events and OpenTelemetry traces for Vouch.

Everything here rides on the existing `vouch.logger` pipeline. There is no
second logging configuration and no second log pipeline.

## Log schema

`src/vouch/logger.py` emits one JSON object per line to `logs/vouch.log`.

| Field | Source | Notes |
|---|---|---|
| `schema_version` | constant | `2`. Bump on any shape change. |
| `timestamp` | record | UTC, ISO-8601, microseconds, `Z` suffix. |
| `level` | record | `DEBUG` / `INFO` / `WARNING` / `ERROR` / `CRITICAL`. |
| `logger` | record | Dotted module name. |
| `module`, `lineno` | record | Source location. |
| `message` | record | Control characters stripped, length bounded. |
| `exception` | record | Traceback, when `exc_info` is set. Separate from `message`. |
| `stack` | record | Only when `stack_info` is set. |
| `event` | call site via `extra` | Stable dotted event name. |
| `component` | call site via `extra` | Owning module. |
| `service`, `environment` | logger | Process identity and deployment environment. |
| `entry_point`, `request_id`, `submission_id`, `investigation_id`, `job_id`, `task_id`, `node_execution_id`, `tool_call_id` | record factory | Execution correlation from `ContextVar`s. See below. |
| `trace_id`, `span_id`, `trace_sampled` | record factory | Absent when no span is active — never `"0"`. |
| everything else | call site via `extra` | Sanitised, bounded, redacted by key. |

Call sites use stable dot-separated `event` names and structured `extra` fields.
The formatter supplies `event=log.record` and the logger name as a fallback when
a call site does not provide them. Extras are sanitised and bounded.

### Correlation

`vouch.observability.context.bind_correlation()` sets identifiers for a block.
Values are snapshotted onto the record by `vouch.observability.records` **at
record creation time**, on the emitting thread. The JSON formatter runs later on
the `QueueListener` thread, which has no access to the emitting task's context —
reading them there would silently yield `null`.

Correlation values are bound at HTTP, ingestion, outbox, worker, pipeline,
task, node, and tool boundaries. They are **reserved**: use `bind_correlation`
instead of passing them through `extra=`.

### Sanitisation and redaction

`vouch.observability.sanitize` bounds strings (512), collections (20) and
nesting depth (3), strips CR/LF and other control characters so a value cannot
forge a log line, and replaces values whose key matches a credential or raw
content fragment with `[REDACTED]`.

**This is a last line of defence, not the data-protection strategy.** Truncating
a secret does not make it safe to log. Never pass these in the first place:
API keys, tokens, cookies, auth headers, raw prompts, system instructions, model
completions, conversation history, uploaded artifacts, unrestricted tool
arguments or results, and threat-intelligence response bodies.

### Log levels

`VOUCH_LOG_LEVEL` (default `INFO`) sets the root level.

`vouch.audit` is pinned at `INFO` and the queue handler is set to `NOTSET`. These
are a **coupled pair**: a logger's effective level is checked before any handler
sees a record, so root at `WARNING` will not suppress `vouch.audit` — but the
handler's own level would. Removing either half makes audit records disappear
without an error.

## Audit events

Security-relevant, attributable actions travel on the `vouch.audit` logger —
same formatter, same file, same pipeline, separately routable.

| Event | Severity | `dispatched` |
|---|---|---|
| `tool_call.requested` | INFO | not applicable |
| `tool_call.authorization_decided` | INFO | not applicable |
| `tool_call.execution_started` | INFO | must be `true` |
| `tool_call.completed` | INFO | must be `true` |
| `tool_call.failed` | WARNING | required, `true` or `false` |
| `tool_call.timed_out` | WARNING | must be `true` |
| `tool_call.cancelled` | WARNING | must be `true` |

Severity, outcome and required fields come from `EVENT_POLICIES`. Callers cannot
restate them. `dispatched` reflects whether the tool handler was actually
invoked, which is why a denial produces `tool_call.failed` with
`dispatched=false` and no `tool_call.execution_started`.

Fields: `audit_event_id`, `occurred_at`, `tool_call_id`, `tool_name`,
`tool_side_effects`, `tool_version`, `actor_type`, `actor_id`,
`authorization_decision`, `policy_id`, `policy_version`, `reason_code`,
`error_category`, `dispatched`, `attempt_no`, `duration_ms`, `outcome`, plus any
correlation and trace fields the record factory attaches.

### API

```python
auditor.emit(
    AuditEvent.TOOL_CALL_COMPLETED,
    tool_call_id=call_id,
    tool_name="lookup_rdap",
    dispatched=True,
    duration_ms=elapsed_ms,
)
```

One entry point, typed keyword parameters, no `**kwargs`. `emit` never raises:
any failure returns `AuditEmitStatus.FAILED`. A tool call must not behave
differently because an audit write failed.

### Delivery guarantees

`AuditEmitStatus` is named for what actually happened:

| Status | Meaning |
|---|---|
| `ENQUEUED` | Accepted by the logging API and queued for the listener. |
| `EMBEDDED` | Delivered to whatever handlers exist, without the queue. |
| `SKIPPED` | Filtered by level before construction. |
| `FAILED` | Constructed and validated, but delivery raised. |

`ENQUEUED` is **not** a durability guarantee. A `QueueHandler` enqueue says
nothing about the record being written, transmitted or persisted; a process
crash loses whatever is still queued.

**The audit trail is not tamper-proof, append-only, or non-repudiable.** It is a
JSON line in a rotated file.

## Spans

`vouch.observability.spans.span()` starts a span as the current one, attaches
active execution identifiers, records exceptions, and marks failed spans with
`ERROR` status.

| Span | Where |
|---|---|
| `vouch.investigation.fanout` | `pipeline.run` |
| `vouch.tool.execute` | `tools.gateway` dispatch |
| `vouch.llm.generate` / `vouch.llm.attempt` | `agents.llm.LLMClient` |
| `vouch.fact.lookup` | `tools.facts.lookup` |
| `vouch.job.process` | `worker.Worker.process_job` |
| `vouch.task.execute` / `vouch.node.execute` | persisted graph execution |
| `vouch.outbox.publish` | outbox relay |

No HTTP, database or Redis spans are added by hand: `opentelemetry-instrument`
already emits those in the api container.

### Attributes

`vouch.`-prefixed because there is no semantic convention for an investigation
engine. Defined in `vouch.observability.spans` as constants. Only identifiers
and enums — never prompts, completions, arguments or results.

## Metrics

Application metrics use the existing OTLP collector and Prometheus pipeline.
Labels are bounded: component, operation, outcome, reason, tool, model,
channel, and queue names only. Request, investigation, job, task, node, entity,
and trace IDs are never metric labels.

Metric families cover HTTP requests, submissions, outbox events, jobs, queue
recovery, investigations, graph nodes, tool calls, LLM calls, external
dependencies, and processing durations.

## Trace propagation

The relay publishes in a different process from the webhook that created the
event, so the relay's own span must not be used.

1. `api/server.create_entry` captures the active span's W3C carrier into the new
   nullable `outbox_events.trace_context` column.
2. `api/outbox.publish_outbox` replays **that** carrier via
   `EventStream.produce(..., trace_context=...)`.
3. `queue/stream.produce` merges it inside the `data` JSON body — not as a
   second Redis field, so the broker contract is unchanged and
   `set(fields) == {"data"}` still holds. Rows with no carrier are published
   byte-identically to before.
4. `worker.Worker.process` extracts it and starts `vouch.job.process` as a child
   of the originating request.

Legacy events and events published without a trace start a fresh root span. No
baggage is carried: it is arbitrary application state and does not belong in a
broker message.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `VOUCH_LOG_LEVEL` | `INFO` | Root level. Does not affect `vouch.audit`. |
| `VOUCH_LOG_DIR` | `logs` | Log directory. |
| `OTEL_SERVICE_NAME` | `vouch.ai` | Resource service name, per process in compose. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | — | Collector endpoint. |
| `PYROSCOPE_SERVER_ADDRESS` | `http://localhost:4040` | Continuous profiling. |

## Verification limitations

1. Collector delivery to Tempo and Prometheus requires the Docker observability
   stack; local import checks do not prove backend delivery.
2. HTTP, database, and Redis spans depend on the
   `opentelemetry-instrument` process entrypoint in the container image.
3. MinIO spans can be added when the MinIO client boundary is introduced.
4. End-to-end verification requires API, relay, worker, PostgreSQL, Redis, and
   collector services to run together.
