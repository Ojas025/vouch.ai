from uuid import UUID, uuid4

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from vouch.db.models import EvidenceEntities, EvidenceRelationships, Ledger
from vouch.ledger.models import Evidence
from vouch.logger import get_logger

logger = get_logger(__name__)

class AppendResult(BaseModel):
    evidence_ids: list[UUID]

class EvidenceLedger:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self.session_factory = session_factory

    async def append_evidence_batch(self, evidence_batch: list[Evidence]) -> AppendResult:
        """Append a batch of evidence to the ledger."""
        # - IDs returned in input order.
        # - Duplicate replay returns existing IDs without duplicate rows. (on conflict, do nothing)
        # - Unknown parents rejected. (validate supersedes id)
        # - Cross-investigation references rejected. (match investigation_id)
        # - Entity links inserted transactionally.
        # - One invalid record rolls back entire batch.

        if not evidence_batch:
            return AppendResult(evidence_ids=[])

        evidence_ids = [UUID(str(evidence.evidence_id)) for evidence in evidence_batch]
        data = [
            {
                "evidence_id": evidence_id,
                "investigation_id": evidence.investigation_id,
                "payload": evidence.payload,
                "trust": evidence.trust.value,
                "tool_call_id": evidence.tool_call_id,
                "node_execution_id": evidence.node_execution_id,
                "task_id": evidence.task_id,
                "observed_at": evidence.observed_at,
            }
            for evidence, evidence_id in zip(evidence_batch, evidence_ids, strict=True)
        ]
        supersession_ids = [
            evidence.supersedes_evidence_id
            for evidence in evidence_batch
            if evidence.supersedes_evidence_id is not None
        ]

        incoming_ids = set(evidence_ids)

        if len(incoming_ids) != len(evidence_batch):
            raise ValueError("Duplicate evidence IDs in batch.")

        # - Atomic batch transaction.
        async with self.session_factory() as session:
            async with session.begin():

                if len(supersession_ids) > 0:
                    parent_rows = (
                        await session.execute(
                            select(Ledger.evidence_id, Ledger.investigation_id).where(
                                Ledger.evidence_id.in_(supersession_ids)
                            )
                        )
                    ).all()
                    parents = {evidence_id: investigation_id for evidence_id, investigation_id in parent_rows}
                    for evidence in evidence_batch:
                        parent_id = evidence.supersedes_evidence_id
                        if parent_id is None:
                            continue
                        if parents.get(parent_id) != evidence.investigation_id:
                            raise ValueError("Supersession parent is missing or belongs to another investigation.")

                stmt = (
                    insert(Ledger).values(data).on_conflict_do_nothing(
                        index_elements=["evidence_id"],
                    ).returning(Ledger.evidence_id)
                )

                await session.execute(stmt)

                entity_links = [
                    {
                        "investigation_id": evidence.investigation_id,
                        "evidence_id": evidence_id,
                        "entity_id": entity_id,
                    }
                    for evidence, evidence_id in zip(evidence_batch, evidence_ids, strict=True)
                    for entity_id in evidence.entity_ids
                ]
                if entity_links:
                    await session.execute(
                        insert(EvidenceEntities).values(entity_links).on_conflict_do_nothing()
                    )

                relationships = [
                    {
                        "relationship_id": uuid4(),
                        "investigation_id": evidence.investigation_id,
                        "source_evidence_id": evidence_id,
                        "target_evidence_id": evidence.supersedes_evidence_id,
                        "relationship_type": "supersedes",
                    }
                    for evidence, evidence_id in zip(evidence_batch, evidence_ids, strict=True)
                    if evidence.supersedes_evidence_id is not None
                ]
                if relationships:
                    await session.execute(
                        insert(EvidenceRelationships).values(relationships).on_conflict_do_nothing()
                    )

        return AppendResult(evidence_ids=evidence_ids)

    async def get_snapshot(self, investigation_id: str) -> list[Evidence]:
        """Get the current snapshot of the ledger."""
        #   - Include evidence not superseded by another evidence record.
        #   - Exclude superseded evidence from active evidence IDs.
        #   - Include referenced entity IDs deterministically.
        #   - Produce stable snapshot ID from investigation, active evidence IDs, and policy version.
        #   - Same database state produces same snapshot.
        #   - Historical evidence remains readable through get_evidence.

        if investigation_id is None:
            raise ValueError("investigation_id is required")

        async with self.session_factory() as session:
            async with session.begin():

                superseded_ids = (
                    await session.scalars(
                        select(EvidenceRelationships.target_evidence_id).where(
                            EvidenceRelationships.investigation_id == UUID(str(investigation_id)),
                            EvidenceRelationships.relationship_type == "supersedes",
                        )
                    )
                ).all()

                rows = (
                    await session.scalars(
                        select(Ledger)
                        .where(
                            Ledger.investigation_id == UUID(str(investigation_id)),
                            ~Ledger.evidence_id.in_(superseded_ids),
                        )
                        .order_by(Ledger.observed_at, Ledger.evidence_id)
                    )
                ).all()
                entity_rows = (
                    await session.execute(
                        select(EvidenceEntities.evidence_id, EvidenceEntities.entity_id).where(
                            EvidenceEntities.investigation_id == UUID(str(investigation_id)),
                            EvidenceEntities.evidence_id.in_([row.evidence_id for row in rows]),
                        )
                    )
                ).all()

        entity_ids = {}
        for evidence_id, entity_id in entity_rows:
            entity_ids.setdefault(evidence_id, []).append(entity_id)
        for values in entity_ids.values():
            values.sort(key=str)
        return [
            Evidence(
                evidence_id=str(row.evidence_id),
                investigation_id=row.investigation_id,
                node_execution_id=row.node_execution_id,
                task_id=row.task_id,
                tool_call_id=row.tool_call_id,
                entity_ids=entity_ids.get(row.evidence_id, []),
                payload=row.payload,
                trust=row.trust,
                observed_at=row.observed_at,
            )
            for row in rows
        ]

    async def get_evidence(self, investigation_id: str, evidence_id: str) -> Evidence | None:
        """Get a specific evidence record by ID."""
        #   - Returns requested evidence only for requested investigation.
        #   - Preserves requested ID order.
        #   - Missing IDs raise explicit domain error; never silently omit.
        #   - Returned provenance/trust fields round-trip exactly.
        #   - No mutation or trust recomputation.

        if investigation_id is None:
            raise ValueError("investigation_id is required")

        async with self.session_factory() as session:
            async with session.begin():

                row = await session.scalar(
                    select(Ledger).where(
                        Ledger.evidence_id == evidence_id,
                        Ledger.investigation_id == UUID(str(investigation_id))
                    )
                )

                if row is None:
                    logger.warning("Evidence not found in ledger", extra={"event": "ledger.evidence_not_found", "component": "ledger", "evidence_id": str(evidence_id), "outcome": "not_found"})
                    return None

                entity_ids = (
                    await session.scalars(
                        select(EvidenceEntities.entity_id).where(
                            EvidenceEntities.investigation_id == row.investigation_id,
                            EvidenceEntities.evidence_id == row.evidence_id,
                        )
                    )
                ).all()

        return Evidence(
            evidence_id=str(row.evidence_id),
            investigation_id=row.investigation_id,
            node_execution_id=row.node_execution_id,
            task_id=row.task_id,
            tool_call_id=row.tool_call_id,
            entity_ids=sorted(entity_ids, key=str),
            payload=row.payload,
            trust=row.trust,
            observed_at=row.observed_at,
        )

    async def read_supersession_chain(self, investigation_id: str, evidence_id: str) -> list[Evidence]:
        """Read the chain of evidence supersessions starting from a given evidence ID."""
        #   - Returns complete chain oldest → newest.
        #   - Single unsuperseded evidence returns a one-item chain.
        #   - Missing evidence raises explicit domain error.
        #   - Cross-investigation links rejected.
        #   - Cycles cannot be returned or stored.
        #   - Original rows remain unchanged.

        if investigation_id is None:
            raise ValueError("investigation_id is required")

        async with self.session_factory() as session:
            async with session.begin():

                current = await session.scalar(
                    select(Ledger).where(
                        Ledger.evidence_id == evidence_id,
                        Ledger.investigation_id == UUID(str(investigation_id)),
                    )
                )
                if current is None:
                    raise ValueError("Evidence record not found")

                start = current
                older = []
                seen = {current.evidence_id}
                while True:
                    relationship = await session.scalar(
                        select(EvidenceRelationships).where(
                            EvidenceRelationships.investigation_id == current.investigation_id,
                            EvidenceRelationships.source_evidence_id == current.evidence_id,
                            EvidenceRelationships.relationship_type == "supersedes",
                        )
                    )
                    if relationship is None:
                        break
                    parent = await session.scalar(
                        select(Ledger).where(
                            Ledger.evidence_id == relationship.target_evidence_id,
                            Ledger.investigation_id == current.investigation_id,
                        )
                    )
                    if parent is None or parent.evidence_id in seen:
                        raise ValueError("Invalid supersession chain")
                    seen.add(parent.evidence_id)
                    older.append(parent)
                    current = parent

                newer = []
                current = start
                while True:
                    relationship = await session.scalar(
                        select(EvidenceRelationships).where(
                            EvidenceRelationships.investigation_id == current.investigation_id,
                            EvidenceRelationships.target_evidence_id == current.evidence_id,
                            EvidenceRelationships.relationship_type == "supersedes",
                        )
                    )
                    if relationship is None:
                        break
                    child = await session.scalar(
                        select(Ledger).where(
                            Ledger.evidence_id == relationship.source_evidence_id,
                            Ledger.investigation_id == current.investigation_id,
                        )
                    )
                    if child is None or child.evidence_id in seen:
                        raise ValueError("Invalid supersession chain")
                    seen.add(child.evidence_id)
                    newer.append(child)
                    current = child

                rows = list(reversed(older)) + [start] + newer
                entity_rows = (
                    await session.execute(
                        select(EvidenceEntities.evidence_id, EvidenceEntities.entity_id).where(
                            EvidenceEntities.investigation_id == UUID(str(investigation_id)),
                            EvidenceEntities.evidence_id.in_([row.evidence_id for row in rows]),
                        )
                    )
                ).all()

        entity_ids = {}
        for row_evidence_id, entity_id in entity_rows:
            entity_ids.setdefault(row_evidence_id, []).append(entity_id)
        for values in entity_ids.values():
            values.sort(key=str)
        return [
            Evidence(
                evidence_id=str(row.evidence_id),
                investigation_id=row.investigation_id,
                node_execution_id=row.node_execution_id,
                task_id=row.task_id,
                tool_call_id=row.tool_call_id,
                entity_ids=entity_ids.get(row.evidence_id, []),
                payload=row.payload,
                trust=row.trust,
                observed_at=row.observed_at,
            )
            for row in rows
        ]

    async def read_entity_evidence(self, investigation_id: str, entity_id: str) -> list[Evidence]:
        """Read all evidence associated with a given entity reference."""
        #   - Uses evidence_entities relation.
        #   - Returns all immutable evidence linked to entity.
        #   - Deterministic ordering: observed_at, then evidence_id.
        #   - Investigation isolation enforced.
        #   - Includes superseded evidence; get_snapshot decides active visibility.
        #   - Unknown entity returns empty list.

        if investigation_id is None:
            raise ValueError("investigation_id is required")

        async with self.session_factory() as session:
            async with session.begin():

                result = (
                    await session.scalars(
                        select(Ledger)
                        .join(
                            EvidenceEntities,
                            EvidenceEntities.evidence_id == Ledger.evidence_id,
                        )
                        .where(
                            EvidenceEntities.investigation_id == UUID(str(investigation_id)),
                            EvidenceEntities.entity_id == UUID(str(entity_id)),
                            Ledger.investigation_id == UUID(str(investigation_id)),
                        )
                        .order_by(Ledger.observed_at, Ledger.evidence_id)
                    )
                ).all()
                entity_rows = (
                    await session.execute(
                        select(EvidenceEntities.evidence_id, EvidenceEntities.entity_id).where(
                            EvidenceEntities.investigation_id == UUID(str(investigation_id)),
                            EvidenceEntities.evidence_id.in_([row.evidence_id for row in result]),
                        )
                    )
                ).all()

        entity_ids = {}
        for row_evidence_id, linked_entity_id in entity_rows:
            entity_ids.setdefault(row_evidence_id, []).append(linked_entity_id)
        for values in entity_ids.values():
            values.sort(key=str)
        return [
            Evidence(
                evidence_id=str(row.evidence_id),
                investigation_id=row.investigation_id,
                node_execution_id=row.node_execution_id,
                task_id=row.task_id,
                tool_call_id=row.tool_call_id,
                entity_ids=entity_ids.get(row.evidence_id, []),
                payload=row.payload,
                trust=row.trust,
                observed_at=row.observed_at,
            )
            for row in result
            if row is not None
        ]
