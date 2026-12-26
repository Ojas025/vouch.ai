"""Provide the notifier module."""

import asyncio
import logging

import httpx
from redis.asyncio import Redis
from redis.exceptions import ResponseError

from vouch.api.models import SSEEventEnvelope
from vouch.channels.adapter import ChannelAdapter
from vouch.config import settings
from vouch.context import create_channel_adapters
from vouch.utils import uuid7

logger = logging.getLogger(__name__)


async def run_notifier() -> None:
    """Run the notifier loop."""
    async with (
        Redis.from_url(settings.redis_url, decode_responses=True) as redis,
        httpx.AsyncClient(timeout=20) as client,
    ):
        adapters = create_channel_adapters(client)

        await notifier_loop(redis, adapters)


async def resolve_recipient(submission_id: str) -> str:  # ty: ignore[invalid-implicit-return-in-function-with-stub-body]
    """Resolve the recipient for a given submission ID.

    Args:
        submission_id (str): The unique identifier for the submission.
    """
    ...


def format_notification(envelope: SSEEventEnvelope) -> str:
    """Format a client-facing notification without exposing internal details."""
    if not envelope.message:
        return ""
    return envelope.message.strip()  # noqa: SCT102


async def notifier_loop(redis: Redis, adapters: dict[str, ChannelAdapter]) -> None:
    """Continuously read from the Redis stream and send notifications via the appropriate channel adapters."""
    stream = settings.notifications_stream_key
    group = settings.notifications_group_name
    consumer_id = str(uuid7())

    try:
        await redis.xgroup_create(
            stream,
            group,
            id="0-0",
            mkstream=True,
        )
    except ResponseError as exc:
        if "BUSYGROUP" not in str(exc):
            raise

    while True:
        result = await redis.xreadgroup(
            groupname=group,
            consumername=consumer_id,
            streams={stream: ">"},
            count=10,
            block=15000,
        )

        if not isinstance(result, list):
            continue

        for _, entries in result:
            for entry_id, event in entries:
                try:
                    channel = event["channel"]
                    recipient = event["recipient"]

                    envelope = SSEEventEnvelope.model_validate_json(event["data"])

                    adapter = adapters[channel]
                    message = format_notification(envelope)

                    if recipient and message:
                        await adapter.send_message(
                            recipient=recipient,
                            message=message,
                        )

                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Notification failed: %s",
                        type(exc).__name__,
                    )

                await redis.xack(stream, group, entry_id)


if __name__ == "__main__":
    asyncio.run(run_notifier())
