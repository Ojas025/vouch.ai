"""Provide the test ledger module."""

import os
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from vouch.db.models import Base, Entities, Investigations, NodeExecutions
from vouch.ledger.ledger import EvidenceLedger
from vouch.ledger.models import Evidence
from vouch.security import TrustLevel

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def ledger_database() -> Any:  # noqa: ANN401
    """Run ledger database."""
    database_url = os.getenv("POSTGRES_TEST_URL")
    if not database_url:
        pytest.skip("POSTGRES_TEST_URL is required for ledger database tests")

    engine = create_async_engine(database_url)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)

    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield sessions
    finally:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
        await engine.dispose()  # noqa: SCT102


async def seed_investigation(sessions: Any, *, investigation_id: UUID | None = None) -> Any:  # noqa: ANN401
    """Run seed investigation."""
    investigation_id = investigation_id or uuid4()
    node_execution_id = uuid4()
    async with sessions() as session:
        session.add(
            Investigations(
                investigation_id=investigation_id,
                submission_id=uuid4(),
                payload="test submission",
                sha256_digest=uuid4().hex,
                reason="initial",
            )
        )
        session.add(
            NodeExecutions(
                node_execution_id=node_execution_id,
                investigation_id=investigation_id,
                node_name="test-node",
                status="completed",
                started_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        await session.commit()
    return investigation_id, node_execution_id  # noqa: SCT102


def make_evidence(
    investigation_id: UUID,
    node_execution_id: UUID,
    *,
    evidence_id: UUID | None = None,
    payload: str = "observation",
    observed_at: datetime | None = None,
    entity_ids: list[UUID] | None = None,
    supersedes_evidence_id: UUID | None = None,
    supersession_reason: str | None = None,
) -> Evidence:
    """Run make evidence."""
    return Evidence(
        evidence_id=str(evidence_id or uuid4()),
        investigation_id=investigation_id,
        supersedes_evidence_id=supersedes_evidence_id,
        supersession_reason=supersession_reason,
        node_execution_id=node_execution_id,
        entity_ids=entity_ids or [],
        payload=payload,
        trust=TrustLevel.DETERMINISTIC,
        observed_at=observed_at or datetime(2026, 1, 2, tzinfo=UTC),
    )


async def seed_entity(sessions: Any, investigation_id: UUID, entity_id: UUID | None = None) -> UUID:  # noqa: ANN401
    """Run seed entity."""
    entity_id = entity_id or uuid4()
    async with sessions() as session:
        session.add(
            Entities(
                entity_id=entity_id,
                investigation_id=investigation_id,
                entity_type="url",
                payload={"value": "https://example.com"},
                identity_key=str(entity_id),
            )
        )
        await session.commit()
    return entity_id  # noqa: SCT102


async def test_append_round_trip_deduplicates_entity_links_and_preserves_result_order(
    ledger_database: Any,  # noqa: ANN401
) -> None:
    """Run test append round trip deduplicates entity links and preserves result order."""
    investigation_id, node_execution_id = await seed_investigation(ledger_database)
    entity_a = await seed_entity(ledger_database, investigation_id)
    entity_b = await seed_entity(ledger_database, investigation_id)
    first = make_evidence(
        investigation_id,
        node_execution_id,
        payload="first",
        entity_ids=[entity_b, entity_a, entity_a],
    )
    second = make_evidence(investigation_id, node_execution_id, payload="second")
    ledger = EvidenceLedger(ledger_database)

    result = await ledger.append_evidence_batch([first, second])

    assert result.evidence_ids == [UUID(first.evidence_id), UUID(second.evidence_id)]
    stored = await ledger.get_evidence(str(investigation_id), first.evidence_id)
    assert stored is not None
    assert stored.payload == "first"
    assert stored.entity_ids == sorted({entity_a, entity_b}, key=str)
    assert stored.trust is TrustLevel.DETERMINISTIC


async def test_empty_append_is_a_no_op(ledger_database: Any) -> None:  # noqa: ANN401
    """Run test empty append is a no op."""
    ledger = EvidenceLedger(ledger_database)

    assert (await ledger.append_evidence_batch([])).evidence_ids == []


async def test_retry_is_idempotent_and_does_not_replace_original_record(
    ledger_database: Any,  # noqa: ANN401
) -> None:
    """Run test retry is idempotent and does not replace original record."""
    investigation_id, node_execution_id = await seed_investigation(ledger_database)
    entity_id = await seed_entity(ledger_database, investigation_id)
    original = make_evidence(
        investigation_id,
        node_execution_id,
        payload="original",
        entity_ids=[entity_id],
    )
    retry = original.model_copy(update={"payload": "changed", "entity_ids": []})
    ledger = EvidenceLedger(ledger_database)

    await ledger.append_evidence_batch([original])
    result = await ledger.append_evidence_batch([retry])

    assert result.evidence_ids == [UUID(original.evidence_id)]
    stored = await ledger.get_evidence(str(investigation_id), original.evidence_id)
    assert stored is not None
    assert stored.payload == "original"
    assert stored.entity_ids == [entity_id]


async def test_duplicate_ids_within_batch_raise_without_persisting_any_record(
    ledger_database: Any,  # noqa: ANN401
) -> None:
    """Run test duplicate ids within batch raise without persisting any record."""
    investigation_id, node_execution_id = await seed_investigation(ledger_database)
    duplicate_id = uuid4()
    first = make_evidence(investigation_id, node_execution_id, evidence_id=duplicate_id)
    second = make_evidence(
        investigation_id,
        node_execution_id,
        evidence_id=duplicate_id,
        payload="conflicting duplicate",
    )
    ledger = EvidenceLedger(ledger_database)

    with pytest.raises(ValueError, match="Duplicate evidence IDs"):
        await ledger.append_evidence_batch([first, second])

    assert await ledger.get_evidence(str(investigation_id), str(duplicate_id)) is None


async def test_invalid_batch_rolls_back_valid_records(ledger_database: Any) -> None:  # noqa: ANN401
    """Run test invalid batch rolls back valid records."""
    investigation_id, node_execution_id = await seed_investigation(ledger_database)
    valid = make_evidence(investigation_id, node_execution_id)
    invalid = make_evidence(
        investigation_id,
        node_execution_id,
        supersedes_evidence_id=uuid4(),
        supersession_reason="supports",
    )
    ledger = EvidenceLedger(ledger_database)

    with pytest.raises(ValueError, match="Supersession parent"):
        await ledger.append_evidence_batch([valid, invalid])

    assert await ledger.get_snapshot(str(investigation_id)) == []


async def test_supersession_replaces_snapshot_head_and_chain_is_oldest_to_newest(
    ledger_database: Any,  # noqa: ANN401
) -> None:
    """Run test supersession replaces snapshot head and chain is oldest to newest."""
    investigation_id, node_execution_id = await seed_investigation(ledger_database)
    root = make_evidence(
        investigation_id,
        node_execution_id,
        payload="root",
        observed_at=datetime(2026, 1, 2, tzinfo=UTC),
    )
    replacement = make_evidence(
        investigation_id,
        node_execution_id,
        payload="replacement",
        observed_at=datetime(2026, 1, 3, tzinfo=UTC),
        supersedes_evidence_id=UUID(root.evidence_id),
        supersession_reason="supersedes",
    )
    ledger = EvidenceLedger(ledger_database)

    await ledger.append_evidence_batch([root])
    await ledger.append_evidence_batch([replacement])

    snapshot = await ledger.get_snapshot(str(investigation_id))
    chain = await ledger.read_supersession_chain(str(investigation_id), replacement.evidence_id)
    assert [item.evidence_id for item in snapshot] == [replacement.evidence_id]  # ty: ignore[missing-attribute]
    assert [item.evidence_id for item in chain] == [root.evidence_id, replacement.evidence_id]


async def test_lookup_is_investigation_scoped_and_unscoped_snapshot_is_rejected(
    ledger_database: Any,  # noqa: ANN401
) -> None:
    """Run test lookup is investigation scoped and unscoped snapshot is rejected."""
    investigation_id, node_execution_id = await seed_investigation(ledger_database)
    other_investigation_id, _ = await seed_investigation(ledger_database)
    evidence = make_evidence(investigation_id, node_execution_id)
    ledger = EvidenceLedger(ledger_database)
    await ledger.append_evidence_batch([evidence])

    assert await ledger.get_evidence(str(other_investigation_id), evidence.evidence_id) is None
    with pytest.raises(ValueError, match="investigation"):  # noqa: SCT101
        await ledger.get_snapshot(None)  # ty: ignore[invalid-argument-type]


async def test_snapshots_and_entity_reads_have_deterministic_order(ledger_database: Any) -> None:  # noqa: ANN401
    """Run test snapshots and entity reads have deterministic order."""
    investigation_id, node_execution_id = await seed_investigation(ledger_database)
    entity_id = await seed_entity(ledger_database, investigation_id)
    timestamp = datetime(2026, 1, 2, tzinfo=UTC)
    later = make_evidence(
        investigation_id,
        node_execution_id,
        entity_ids=[entity_id],
        observed_at=datetime(2026, 1, 3, tzinfo=UTC),
    )
    tied_a = make_evidence(
        investigation_id, node_execution_id, entity_ids=[entity_id], observed_at=timestamp
    )
    tied_b = make_evidence(
        investigation_id, node_execution_id, entity_ids=[entity_id], observed_at=timestamp
    )
    ledger = EvidenceLedger(ledger_database)
    await ledger.append_evidence_batch([later, tied_b, tied_a])

    expected = sorted(
        [tied_a.evidence_id, tied_b.evidence_id, later.evidence_id],
        key=lambda item: (timestamp if item != later.evidence_id else later.observed_at, item),
    )
    assert [
        item.evidence_id  # ty: ignore[missing-attribute]
        for item in await ledger.get_snapshot(str(investigation_id))
    ] == expected
    assert [
        item.evidence_id
        for item in await ledger.read_entity_evidence(str(investigation_id), str(entity_id))
    ] == expected


async def test_missing_chain_and_entity_raise_or_return_empty(ledger_database: Any) -> None:  # noqa: ANN401
    """Run test missing chain and entity raise or return empty."""
    ledger = EvidenceLedger(ledger_database)

    with pytest.raises(ValueError, match="Evidence record not found"):
        await ledger.read_supersession_chain(str(uuid4()), str(uuid4()))
    assert await ledger.read_entity_evidence(str(uuid4()), str(uuid4())) == []  # noqa: SCT102
