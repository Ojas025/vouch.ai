from redis.asyncio.client import Redis
from redis.exceptions import RedisError
from redis.typing import EncodableT, FieldT
from vouch.api.models import SSEEventEnvelope, SSEEventType
from vouch.config import settings
from vouch.ingestion import Channel

async def publish_sse_event(redis: Redis, submission_id: str, channel: Channel, event_data: SSEEventEnvelope):
    """Publish an SSE event to the submission stream and, for client-facing non-web events, the notifications stream."""
    is_terminal = event_data.event_type == SSEEventType.COMPLETED or (
        event_data.event_type == SSEEventType.FAILED
        and bool(event_data.details.get("terminal", True))
    )

    fields: dict[FieldT, EncodableT] = {
        "submission_id": submission_id,
        "channel": channel.value,
        "type": event_data.event_type.value,
        "terminal": "true" if is_terminal else "false",
        "data": event_data.model_dump_json(),
        "recipient": event_data.recipient if event_data.recipient else "",
    }

    try:
        if channel != Channel.WEB and event_data.message is not None:
            await redis.xadd(
                settings.notifications_stream_key,
                fields=fields,
            )

        stream_key = f"vouch:events:{submission_id}"

        async with redis.pipeline() as pipe:
            pipe.xadd(
                stream_key,
                fields=fields,
                maxlen=1000,
                approximate=True
            )
            pipe.expire(stream_key, 3600)
            await pipe.execute()

    except RedisError:
        pass
