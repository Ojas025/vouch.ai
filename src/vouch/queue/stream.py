"""Reusable Redis Stream service with connection pooling."""

import json
from dataclasses import fields, is_dataclass
from typing import Any

from redis import ResponseError
from redis.asyncio import ConnectionPool, Redis

from vouch.logger import get_logger
from vouch.metrics import record_counter
from vouch.observability.propagation import inject_trace_context

"""
Lease:
    while (true) {
        request = getIncomingRequest()

        if (lease.expiry - now() < 10000) {
            lease = lease.renew()
        }

        if (lease.valid()) {
            process(request)
        }
    }
"""


logger = get_logger(__name__)


def _jsonable(payload: Any) -> Any:  # noqa: ANN401
    if is_dataclass(payload) and not isinstance(payload, type):
        return {f.name: getattr(payload, f.name) for f in fields(payload)}
    return payload  # noqa: SCT102


class EventStream:
    """Represent EventStream."""

    def __init__(self, redis_url: str, stream_name: str) -> None:
        """Initialize the   init   instance."""
        self.stream_name = stream_name

        self.pool = ConnectionPool.from_url(
            url=redis_url, max_connections=20, decode_responses=True
        )
        self.client = Redis(connection_pool=self.pool, decode_responses=True)

    async def produce(self, payload: Any, trace_context: dict | None = None) -> bytes | str:  # noqa: ANN401  # ty: ignore[missing-type-argument]
        """Append a task to the event stream.

        ``trace_context`` is the W3C carrier of the request that originated the
        event. It rides inside the ``data`` body rather than as a second Redis
        field, so the message contract is unchanged; when it is None the body is
        byte-identical to what this produced before.
        """
        body = _jsonable(payload)
        if trace_context:
            body = inject_trace_context(dict(body), trace_context)
        return await self.client.xadd(  # noqa: SCT102
            self.stream_name, {"data": json.dumps(body)}, maxlen=100_000, approximate=True
        )

    async def ensure_group(self, group_name: str) -> None:
        """Create the consumer group if it is not present.

        When a consumer group with the same name already exists, the command returns a -BUSYGROUP error.
        """
        try:
            await self.client.xgroup_create(self.stream_name, group_name, id="0", mkstream=True)
        except ResponseError as e:
            if "BUSYGROUP" not in str(e):
                # Raise only if it errors something apart from group already exists
                raise

    async def delete_group(self, group_name: str) -> None:
        """Delete the existing consumer group."""
        await self.client.xgroup_destroy(self.stream_name, group_name)

    async def consume(
        self, group_name: str, consumer_id: str, count: int, block_ms: int = 500
    ) -> Any:  # noqa: ANN401
        """Read new entries from the queue for this consumer.

        > : deliver only messages not yet received by any consumer in the group.
        """
        return await self.client.xreadgroup(
            groupname=group_name,
            consumername=consumer_id,
            streams={self.stream_name: ">"},
            count=count,
            block=block_ms,
        )

    async def recover(
        self, group_name: str, consumer_name: str, min_idle_ms: int, count: int = 10
    ) -> Any:  # noqa: ANN401
        """Recover pending entries that have exceeded the idle threshold."""
        cursor = "0-0"

        while True:
            response = await self.client.xautoclaim(
                name=self.stream_name,
                groupname=group_name,
                consumername=consumer_name,
                min_idle_time=min_idle_ms,
                start_id=cursor,
                count=count,
            )

            cursor = response[0]
            messages = response[1]
            deleted_ids = response[2]

            if deleted_ids:
                record_counter(
                    "vouch.queue.pending_deleted",
                    "Pending queue entries deleted",
                    attributes={"queue": self.stream_name},
                )
                logger.warning(
                    "deleted stream entries removed from pending list",
                    extra={"event": "job.pending_entries_deleted", "count": len(deleted_ids)},
                )

            if messages or deleted_ids:
                yield messages, deleted_ids

            if cursor in ("0-0", b"0-0"):
                break

    async def ack(self, group_name: str, message_id: str) -> Any:  # noqa: ANN401
        """Acknowledge and mark the message as processed, removing it from the pending entries list (PEL)."""
        return await self.client.xack(self.stream_name, group_name, message_id)

    async def nack(self, group_name: str, message_id: str) -> Any:  # noqa: ANN401
        """Negative acknowledgement for marking failed messages, moves it to NACK portion of PEL."""
        return await self.client.xnack(self.stream_name, group_name, "FAIL", message_id)

    async def close(self) -> None:
        """Gracefully close all open TCP connections."""
        await self.pool.disconnect()
        await self.client.aclose()
