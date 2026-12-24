import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

import vouch.lease as lease_module
import vouch.worker as worker_module
from vouch.agents.models import SynthesisOutput
from vouch.api.models import SSEEventType
from vouch.ingestion import Channel
from vouch.investigation import ExecutionOutcome, InvestigationOutput, InvalidLease
from vouch.lease import Lease
from vouch.utils import uuid7
from vouch.worker import LeaseAcquisitionFailed, Worker


class FakeStream:
    def __init__(self) -> None:
        self.acked: list[tuple[str, str]] = []
        self.nacked: list[tuple[str, str]] = []

    async def ack(self, group_name: str, message_id: str) -> None:
        self.acked.append((group_name, message_id))

    async def nack(self, group_name: str, message_id: str) -> None:
        self.nacked.append((group_name, message_id))


class FakeLeases:
    def __init__(self, lease: Lease | None) -> None:
        self._lease = lease

    async def acquire(self, investigation_id: UUID, owner_id: UUID) -> Lease | None:
        return self._lease

    async def renew(self, lease: Lease) -> Lease | None:
        return lease


@dataclass
class FakeInvestigationRecord:
    investigation_id: UUID
    submission_id: UUID
    payload: dict[str, Any]
    sha256_digest: str = "a" * 64
    status: str = "received"
    attempts: int = 0
    max_attempts: int = 3
    not_before: datetime | None = None
    lease_owner: UUID | None = None
    lease_expires_at: datetime | None = None
    lease_renewed_at: datetime | None = None
    fencing_token: int = 0
    result: dict[str, Any] | None = None
    last_error: str | None = None


def _make_worker(stream: FakeStream | None = None, leases: FakeLeases | None = None) -> Worker:
    ctx = SimpleNamespace(
        stream=stream or FakeStream(),
        leases=leases or FakeLeases(None),
        session_factory=object(),
        redis=object(),
        adapters={"whatsapp": object(), "telegram": object()},
    )
    return Worker(ctx=ctx, graph=SimpleNamespace(), worker_id=uuid7())


def _make_output(submission_id: UUID, investigation_id: UUID, channel: Channel) -> InvestigationOutput:
    return InvestigationOutput(
        synthesis=SynthesisOutput(response="Looks risky", decision="risky"),
        submission_id=submission_id,
        investigation_id=investigation_id,
        channel=channel,
        status=ExecutionOutcome.COMPLETED,
    )


def _message(msg_id: str, submission_id: UUID, channel: str, recipient_id: str = "919999999999") -> tuple[str, dict[str, str]]:
    payload = {
        "submission_id": str(submission_id),
        "channel": channel,
        "recipient_id": recipient_id,
    }
    return (msg_id, {"data": json.dumps(payload)})


@pytest.mark.asyncio
async def test_completed_non_web_job_sends_response_and_acks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = FakeStream()
    worker = _make_worker(stream=stream)
    sub_id, inv_id = uuid7(), uuid7()
    sent: list[tuple[UUID, str, Any]] = []

    async def fake_send(session_factory, submission_id, text, adapter) -> None:
        sent.append((submission_id, text, adapter))

    async def fake_process(message_id, event):
        return ExecutionOutcome.COMPLETED, _make_output(sub_id, inv_id, Channel.WHATSAPP)

    monkeypatch.setattr(worker_module, "send_response_message", fake_send)
    monkeypatch.setattr(worker, "process_job", fake_process)

    await worker.handle_messages([_message("1-0", sub_id, "whatsapp")])

    assert sent == [(sub_id, "Looks risky", worker.ctx.adapters["whatsapp"])]
    assert stream.acked == [(worker_module.settings.job_queue_group_name, "1-0")]
    assert stream.nacked == []


@pytest.mark.asyncio
async def test_completed_web_job_acks_without_sending_provider_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = FakeStream()
    worker = _make_worker(stream=stream)
    sub_id, inv_id = uuid7(), uuid7()
    sent: list[Any] = []

    async def fake_send(session_factory, submission_id, text, adapter) -> None:
        sent.append((submission_id, text, adapter))

    async def fake_process(message_id, event):
        return ExecutionOutcome.COMPLETED, _make_output(sub_id, inv_id, Channel.WEB)

    monkeypatch.setattr(worker_module, "send_response_message", fake_send)
    monkeypatch.setattr(worker, "process_job", fake_process)

    await worker.handle_messages([_message("2-0", sub_id, "web")])

    assert sent == []
    assert stream.acked == [(worker_module.settings.job_queue_group_name, "2-0")]
    assert stream.nacked == []


@pytest.mark.asyncio
async def test_retry_outcome_nacks_and_does_not_ack(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = FakeStream()
    worker = _make_worker(stream=stream)
    sub_id = uuid7()

    async def fake_process(message_id, event):
        return ExecutionOutcome.RETRY, None

    monkeypatch.setattr(worker, "process_job", fake_process)

    await worker.handle_messages([_message("3-0", sub_id, "whatsapp")])

    assert stream.nacked == [(worker_module.settings.job_queue_group_name, "3-0")]
    assert stream.acked == []


@pytest.mark.asyncio
async def test_dead_outcome_sends_failure_response_for_non_web_and_acks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = FakeStream()
    worker = _make_worker(stream=stream)
    sub_id = uuid7()
    sent: list[tuple[UUID, str]] = []

    async def fake_send(session_factory, submission_id, text, adapter) -> None:
        sent.append((submission_id, text))

    async def fake_process(message_id, event):
        return ExecutionOutcome.DEAD, None

    monkeypatch.setattr(worker_module, "send_response_message", fake_send)
    monkeypatch.setattr(worker, "process_job", fake_process)

    await worker.handle_messages([_message("4-0", sub_id, "telegram")])

    assert len(sent) == 1
    assert sent[0][0] == sub_id
    assert "error processing your submission" in sent[0][1].lower()
    assert stream.acked == [(worker_module.settings.job_queue_group_name, "4-0")]


@pytest.mark.asyncio
async def test_malformed_queue_payload_is_acked_without_entering_processing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = FakeStream()
    worker = _make_worker(stream=stream)
    entered = False

    async def fake_process(message_id, event):
        nonlocal entered
        entered = True
        return ExecutionOutcome.COMPLETED, None

    monkeypatch.setattr(worker, "process_job", fake_process)

    await worker.handle_messages([("5-0", {"data": "{invalid-json"})])

    assert entered is False
    assert stream.acked == [(worker_module.settings.job_queue_group_name, "5-0")]
    assert stream.nacked == []


@pytest.mark.asyncio
async def test_lease_loss_leaves_message_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = FakeStream()
    worker = _make_worker(stream=stream)

    async def fake_process(message_id, event):
        raise InvalidLease("lost")

    monkeypatch.setattr(worker, "process_job", fake_process)

    await worker.handle_messages([_message("6-0", uuid7(), "whatsapp")])

    assert stream.acked == []
    assert stream.nacked == []


@pytest.mark.asyncio
async def test_lease_acquisition_failure_leaves_message_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = FakeStream()
    worker = _make_worker(stream=stream)

    async def fake_process(message_id, event):
        raise LeaseAcquisitionFailed("busy")

    monkeypatch.setattr(worker, "process_job", fake_process)

    await worker.handle_messages([_message("7-0", uuid7(), "whatsapp")])

    assert stream.acked == []
    assert stream.nacked == []


@pytest.mark.asyncio
@pytest.mark.parametrize("expected_outcome", [ExecutionOutcome.RETRY, ExecutionOutcome.DEAD])
async def test_processing_exception_converts_to_retry_or_dead_outcome(
    monkeypatch: pytest.MonkeyPatch, expected_outcome: ExecutionOutcome
) -> None:
    sub_id, inv_id = uuid7(), uuid7()
    lease = Lease(inv_id, uuid7(), 1, datetime.now(timezone.utc) + timedelta(seconds=60))
    worker = _make_worker(leases=FakeLeases(lease))
    record = FakeInvestigationRecord(
        investigation_id=inv_id,
        submission_id=sub_id,
        payload={"event_id": 1, "message": "hello"},
    )
    failure_calls: list[str] = []

    async def fake_get_or_create(session_factory, submission_id):
        return record, False

    def fake_decode(payload):
        return payload

    async def fake_pipeline_run(**kwargs):
        raise RuntimeError("boom")

    async def fake_handle_failure(error, active_lease, retry_delay, session_factory):
        failure_calls.append(error)
        return expected_outcome

    async def fake_sse(*args, **kwargs):
        return None

    monkeypatch.setattr(worker_module, "get_or_create_investigation", fake_get_or_create)
    monkeypatch.setattr(worker_module, "decode_submission_payload", fake_decode)
    monkeypatch.setattr(worker_module.pipeline, "run", fake_pipeline_run)
    monkeypatch.setattr(worker_module, "handle_failure", fake_handle_failure)
    monkeypatch.setattr(worker_module, "publish_sse_event", fake_sse)

    event = {"submission_id": str(sub_id), "channel": "whatsapp", "recipient_id": "919999999999"}
    outcome, result = await worker.process_job("8-0", event)

    assert outcome is expected_outcome
    assert result is None
    assert failure_calls == ["boom"]


class _FakeCheckpointer(AsyncPostgresSaver):
    def __init__(self) -> None:
        self.deleted_threads: list[str] = []

    async def adelete_thread(self, thread_id: str) -> None:
        self.deleted_threads.append(thread_id)


@pytest.mark.asyncio
async def test_process_job_success_runs_full_orchestration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sub_id, inv_id = uuid7(), uuid7()
    lease = Lease(inv_id, uuid7(), 1, datetime.now(timezone.utc) + timedelta(seconds=60))
    checkpointer = _FakeCheckpointer()
    worker = _make_worker(leases=FakeLeases(lease))
    worker.graph = SimpleNamespace(checkpointer=checkpointer)
    record = FakeInvestigationRecord(
        investigation_id=inv_id,
        submission_id=sub_id,
        payload={"event_id": 1, "message": "check this"},
    )
    expected = _make_output(sub_id, inv_id, Channel.WHATSAPP)
    sse_events: list[SSEEventType] = []
    completed: list[InvestigationOutput] = []

    async def fake_get_or_create(session_factory, submission_id):
        return record, False

    async def fake_pipeline_run(**kwargs):
        return expected

    async def fake_complete(result, active_lease, session_factory):
        completed.append(result)
        return ExecutionOutcome.COMPLETED

    async def fake_sse(redis, submission_id, channel, envelope):
        sse_events.append(envelope.event_type)

    monkeypatch.setattr(worker_module, "get_or_create_investigation", fake_get_or_create)
    monkeypatch.setattr(worker_module, "decode_submission_payload", lambda p: p)
    monkeypatch.setattr(worker_module.pipeline, "run", fake_pipeline_run)
    monkeypatch.setattr(worker_module, "complete_investigation", fake_complete)
    monkeypatch.setattr(worker_module, "publish_sse_event", fake_sse)

    event = {"submission_id": str(sub_id), "channel": "whatsapp", "recipient_id": "919999999999"}
    outcome, result = await worker.process_job("10-0", event)

    assert outcome is ExecutionOutcome.COMPLETED
    assert result == expected
    assert completed == [expected]
    assert checkpointer.deleted_threads == [str(inv_id)]
    assert sse_events == [SSEEventType.PROCESSING, SSEEventType.COMPLETED]


@pytest.mark.asyncio
async def test_process_job_returns_stored_result_for_completed_investigation_without_pipeline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sub_id, inv_id = uuid7(), uuid7()
    stored = _make_output(sub_id, inv_id, Channel.WEB)
    worker = _make_worker()
    record = FakeInvestigationRecord(
        investigation_id=inv_id,
        submission_id=sub_id,
        payload={"event_id": 1, "message": "done"},
        status="completed",
        result=stored.model_dump(mode="json"),
    )
    pipeline_ran = False

    async def fake_get_or_create(session_factory, submission_id):
        return record, True

    async def fake_pipeline_run(**kwargs):
        nonlocal pipeline_ran
        pipeline_ran = True
        return stored

    monkeypatch.setattr(worker_module, "get_or_create_investigation", fake_get_or_create)
    monkeypatch.setattr(worker_module, "decode_submission_payload", lambda p: p)
    monkeypatch.setattr(worker_module.pipeline, "run", fake_pipeline_run)

    outcome, result = await worker.process_job(
        "11-0", {"submission_id": str(sub_id), "channel": "web"}
    )

    assert outcome is ExecutionOutcome.COMPLETED
    assert result == stored
    assert pipeline_ran is False


@pytest.mark.asyncio
async def test_process_job_returns_dead_without_running_pipeline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sub_id, inv_id = uuid7(), uuid7()
    worker = _make_worker()
    record = FakeInvestigationRecord(
        investigation_id=inv_id,
        submission_id=sub_id,
        payload={"event_id": 1, "message": "dead"},
        status="dead",
        attempts=3,
        max_attempts=3,
    )
    pipeline_ran = False

    async def fake_get_or_create(session_factory, submission_id):
        return record, True

    async def fake_pipeline_run(**kwargs):
        nonlocal pipeline_ran
        pipeline_ran = True

    monkeypatch.setattr(worker_module, "get_or_create_investigation", fake_get_or_create)
    monkeypatch.setattr(worker_module, "decode_submission_payload", lambda p: p)
    monkeypatch.setattr(worker_module.pipeline, "run", fake_pipeline_run)

    outcome, result = await worker.process_job(
        "12-0", {"submission_id": str(sub_id), "channel": "whatsapp"}
    )

    assert outcome is ExecutionOutcome.DEAD
    assert result is None
    assert pipeline_ran is False


@pytest.mark.asyncio
async def test_process_job_raises_when_lease_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sub_id, inv_id = uuid7(), uuid7()
    worker = _make_worker(leases=FakeLeases(None))
    record = FakeInvestigationRecord(
        investigation_id=inv_id,
        submission_id=sub_id,
        payload={"event_id": 1, "message": "busy"},
    )

    async def fake_get_or_create(session_factory, submission_id):
        return record, False

    monkeypatch.setattr(worker_module, "get_or_create_investigation", fake_get_or_create)
    monkeypatch.setattr(worker_module, "decode_submission_payload", lambda p: p)

    with pytest.raises(LeaseAcquisitionFailed):
        await worker.process_job(
            "13-0", {"submission_id": str(sub_id), "channel": "whatsapp"}
        )


@pytest.mark.asyncio
async def test_process_job_cancels_pipeline_and_leaves_message_pending_on_lease_loss(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lease_module, "RENEW_INTERVAL", timedelta(milliseconds=10))
    sub_id, inv_id = uuid7(), uuid7()
    lease = Lease(inv_id, uuid7(), 1, datetime.now(timezone.utc) + timedelta(seconds=60))

    class _LosingLeases(FakeLeases):
        async def renew(self, active_lease: Lease) -> Lease | None:
            return None

    stream = FakeStream()
    worker = _make_worker(stream=stream, leases=_LosingLeases(lease))
    record = FakeInvestigationRecord(
        investigation_id=inv_id,
        submission_id=sub_id,
        payload={"event_id": 1, "message": "slow"},
    )
    cancelled = False

    async def fake_get_or_create(session_factory, submission_id):
        return record, False

    async def slow_pipeline_run(**kwargs):
        nonlocal cancelled
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled = True
            raise

    async def fake_sse(*args, **kwargs):
        return None

    monkeypatch.setattr(worker_module, "get_or_create_investigation", fake_get_or_create)
    monkeypatch.setattr(worker_module, "decode_submission_payload", lambda p: p)
    monkeypatch.setattr(worker_module.pipeline, "run", slow_pipeline_run)
    monkeypatch.setattr(worker_module, "publish_sse_event", fake_sse)

    await worker.handle_messages([_message("14-0", sub_id, "whatsapp")])

    assert cancelled is True
    assert stream.acked == []
    assert stream.nacked == []
