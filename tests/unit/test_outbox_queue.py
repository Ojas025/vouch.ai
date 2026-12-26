"""Provide the test outbox queue module."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from redis import ResponseError

import vouch.queue.stream as stream_module
from vouch.api.models import SSEEventType
from vouch.api.outbox import publish_outbox
from vouch.queue.stream import EventStream
from vouch.utils import uuid7


@dataclass
class SampleEvent:
    """Represent SampleEvent."""

    submission_id: str
    channel: str
    recipient_id: str


class _FakePipeline:
    def __init__(self, redis: "FakeRedis") -> None:
        self._redis = redis
        self._commands: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    async def __aenter__(self) -> "_FakePipeline":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:  # noqa: ANN401
        return False

    def xadd(self, name: str, fields: dict[str, Any], **kwargs: Any) -> None:  # noqa: ANN401
        self._commands.append(("xadd", (name, fields), kwargs))

    def expire(self, name: str, seconds: int) -> None:
        self._commands.append(("expire", (name, seconds), {}))

    async def execute(self) -> list[Any]:
        results = []
        for cmd, args, kwargs in self._commands:
            if cmd == "xadd":
                results.append(await self._redis.xadd(*args, **kwargs))
            elif cmd == "expire":
                self._redis.expirations[args[0]] = args[1]
                results.append(True)
        return results  # noqa: SCT102


class FakeRedis:
    """Represent FakeRedis."""

    def __init__(self) -> None:
        """Initialize the   init   instance."""
        self.streams: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        self.groups: dict[str, set[str]] = {}
        self.acked: list[tuple[str, str, str]] = []
        self.nacked: list[tuple[str, str, str, str]] = []
        self.expirations: dict[str, int] = {}
        self.group_error: Exception | None = None
        self.xadd_error: Exception | None = None
        self.xadd_fail_on_call: int | None = None
        self._xadd_calls = 0
        self.read_response: list[Any] = []
        self.autoclaim_pages: list[tuple[str, list[Any], list[str]]] = []

    async def xadd(self, name: str, fields: dict[str, Any], **kwargs: Any) -> str:  # noqa: ANN401
        """Implement the xadd operation."""
        self._xadd_calls += 1
        if self.xadd_error is not None and (  # noqa: SCT101
            self.xadd_fail_on_call is None or self._xadd_calls == self.xadd_fail_on_call
        ):
            raise self.xadd_error
        entries = self.streams.setdefault(name, [])  # noqa: SCT102
        msg_id = f"{len(entries) + 1}-0"
        entries.append((msg_id, fields))
        return msg_id  # noqa: SCT103

    async def xgroup_create(
        self, name: str, groupname: str, id: str = "0", mkstream: bool = False
    ) -> bool:
        """Implement the xgroup create operation."""
        if self.group_error is not None:
            raise self.group_error
        groups = self.groups.setdefault(name, set())  # noqa: SCT102
        if groupname in groups:
            raise ResponseError("BUSYGROUP Consumer Group name already exists")
        groups.add(groupname)  # noqa: SCT102
        return True  # noqa: SCT103

    async def xreadgroup(
        self,
        groupname: str,
        consumername: str,
        streams: dict[str, str],
        count: int,
        block: int = 500,
    ) -> list[Any]:
        """Implement the xreadgroup operation."""
        return self.read_response

    async def xack(self, name: str, groupname: str, message_id: str) -> int:
        """Implement the xack operation."""
        self.acked.append((name, groupname, message_id))
        return 1

    async def xnack(self, name: str, groupname: str, state: str, message_id: str) -> int:
        """Implement the xnack operation."""
        self.nacked.append((name, groupname, state, message_id))
        return 1

    async def xautoclaim(
        self,
        name: str,
        groupname: str,
        consumername: str,
        min_idle_time: int,
        start_id: str,
        count: int = 10,
    ) -> tuple[str, list[Any], list[str]]:
        """Implement the xautoclaim operation."""
        if self.autoclaim_pages:
            return self.autoclaim_pages.pop(0)
        return ("0-0", [], [])  # noqa: SCT102

    def pipeline(self) -> _FakePipeline:
        """Implement the pipeline operation."""
        return _FakePipeline(self)


def _make_stream(fake_redis: FakeRedis, name: str = "vouch:jobs") -> EventStream:
    stream = EventStream.__new__(EventStream)
    stream.stream_name = name
    stream.pool = None  # ty: ignore[invalid-assignment]
    stream.client = fake_redis  # ty: ignore[invalid-assignment]
    return stream  # noqa: SCT103


@dataclass
class FakeOutboxRow:
    """Represent FakeOutboxRow."""

    id: UUID
    submission_id: UUID
    channel: str
    status: str
    created_at: datetime
    published_at: datetime | None = None
    trace_context: dict[str, str] | None = None


class _FakeOutboxResult:
    def __init__(self, rows: list[tuple[FakeOutboxRow, str]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[FakeOutboxRow, str]]:
        return self._rows


class FakeOutboxSession:
    """Represent FakeOutboxSession."""

    def __init__(self, rows: list[tuple[FakeOutboxRow, str]]) -> None:
        """Initialize the   init   instance."""
        self._rows = rows
        self.committed = False

    async def execute(self, stmt: Any) -> _FakeOutboxResult:  # noqa: ANN401
        """Implement the execute operation."""
        pending = [item for item in self._rows if item[0].status == "pending"]
        pending.sort(key=lambda item: item[0].created_at)
        return _FakeOutboxResult(pending[:10])  # noqa: SCT103

    async def commit(self) -> None:
        """Implement the commit operation."""
        self.committed = True


@pytest.mark.asyncio
async def test_produce_serializes_mapping_payload_as_json() -> None:
    """Run test produce serializes mapping payload as json."""
    redis = FakeRedis()
    stream = _make_stream(redis)

    msg_id = await stream.produce({"submission_id": "sub-1", "channel": "whatsapp"})

    assert msg_id == "1-0"
    stored_id, fields = redis.streams["vouch:jobs"][0]
    assert stored_id == "1-0"
    assert json.loads(fields["data"]) == {"submission_id": "sub-1", "channel": "whatsapp"}


@pytest.mark.asyncio
async def test_produce_serializes_dataclass_payload_as_json() -> None:
    """Run test produce serializes dataclass payload as json."""
    redis = FakeRedis()
    stream = _make_stream(redis)

    await stream.produce(SampleEvent(submission_id="sub-2", channel="telegram", recipient_id="99"))

    _, fields = redis.streams["vouch:jobs"][0]
    assert json.loads(fields["data"]) == {
        "submission_id": "sub-2",
        "channel": "telegram",
        "recipient_id": "99",
    }


@pytest.mark.asyncio
async def test_produce_adds_trace_context_without_losing_original_fields() -> None:
    """Run test produce adds trace context without losing original fields."""
    redis = FakeRedis()
    stream = _make_stream(redis)
    carrier = {"traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"}

    await stream.produce({"submission_id": "sub-3", "channel": "web"}, trace_context=carrier)

    _, fields = redis.streams["vouch:jobs"][0]
    body = json.loads(fields["data"])
    assert body["submission_id"] == "sub-3"
    assert body["channel"] == "web"
    assert body["traceparent"] == carrier["traceparent"]


@pytest.mark.asyncio
async def test_ensure_group_creates_missing_group_and_ignores_busygroup() -> None:
    """Run test ensure group creates missing group and ignores busygroup."""
    redis = FakeRedis()
    stream = _make_stream(redis)

    await stream.ensure_group("workers")
    await stream.ensure_group("workers")

    assert redis.groups["vouch:jobs"] == {"workers"}


@pytest.mark.asyncio
async def test_ensure_group_propagates_non_busygroup_response_error() -> None:
    """Run test ensure group propagates non busygroup response error."""
    redis = FakeRedis()
    redis.group_error = ResponseError("ERR syntax error")
    stream = _make_stream(redis)

    with pytest.raises(ResponseError, match="syntax error"):
        await stream.ensure_group("workers")


@pytest.mark.asyncio
async def test_consume_returns_stream_messages() -> None:
    """Run test consume returns stream messages."""
    redis = FakeRedis()
    expected = [("vouch:jobs", [("1-0", {"data": '{"submission_id":"sub-1"}'})])]
    redis.read_response = expected
    stream = _make_stream(redis)

    messages = await stream.consume("workers", "worker-1", count=5, block_ms=10)

    assert messages == expected


@pytest.mark.asyncio
async def test_ack_and_nack_record_expected_message_state() -> None:
    """Run test ack and nack record expected message state."""
    redis = FakeRedis()
    stream = _make_stream(redis)

    await stream.ack("workers", "1-0")
    await stream.nack("workers", "2-0")

    assert redis.acked == [("vouch:jobs", "workers", "1-0")]
    assert redis.nacked == [("vouch:jobs", "workers", "FAIL", "2-0")]


@pytest.mark.asyncio
async def test_recover_yields_eligible_messages_and_records_deleted_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run test recover yields eligible messages and records deleted ids."""
    redis = FakeRedis()
    redis.autoclaim_pages = [
        ("1-0", [("1-0", {"data": "{}"})], ["0-5"]),
        ("0-0", [("2-0", {"data": "{}"})], []),
    ]
    stream = _make_stream(redis)
    counters: list[tuple[str, dict[str, Any]]] = []

    def fake_record_counter(name: str, description: str, attributes: dict[str, Any]) -> None:
        counters.append((name, attributes))

    monkeypatch.setattr(stream_module, "record_counter", fake_record_counter)

    batches = [batch async for batch in stream.recover("workers", "worker-1", min_idle_ms=1000)]

    assert batches == [
        ([("1-0", {"data": "{}"})], ["0-5"]),
        ([("2-0", {"data": "{}"})], []),
    ]
    assert counters == [("vouch.queue.pending_deleted", {"queue": "vouch:jobs"})]


@pytest.mark.asyncio
async def test_publish_outbox_publishes_only_pending_rows_in_order_with_sse_and_commit() -> None:
    """Run test publish outbox publishes only pending rows in order with sse and commit."""
    redis = FakeRedis()
    stream = _make_stream(redis)
    sub_1, sub_2, sub_3 = uuid7(), uuid7(), uuid7()
    rows = [
        (
            FakeOutboxRow(
                id=uuid7(),
                submission_id=sub_2,
                channel="whatsapp",
                status="pending",
                created_at=datetime(2026, 1, 1, 12, 2, tzinfo=UTC),
            ),
            "919999999999",
        ),
        (
            FakeOutboxRow(
                id=uuid7(),
                submission_id=sub_1,
                channel="web",
                status="pending",
                created_at=datetime(2026, 1, 1, 12, 1, tzinfo=UTC),
            ),
            "web-user",
        ),
        (
            FakeOutboxRow(
                id=uuid7(),
                submission_id=sub_3,
                channel="telegram",
                status="published",
                created_at=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
                published_at=datetime(2026, 1, 1, 12, 0, 5, tzinfo=UTC),
            ),
            "tg-user",
        ),
    ]
    session = FakeOutboxSession(rows)

    await publish_outbox(session, stream)

    published_payloads = [json.loads(fields["data"]) for _, fields in redis.streams["vouch:jobs"]]
    assert published_payloads == [
        {"submission_id": str(sub_1), "channel": "web", "recipient_id": "web-user"},
        {"submission_id": str(sub_2), "channel": "whatsapp", "recipient_id": "919999999999"},
    ]
    assert rows[1][0].status == "published"
    assert rows[1][0].published_at is not None
    assert rows[0][0].status == "published"
    assert rows[0][0].published_at is not None
    assert session.committed is True

    _, sse_fields = redis.streams[f"vouch:events:{sub_2}"][0]
    assert sse_fields["submission_id"] == str(sub_2)
    assert sse_fields["channel"] == "whatsapp"
    assert sse_fields["type"] == SSEEventType.QUEUED.value
    assert sse_fields["recipient"] == "919999999999"


@pytest.mark.asyncio
async def test_publish_outbox_respects_batch_limit_of_ten() -> None:
    """Run test publish outbox respects batch limit of ten."""
    redis = FakeRedis()
    stream = _make_stream(redis)
    rows = [
        (
            FakeOutboxRow(
                id=uuid7(),
                submission_id=uuid7(),
                channel="web",
                status="pending",
                created_at=datetime(2026, 1, 1, 12, i, tzinfo=UTC),
            ),
            f"user-{i}",
        )
        for i in range(12)
    ]
    session = FakeOutboxSession(rows)

    await publish_outbox(session, stream)

    assert len(redis.streams["vouch:jobs"]) == 10
    assert sum(1 for row, _ in rows if row.status == "published") == 10
    assert sum(1 for row, _ in rows if row.status == "pending") == 2


@pytest.mark.asyncio
async def test_publish_outbox_leaves_row_pending_and_does_not_commit_on_failure() -> None:
    """Run test publish outbox leaves row pending and does not commit on failure."""
    redis = FakeRedis()
    redis.xadd_error = RuntimeError("redis down")
    stream = _make_stream(redis)
    row = FakeOutboxRow(
        id=uuid7(),
        submission_id=uuid7(),
        channel="whatsapp",
        status="pending",
        created_at=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
    )
    session = FakeOutboxSession([(row, "919999999999")])

    with pytest.raises(RuntimeError, match="redis down"):
        await publish_outbox(session, stream)

    assert row.status == "pending"
    assert row.published_at is None
    assert session.committed is False


@pytest.mark.asyncio
async def test_publish_outbox_commits_published_row_even_when_sse_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run test publish outbox commits published row even when sse fails."""
    import vouch.api.outbox as outbox_module

    redis = FakeRedis()
    stream = _make_stream(redis)
    sub_id = uuid7()
    row = FakeOutboxRow(
        id=uuid7(),
        submission_id=sub_id,
        channel="whatsapp",
        status="pending",
        created_at=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
    )
    session = FakeOutboxSession([(row, "919999999999")])

    async def failing_sse(*args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        raise RuntimeError("sse unavailable")

    monkeypatch.setattr(outbox_module, "publish_sse_event", failing_sse)

    await publish_outbox(session, stream)
    await publish_outbox(session, stream)

    assert row.status == "published"
    assert row.published_at is not None
    assert session.committed is True
    assert len(redis.streams["vouch:jobs"]) == 1
    assert json.loads(redis.streams["vouch:jobs"][0][1]["data"]) == {
        "submission_id": str(sub_id),
        "channel": "whatsapp",
        "recipient_id": "919999999999",
    }


@pytest.mark.asyncio
async def test_publish_outbox_does_not_reselect_already_published_row() -> None:
    """Run test publish outbox does not reselect already published row."""
    redis = FakeRedis()
    stream = _make_stream(redis)
    row = FakeOutboxRow(
        id=uuid7(),
        submission_id=uuid7(),
        channel="web",
        status="pending",
        created_at=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
    )
    session = FakeOutboxSession([(row, "web-user")])

    await publish_outbox(session, stream)
    await publish_outbox(session, stream)

    assert len(redis.streams["vouch:jobs"]) == 1


@pytest.mark.asyncio
async def test_publish_outbox_propagates_trace_context() -> None:
    """Run test publish outbox propagates trace context."""
    redis = FakeRedis()
    stream = _make_stream(redis)
    carrier = {"traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"}
    row = FakeOutboxRow(
        id=uuid7(),
        submission_id=uuid7(),
        channel="web",
        status="pending",
        created_at=datetime(2026, 1, 1, 12, 0, tzinfo=UTC),
        trace_context=carrier,
    )
    session = FakeOutboxSession([(row, "web-user")])

    await publish_outbox(session, stream)

    payload = json.loads(redis.streams["vouch:jobs"][0][1]["data"])
    assert payload["traceparent"] == carrier["traceparent"]
