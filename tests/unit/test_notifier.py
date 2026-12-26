"""Provide the test notifier module."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from vouch.api.models import InvestigationStage, SSEEventEnvelope, SSEEventType
from vouch.notifier import format_notification, notifier_loop


def test_format_notification_contract() -> None:
    """Run test format notification contract."""
    dev_only = SSEEventEnvelope(
        submission_id="sub-1",
        event_type=SSEEventType.PROCESSING,
        stage=InvestigationStage.INVESTIGATING,
        message=None,
        details={"tool_name": "url_scan"},
    )
    assert format_notification(dev_only) == ""

    client = SSEEventEnvelope(
        submission_id="sub-1",
        event_type=SSEEventType.COMPLETED,
        stage=InvestigationStage.COMPLETED,
        message="  This link appears safe.  ",
        details={"decision": "benign"},
    )
    formatted = format_notification(client)
    assert formatted == "This link appears safe."
    assert "benign" not in formatted


@pytest.mark.asyncio
async def test_notifier_loop_skips_invalid_events_survives_errors_and_acks() -> None:
    """Run test notifier loop skips invalid events survives errors and acks."""
    valid_env = SSEEventEnvelope(
        submission_id="sub-1",
        event_type=SSEEventType.COMPLETED,
        stage=InvestigationStage.COMPLETED,
        message="All clear.",
    )
    dev_env = SSEEventEnvelope(
        submission_id="sub-1",
        event_type=SSEEventType.PROCESSING,
        stage=InvestigationStage.INVESTIGATING,
        message=None,
        details={"tool_name": "url_scan"},
    )
    batch = [
        (
            "vouch:notifications",
            [
                (
                    "1-0",
                    {
                        "channel": "telegram",
                        "recipient": "chat-1",
                        "data": dev_env.model_dump_json(),
                    },
                ),
                (
                    "2-0",
                    {"channel": "telegram", "recipient": "", "data": valid_env.model_dump_json()},
                ),
                ("3-0", {"channel": "telegram", "recipient": "chat-1", "data": "{bad-json"}),
                (
                    "4-0",
                    {
                        "channel": "telegram",
                        "recipient": "chat-1",
                        "data": valid_env.model_dump_json(),
                    },
                ),
            ],
        )
    ]

    redis = AsyncMock()
    redis.xgroup_create = AsyncMock()
    redis.xack = AsyncMock()
    redis.xreadgroup = AsyncMock(side_effect=[batch, asyncio.CancelledError()])

    adapter = AsyncMock()
    adapter.send_message = AsyncMock(side_effect=[RuntimeError("provider down")])

    with pytest.raises(asyncio.CancelledError):
        await notifier_loop(redis, {"telegram": adapter})

    adapter.send_message.assert_awaited_once_with(recipient="chat-1", message="All clear.")
    acked_ids = [call.args[2] for call in redis.xack.await_args_list]
    assert acked_ids == ["1-0", "2-0", "3-0", "4-0"]
