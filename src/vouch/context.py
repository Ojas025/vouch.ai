"""Provide the context module."""

from dataclasses import dataclass

import httpx
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool
from redis.asyncio.client import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from vouch.agents.registry import TOOL_DEFINITIONS
from vouch.channels.adapter import ChannelAdapter
from vouch.channels.telegram import TelegramAdapter
from vouch.channels.whatsapp import WhatsAppAdapter
from vouch.config import settings
from vouch.db.session import SessionLocal
from vouch.lease import LeaseManager
from vouch.ledger.ledger import EvidenceLedger
from vouch.logger import get_logger
from vouch.queue.stream import EventStream
from vouch.tools.budget import BudgetManager
from vouch.tools.gateway import ToolGateway
from vouch.tools.rate_limit import RateLimiter
from vouch.tools.registry import ToolRegistry

logger = get_logger(__name__)


@dataclass(frozen=True)
class WorkerContext:
    """Represent WorkerContext."""

    session_factory: async_sessionmaker[AsyncSession]
    redis: Redis
    stream: EventStream
    leases: LeaseManager
    ledger: EvidenceLedger
    tool_registry: ToolRegistry
    tool_gateway: ToolGateway
    rate_limiter: RateLimiter
    db_pool: AsyncConnectionPool[AsyncConnection[DictRow]]
    adapters: dict[str, ChannelAdapter]
    http_client: httpx.AsyncClient


def create_channel_adapters(client: httpx.AsyncClient) -> dict[str, ChannelAdapter]:
    """Run create channel adapters."""
    return {
        "whatsapp": WhatsAppAdapter(client),
        "telegram": TelegramAdapter(client),
    }


async def init_worker_context() -> WorkerContext:
    """Run init worker context."""
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    stream = EventStream(redis_url=settings.redis_url, stream_name=settings.job_queue_stream_key)

    session_factory = SessionLocal
    leases = LeaseManager(session_factory)
    ledger = EvidenceLedger(session_factory)
    tool_registry = ToolRegistry()
    rate_limiter = RateLimiter(max_tokens=30, refill_rate=0.5)
    budget_manager = BudgetManager(session_factory)
    tool_gateway = ToolGateway(
        registry=tool_registry,
        budget_manager=budget_manager,
        rate_limiter=rate_limiter,
        session_factory=session_factory,
        redis=redis,
    )

    http_client = httpx.AsyncClient(timeout=20)
    adapters = create_channel_adapters(http_client)

    # psycopg conninfo takes a bare postgres:// URI; settings.postgres_url
    # carries the SQLAlchemy driver suffix (postgresql+psycopg://).
    pool: AsyncConnectionPool[AsyncConnection[DictRow]] = AsyncConnectionPool(
        conninfo=settings.postgres_url.replace("postgresql+psycopg://", "postgresql://", 1),
        min_size=1,
        max_size=10,
        kwargs={
            "row_factory": dict_row,
            "autocommit": True,
            "prepare_threshold": 0,
        },
        open=False,
    )

    await pool.open(wait=True)

    tool_registry.register(TOOL_DEFINITIONS)

    logger.info("worker context initialized", extra={"event": "worker.context_ready"})

    return WorkerContext(
        session_factory=session_factory,
        leases=leases,
        ledger=ledger,
        tool_registry=tool_registry,
        tool_gateway=tool_gateway,
        stream=stream,
        redis=redis,
        rate_limiter=rate_limiter,
        adapters=adapters,
        http_client=http_client,
        db_pool=pool,
    )
