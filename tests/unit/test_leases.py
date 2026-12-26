"""Provide the test leases module."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy.sql.dml import Update
from sqlalchemy.sql.selectable import Select

import vouch.lease as lease_module
from vouch.lease import Lease, LeaseKeeper, LeaseManager
from vouch.utils import uuid7


@dataclass
class FakeInvestigationRow:
    """Represent FakeInvestigationRow."""

    investigation_id: UUID
    status: str
    attempts: int
    max_attempts: int
    fencing_token: int
    lease_owner: UUID | None = None
    lease_expires_at: datetime | None = None
    lease_renewed_at: datetime | None = None
    not_before: datetime | None = None


class _FakeResult:
    def __init__(self, row: FakeInvestigationRow | None) -> None:
        self._row = row

    def one_or_none(self) -> FakeInvestigationRow | None:
        return self._row


class _FakeTransaction:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:  # noqa: ANN401
        return False


class FakeLeaseStore:
    """Represent FakeLeaseStore."""

    def __init__(self, now: datetime) -> None:
        """Initialize the   init   instance."""
        self.now = now
        self.rows: dict[UUID, FakeInvestigationRow] = {}

    def add(self, row: FakeInvestigationRow) -> None:
        """Implement the add operation."""
        self.rows[row.investigation_id] = row

    def session_factory(self) -> "_FakeLeaseSession":
        """Implement the session factory operation."""
        return _FakeLeaseSession(self)


class _FakeLeaseSession:
    def __init__(self, store: FakeLeaseStore) -> None:
        self._store = store

    async def __aenter__(self) -> "_FakeLeaseSession":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:  # noqa: ANN401
        return False

    def begin(self) -> _FakeTransaction:
        return _FakeTransaction()

    async def execute(self, stmt: Any) -> _FakeResult:  # noqa: ANN401
        if isinstance(stmt, Select):
            compiled = stmt.compile()
            inv_id = next(v for k, v in compiled.params.items() if "investigation_id" in k)
            return _FakeResult(self._store.rows.get(inv_id))  # noqa: SCT103

        if isinstance(stmt, Update):
            sql = str(stmt.compile())
            params = stmt.compile().params
            inv_id = next(v for k, v in params.items() if "investigation_id" in k)
            row = self._store.rows.get(inv_id)
            if row is None:
                return _FakeResult(None)

            now = self._store.now

            set_clause = sql.split("WHERE", 1)[0].replace(" ", "")

            # Distinguish release / acquire / renew by the columns in the SET clause.
            if "not_before=" in set_clause:
                row.status = "retry"
                row.not_before = now + timedelta(seconds=30)
                row.lease_owner = None
                row.lease_expires_at = None
                row.lease_renewed_at = None
                return _FakeResult(row)  # noqa: SCT103

            ttl_param = next(
                (v for k, v in params.items() if isinstance(v, timedelta)),
                None,
            )

            if "lease_owner=" in set_clause:
                # acquire()
                if row.attempts >= row.max_attempts:
                    return _FakeResult(None)
                eligible = (  # noqa: SCT102
                    (row.status == "received" and row.lease_owner is None)
                    or (
                        row.status == "processing"
                        and row.lease_expires_at is not None
                        and row.lease_expires_at <= now
                    )
                    or (
                        row.status == "retry"
                        and row.not_before is not None
                        and row.not_before <= now
                        and row.lease_owner is None
                    )
                )
                if not eligible:
                    return _FakeResult(None)
                owner_id = params["lease_owner"]  # noqa: SCT102
                row.status = "processing"
                row.lease_owner = owner_id
                row.lease_expires_at = now + ttl_param  # ty: ignore[unsupported-operator]
                row.lease_renewed_at = now
                row.fencing_token += 1
                row.attempts += 1
                return _FakeResult(row)  # noqa: SCT103

            # renew()
            owner_id = next(v for k, v in params.items() if "lease_owner" in k)
            token = next(v for k, v in params.items() if "fencing_token" in k)
            if (
                row.status == "processing"
                and row.lease_owner == owner_id
                and row.fencing_token == token
                and row.lease_expires_at is not None
                and row.lease_expires_at > now
            ):
                row.lease_expires_at = now + ttl_param  # ty: ignore[unsupported-operator]
                row.lease_renewed_at = now
                return _FakeResult(row)  # noqa: SCT103
            return _FakeResult(None)  # noqa: SCT102

        raise AssertionError(f"Unexpected statement: {stmt!r}")


def _base_now() -> datetime:
    return datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


@pytest.mark.asyncio
async def test_acquire_received_investigation_returns_lease_with_incremented_token() -> None:
    """Run test acquire received investigation returns lease with incremented token."""
    now = _base_now()
    inv_id, owner_id = uuid7(), uuid7()
    store = FakeLeaseStore(now)
    store.add(
        FakeInvestigationRow(inv_id, status="received", attempts=0, max_attempts=3, fencing_token=0)
    )
    manager = LeaseManager(store.session_factory)

    lease = await manager.acquire(inv_id, owner_id)

    assert lease is not None
    assert lease.investigation_id == inv_id
    assert lease.owner == owner_id
    assert lease.fencing_token == 1
    assert lease.expires_at == now + lease_module.LEASE_TTL
    assert store.rows[inv_id].status == "processing"
    assert store.rows[inv_id].attempts == 1


@pytest.mark.asyncio
async def test_acquire_refuses_when_another_valid_lease_exists() -> None:
    """Run test acquire refuses when another valid lease exists."""
    now = _base_now()
    inv_id, holder, challenger = uuid7(), uuid7(), uuid7()
    store = FakeLeaseStore(now)
    store.add(
        FakeInvestigationRow(
            inv_id,
            status="processing",
            attempts=1,
            max_attempts=3,
            fencing_token=1,
            lease_owner=holder,
            lease_expires_at=now + timedelta(seconds=30),
        )
    )
    manager = LeaseManager(store.session_factory)

    assert await manager.acquire(inv_id, challenger) is None
    assert store.rows[inv_id].lease_owner == holder
    assert store.rows[inv_id].fencing_token == 1


@pytest.mark.asyncio
async def test_acquire_reacquires_expired_processing_lease_and_bumps_token() -> None:
    """Run test acquire reacquires expired processing lease and bumps token."""
    now = _base_now()
    inv_id, old_owner, new_owner = uuid7(), uuid7(), uuid7()
    store = FakeLeaseStore(now)
    store.add(
        FakeInvestigationRow(
            inv_id,
            status="processing",
            attempts=1,
            max_attempts=3,
            fencing_token=2,
            lease_owner=old_owner,
            lease_expires_at=now - timedelta(seconds=1),
        )
    )
    manager = LeaseManager(store.session_factory)

    lease = await manager.acquire(inv_id, new_owner)

    assert lease is not None
    assert lease.owner == new_owner
    assert lease.fencing_token == 3
    assert store.rows[inv_id].attempts == 2


@pytest.mark.asyncio
async def test_acquire_and_renew_use_custom_ttl() -> None:
    """Run test acquire and renew use custom ttl."""
    now = _base_now()
    custom_ttl = timedelta(seconds=15)
    inv_id, owner_id = uuid7(), uuid7()
    store = FakeLeaseStore(now)
    store.add(
        FakeInvestigationRow(inv_id, status="received", attempts=0, max_attempts=3, fencing_token=0)
    )
    manager = LeaseManager(store.session_factory, ttl=custom_ttl)

    acquired = await manager.acquire(inv_id, owner_id)
    assert acquired is not None
    assert acquired.expires_at == now + custom_ttl

    store.now = now + timedelta(seconds=5)
    renewed = await manager.renew(acquired)
    assert renewed is not None
    assert renewed.expires_at == store.now + custom_ttl


@pytest.mark.asyncio
async def test_renew_rejects_at_exact_expiry_boundary() -> None:
    """Run test renew rejects at exact expiry boundary."""
    now = _base_now()
    inv_id, owner_id = uuid7(), uuid7()
    store = FakeLeaseStore(now)
    store.add(
        FakeInvestigationRow(
            inv_id,
            status="processing",
            attempts=1,
            max_attempts=3,
            fencing_token=1,
            lease_owner=owner_id,
            lease_expires_at=now,
        )
    )
    manager = LeaseManager(store.session_factory)
    lease = Lease(inv_id, owner_id, 1, now)

    assert await manager.renew(lease) is None


@pytest.mark.asyncio
async def test_acquire_retryable_investigation_respects_not_before() -> None:
    """Run test acquire retryable investigation respects not before."""
    now = _base_now()
    inv_id, owner_id = uuid7(), uuid7()
    not_before = now + timedelta(seconds=10)
    store = FakeLeaseStore(now)
    store.add(
        FakeInvestigationRow(
            inv_id,
            status="retry",
            attempts=1,
            max_attempts=3,
            fencing_token=1,
            not_before=not_before,
        )
    )
    manager = LeaseManager(store.session_factory)

    store.now = not_before - timedelta(seconds=1)
    assert await manager.acquire(inv_id, owner_id) is None

    store.now = not_before
    lease = await manager.acquire(inv_id, owner_id)
    assert lease is not None
    assert lease.fencing_token == 2


@pytest.mark.asyncio
async def test_acquire_refuses_when_attempts_reached_max_attempts() -> None:
    """Run test acquire refuses when attempts reached max attempts."""
    now = _base_now()
    inv_id, owner_id = uuid7(), uuid7()
    store = FakeLeaseStore(now)
    store.add(
        FakeInvestigationRow(inv_id, status="received", attempts=3, max_attempts=3, fencing_token=2)
    )
    manager = LeaseManager(store.session_factory)

    assert await manager.acquire(inv_id, owner_id) is None


@pytest.mark.asyncio
async def test_renew_succeeds_for_valid_owner_token_status_and_expiry() -> None:
    """Run test renew succeeds for valid owner token status and expiry."""
    now = _base_now()
    inv_id, owner_id = uuid7(), uuid7()
    store = FakeLeaseStore(now)
    store.add(
        FakeInvestigationRow(
            inv_id,
            status="processing",
            attempts=1,
            max_attempts=3,
            fencing_token=4,
            lease_owner=owner_id,
            lease_expires_at=now + timedelta(seconds=15),
        )
    )
    manager = LeaseManager(store.session_factory)
    current = Lease(inv_id, owner_id, 4, now + timedelta(seconds=15))

    renewed = await manager.renew(current)

    assert renewed is not None
    assert renewed.owner == owner_id
    assert renewed.fencing_token == 4
    assert renewed.expires_at == now + lease_module.LEASE_TTL


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "row_owner_matches", "row_token", "expires_offset"),
    [
        ("processing", False, 1, 30),  # stale owner
        ("processing", True, 2, 30),  # stale fencing token
        ("processing", True, 1, -1),  # expired lease
        ("retry", True, 1, 30),  # non-processing investigation
    ],
)
async def test_renew_refuses_invalid_leases(
    status: str, row_owner_matches: bool, row_token: int, expires_offset: int
) -> None:
    """Run test renew refuses invalid leases."""
    now = _base_now()
    inv_id, owner_id = uuid7(), uuid7()
    store = FakeLeaseStore(now)
    store.add(
        FakeInvestigationRow(
            inv_id,
            status=status,
            attempts=1,
            max_attempts=3,
            fencing_token=row_token,
            lease_owner=owner_id if row_owner_matches else uuid7(),
            lease_expires_at=now + timedelta(seconds=expires_offset),
        )
    )
    manager = LeaseManager(store.session_factory)
    lease = Lease(inv_id, owner_id, 1, now + timedelta(seconds=30))

    assert await manager.renew(lease) is None


@pytest.mark.asyncio
async def test_release_valid_lease_sets_retry_and_clears_ownership() -> None:
    """Run test release valid lease sets retry and clears ownership."""
    now = _base_now()
    inv_id, owner_id = uuid7(), uuid7()
    store = FakeLeaseStore(now)
    store.add(
        FakeInvestigationRow(
            inv_id,
            status="processing",
            attempts=1,
            max_attempts=3,
            fencing_token=1,
            lease_owner=owner_id,
            lease_expires_at=now + timedelta(seconds=30),
        )
    )
    manager = LeaseManager(store.session_factory)

    await manager.release(Lease(inv_id, owner_id, 1, now + timedelta(seconds=30)))

    row = store.rows[inv_id]
    assert row.status == "retry"
    assert row.lease_owner is None
    assert row.lease_expires_at is None
    assert row.lease_renewed_at is None
    assert row.not_before == now + timedelta(seconds=30)


@pytest.mark.asyncio
async def test_release_rejects_foreign_or_stale_lease() -> None:
    """Run test release rejects foreign or stale lease."""
    now = _base_now()
    inv_id, owner_id, other_id = uuid7(), uuid7(), uuid7()
    store = FakeLeaseStore(now)
    store.add(
        FakeInvestigationRow(
            inv_id,
            status="processing",
            attempts=1,
            max_attempts=3,
            fencing_token=2,
            lease_owner=owner_id,
            lease_expires_at=now + timedelta(seconds=30),
        )
    )
    manager = LeaseManager(store.session_factory)

    with pytest.raises(RuntimeError, match="verification failed"):
        await manager.release(Lease(inv_id, other_id, 2, now + timedelta(seconds=30)))

    with pytest.raises(RuntimeError, match="verification failed"):
        await manager.release(Lease(inv_id, owner_id, 1, now + timedelta(seconds=30)))


class _StubLeaseManager:
    def __init__(self, responses: list[Lease | Exception | None]) -> None:
        self._responses = list(responses)
        self.calls = 0

    async def renew(self, lease: Lease) -> Lease | None:
        self.calls += 1
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item  # noqa: SCT102


@pytest.mark.asyncio
async def test_lease_keeper_updates_lease_after_heartbeat(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run test lease keeper updates lease after heartbeat."""
    monkeypatch.setattr(lease_module, "RENEW_INTERVAL", timedelta(milliseconds=10))
    now = _base_now()
    initial = Lease(uuid7(), uuid7(), 1, now + timedelta(seconds=10))
    renewed = Lease(initial.investigation_id, initial.owner, 1, now + timedelta(seconds=60))
    manager = _StubLeaseManager([renewed])
    keeper = LeaseKeeper(manager, initial)  # ty: ignore[invalid-argument-type]

    keeper.start()
    try:  # noqa: SCT101
        for _ in range(20):
            if manager.calls >= 1:
                break
            await asyncio.sleep(0.005)  # noqa: SCT102
    finally:
        await keeper.stop()

    assert keeper.lease == renewed


@pytest.mark.asyncio
async def test_lease_keeper_signals_loss_when_renewal_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run test lease keeper signals loss when renewal returns none."""
    monkeypatch.setattr(lease_module, "RENEW_INTERVAL", timedelta(milliseconds=10))
    initial = Lease(uuid7(), uuid7(), 1, _base_now() + timedelta(seconds=10))
    keeper = LeaseKeeper(_StubLeaseManager([None]), initial)  # ty: ignore[invalid-argument-type]

    keeper.start()
    try:  # noqa: SCT101
        await asyncio.wait_for(keeper.wait_for_loss(), timeout=1.0)
    finally:
        await keeper.stop()


@pytest.mark.asyncio
async def test_lease_keeper_signals_loss_when_renewal_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run test lease keeper signals loss when renewal raises."""
    monkeypatch.setattr(lease_module, "RENEW_INTERVAL", timedelta(milliseconds=10))
    initial = Lease(uuid7(), uuid7(), 1, _base_now() + timedelta(seconds=10))
    keeper = LeaseKeeper(_StubLeaseManager([RuntimeError("db blip")]), initial)  # ty: ignore[invalid-argument-type]

    keeper.start()
    try:  # noqa: SCT101
        await asyncio.wait_for(keeper.wait_for_loss(), timeout=1.0)
    finally:
        await keeper.stop()


@pytest.mark.asyncio
async def test_lease_keeper_stops_loop_when_renewal_raises_after_prior_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run test lease keeper stops loop when renewal raises after prior success."""
    monkeypatch.setattr(lease_module, "RENEW_INTERVAL", timedelta(milliseconds=10))
    now = _base_now()
    initial = Lease(uuid7(), uuid7(), 1, now + timedelta(seconds=10))
    renewed = Lease(initial.investigation_id, initial.owner, 1, now + timedelta(seconds=60))
    manager = _StubLeaseManager([renewed, RuntimeError("db blip")])
    keeper = LeaseKeeper(manager, initial)  # ty: ignore[invalid-argument-type]

    keeper.start()
    try:  # noqa: SCT101
        await asyncio.wait_for(keeper.wait_for_loss(), timeout=1.0)
    finally:
        await keeper.stop()

    assert manager.calls == 2
    assert keeper.lease == renewed


@pytest.mark.asyncio
async def test_lease_keeper_stops_cleanly_without_renewing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run test lease keeper stops cleanly without renewing."""
    monkeypatch.setattr(lease_module, "RENEW_INTERVAL", timedelta(seconds=10))
    initial = Lease(uuid7(), uuid7(), 1, _base_now() + timedelta(seconds=10))
    manager = _StubLeaseManager([])
    keeper = LeaseKeeper(manager, initial)  # ty: ignore[invalid-argument-type]

    keeper.start()
    await keeper.stop()

    assert manager.calls == 0


@pytest.mark.asyncio
async def test_lease_keeper_rejects_starting_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    """Run test lease keeper rejects starting twice."""
    monkeypatch.setattr(lease_module, "RENEW_INTERVAL", timedelta(seconds=10))
    initial = Lease(uuid7(), uuid7(), 1, _base_now() + timedelta(seconds=10))
    keeper = LeaseKeeper(_StubLeaseManager([]), initial)  # ty: ignore[invalid-argument-type]

    keeper.start()
    try:  # noqa: SCT101
        with pytest.raises(RuntimeError, match="already been started"):
            keeper.start()
    finally:
        await keeper.stop()
