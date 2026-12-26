"""Provide the test sse endpoint module."""

import json
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from vouch.api import server as api
from vouch.api.models import InvestigationStage, SSEEventEnvelope, SSEEventType


def _stream_entries() -> list[tuple[str, list[tuple[str, dict[str, str]]]]]:
    client_ev = SSEEventEnvelope(
        submission_id="sub-1",
        event_type=SSEEventType.PROCESSING,
        stage=InvestigationStage.PLANNING,
        message="Deciding what needs a closer look.",
        details={"task_count": 2},
        recipient="chat-42",
    )
    dev_ev = SSEEventEnvelope(
        submission_id="sub-1",
        event_type=SSEEventType.PROCESSING,
        stage=InvestigationStage.INVESTIGATING,
        message=None,
        details={"tool_name": "web_search", "status": "completed"},
        recipient="chat-42",
    )
    done_ev = SSEEventEnvelope(
        submission_id="sub-1",
        event_type=SSEEventType.COMPLETED,
        stage=InvestigationStage.COMPLETED,
        message="Done.",
        details={"decision": "benign"},
        recipient="chat-42",
    )
    return [  # noqa: SCT103
        (
            "vouch:events:sub-1",
            [
                (
                    "1-0",
                    {
                        "type": "processing",
                        "terminal": "false",
                        "data": client_ev.model_dump_json(),
                    },
                ),
                (
                    "2-0",
                    {"type": "processing", "terminal": "false", "data": dev_ev.model_dump_json()},
                ),
                (
                    "3-0",
                    {"type": "completed", "terminal": "true", "data": done_ev.model_dump_json()},
                ),
            ],
        )
    ]


def test_public_sse_filters_dev_events_strips_details_and_never_leaks_recipient() -> None:
    """Run test public sse filters dev events strips details and never leaks recipient."""
    redis = AsyncMock()
    redis.xread = AsyncMock(return_value=_stream_entries())
    api.app.dependency_overrides[api.get_redis] = lambda: redis

    try:
        client = TestClient(api.app, raise_server_exceptions=False)
        with client.stream(
            "GET", "/v1/investigations/sub-1/events", headers={"Last-Event-ID": "0-5"}
        ) as resp:
            assert resp.status_code == 200
            body = "".join(resp.iter_text())
    finally:
        api.app.dependency_overrides.clear()

    assert redis.xread.await_args.kwargs["streams"] == {"vouch:events:sub-1": "0-5"}  # ty: ignore[missing-union-attribute]

    data_lines = [  # noqa: SCT201
        line.removeprefix("data: ") for line in body.splitlines() if line.startswith("data: ")
    ]
    assert len(data_lines) == 2
    first = json.loads(data_lines[0])
    second = json.loads(data_lines[1])
    assert first["data"]["stage"] == "planning"
    assert "details" not in first["data"]
    assert "recipient" not in first["data"]
    assert second["terminal"] is True
    assert "details" not in second["data"]
    assert "recipient" not in second["data"]


def test_dev_sse_includes_dev_events_and_details_without_recipient() -> None:
    """Run test dev sse includes dev events and details without recipient."""
    redis = AsyncMock()
    redis.xread = AsyncMock(return_value=_stream_entries())
    api.app.dependency_overrides[api.get_redis] = lambda: redis

    try:
        client = TestClient(api.app, raise_server_exceptions=False)
        with client.stream("GET", "/v1/dev/investigations/sub-1/events") as resp:
            assert resp.status_code == 200
            body = "".join(resp.iter_text())
    finally:
        api.app.dependency_overrides.clear()

    data_lines = [
        line.removeprefix("data: ") for line in body.splitlines() if line.startswith("data: ")
    ]
    assert len(data_lines) == 3
    assert json.loads(data_lines[0])["data"]["details"]["task_count"] == 2
    assert json.loads(data_lines[1])["data"]["details"]["tool_name"] == "web_search"
    assert "recipient" not in json.loads(data_lines[1])["data"]
    assert json.loads(data_lines[2])["terminal"] is True


def test_public_sse_emits_keep_alive_on_empty_read() -> None:
    """Run test public sse emits keep alive on empty read."""
    redis = AsyncMock()
    done_ev = SSEEventEnvelope(
        submission_id="sub-1",
        event_type=SSEEventType.COMPLETED,
        stage=InvestigationStage.COMPLETED,
        message="Done.",
    )
    redis.xread = AsyncMock(
        side_effect=[
            [],
            [
                (
                    "vouch:events:sub-1",
                    [
                        (
                            "1-0",
                            {
                                "type": "completed",
                                "terminal": "true",
                                "data": done_ev.model_dump_json(),
                            },
                        )
                    ],
                )
            ],
        ]
    )
    api.app.dependency_overrides[api.get_redis] = lambda: redis

    try:
        client = TestClient(api.app, raise_server_exceptions=False)
        with client.stream("GET", "/v1/investigations/sub-1/events") as resp:
            assert resp.status_code == 200
            body = "".join(resp.iter_text())
    finally:
        api.app.dependency_overrides.clear()

    assert ": keep-alive\n\n" in body
