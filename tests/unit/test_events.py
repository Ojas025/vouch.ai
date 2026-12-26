"""Provide the test events module."""

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError
from redis.exceptions import RedisError

from vouch.api.models import InvestigationStage, SSEEventEnvelope, SSEEventType
from vouch.events import publish_sse_event
from vouch.ingestion import Channel


def _make_redis_mock() -> AsyncMock:
    redis = AsyncMock()  # noqa: SCT201
    pipe = MagicMock()
    pipe.xadd = MagicMock()
    pipe.expire = MagicMock()
    pipe.execute = AsyncMock(return_value=["1-0", True])
    pipe_cm = AsyncMock()
    pipe_cm.__aenter__.return_value = pipe
    pipe_cm.__aexit__.return_value = None
    redis.pipeline = MagicMock(return_value=pipe_cm)
    redis._pipe = pipe
    return redis  # noqa: SCT103


def test_envelope_contract_forbids_unknown_fields_and_excludes_recipient() -> None:
    """Run test envelope contract forbids unknown fields and excludes recipient."""
    with pytest.raises(ValidationError):
        SSEEventEnvelope(
            submission_id="sub-1",
            event_type=SSEEventType.ACCEPTED,
            progress=10,  # ty: ignore[unknown-argument]
        )

    envelope = SSEEventEnvelope(
        submission_id="sub-1",
        event_type=SSEEventType.ACCEPTED,
        stage=InvestigationStage.RECEIVED,
        message="Got your request.",
        recipient="secret-chat-id",
    )
    serialized = json.loads(envelope.model_dump_json())
    assert "recipient" not in serialized
    assert serialized["stage"] == "received"


@pytest.mark.asyncio
async def test_publish_client_non_web_event_fans_out_to_both_streams() -> None:
    """Run test publish client non web event fans out to both streams."""
    redis = _make_redis_mock()
    envelope = SSEEventEnvelope(
        submission_id="sub-1",
        event_type=SSEEventType.ACCEPTED,
        stage=InvestigationStage.RECEIVED,
        message="Got your request. Starting up.",
        recipient="chat-42",
    )

    await publish_sse_event(redis, "sub-1", Channel.TELEGRAM, envelope)

    assert redis.xadd.await_args.args[0] == "vouch:notifications"
    notif_fields = redis.xadd.await_args.kwargs["fields"]
    assert notif_fields["type"] == "accepted"
    assert notif_fields["terminal"] == "false"
    assert notif_fields["recipient"] == "chat-42"
    assert json.loads(notif_fields["data"])["stage"] == "received"

    assert redis._pipe.xadd.call_args.args[0] == "vouch:events:sub-1"
    redis._pipe.expire.assert_called_once_with("vouch:events:sub-1", 3600)


@pytest.mark.asyncio
async def test_publish_dev_only_event_never_hits_notifications_stream() -> None:
    """Run test publish dev only event never hits notifications stream."""
    redis = _make_redis_mock()
    envelope = SSEEventEnvelope(
        submission_id="sub-2",
        event_type=SSEEventType.PROCESSING,
        stage=InvestigationStage.INVESTIGATING,
        message=None,
        details={"tool_name": "web_search", "status": "completed"},
        recipient="chat-42",
    )

    await publish_sse_event(redis, "sub-2", Channel.TELEGRAM, envelope)

    redis.xadd.assert_not_awaited()
    fields = redis._pipe.xadd.call_args.kwargs["fields"]
    assert fields["type"] == "processing"
    assert fields["terminal"] == "false"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("event_type", "stage", "details", "expected_terminal"),
    [
        (SSEEventType.COMPLETED, InvestigationStage.COMPLETED, {}, "true"),
        (SSEEventType.FAILED, InvestigationStage.FAILED, {}, "true"),
        (SSEEventType.FAILED, InvestigationStage.RETRYING, {"terminal": False}, "false"),
    ],
)
async def test_publish_terminal_semantics(
    event_type: Any,  # noqa: ANN401
    stage: Any,  # noqa: ANN401
    details: Any,  # noqa: ANN401
    expected_terminal: object,
) -> None:
    """Run test publish terminal semantics."""
    redis = _make_redis_mock()
    envelope = SSEEventEnvelope(
        submission_id="sub-3",
        event_type=event_type,
        stage=stage,
        message="Update.",
        details=details,
    )

    await publish_sse_event(redis, "sub-3", Channel.WEB, envelope)

    fields = redis._pipe.xadd.call_args.kwargs["fields"]
    assert fields["terminal"] == expected_terminal


@pytest.mark.asyncio
async def test_publish_swallows_redis_error() -> None:
    """Run test publish swallows redis error."""
    redis = _make_redis_mock()
    redis.xadd.side_effect = RedisError("boom")
    envelope = SSEEventEnvelope(
        submission_id="sub-5",
        event_type=SSEEventType.QUEUED,
        stage=InvestigationStage.QUEUED,
        message="In line to be checked.",
        recipient="chat-99",
    )

    await publish_sse_event(redis, "sub-5", Channel.WHATSAPP, envelope)
