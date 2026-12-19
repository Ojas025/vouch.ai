from uuid import UUID, uuid4
from datetime import datetime

from pydantic import BaseModel
from sqlalchemy import and_, case, func, literal, or_, select
from sqlalchemy.dialects.postgresql import array, insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from vouch.agents.models import EntityIdRef, TrustLevel
from vouch.db.models import EvidenceEntities, EvidenceRelationships, Ledger
from vouch.ledger.models import Evidence, LedgerItemSnapshot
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

    async def get_snapshot(self, investigation_id: str) -> LedgerItemSnapshot:
        """Get the current snapshot of the ledger."""
        #   - Include evidence not superseded by another evidence record.
        #   - Exclude superseded evidence from active evidence IDs.
        #   - Include referenced entity IDs deterministically.
        #   - Produce stable snapshot ID from investigation, active evidence IDs, and policy version.
        #   - Same database state produces same snapshot.
        #   - Historical evidence remains readable through get_evidence.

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

        return LedgerItemSnapshot(
            investigation_id=investigation_id,
            evidence_ids=[
                Evidence(
                    evidence_id=str(row.evidence_id),
                    investigation_id=row.investigation_id,
                    node_execution_id=row.node_execution_id,
                    task_id=row.task_id,
                    tool_call_id=row.tool_call_id,
                    entity_ids=entity_ids.get(row.evidence_id, []),
                    payload=row.payload,
                    trust=TrustLevel(row.trust),
                    observed_at=row.observed_at,
                )
                for row in rows
            ],
            entities=[
                EntityIdRef(entity_id=UUID(str(entity_id)))
                for entity_id in sorted({entity_id for _, entity_id in entity_rows}, key=str)
            ],
            created_at=datetime.utcnow(),
        )

    async def get_evidence(self, investigation_id: str, evidence_id: str) -> Evidence | None:
        """Get a specific evidence record by ID."""
        #   - Returns requested evidence only for requested investigation.
        #   - Preserves requested ID order.
        #   - Missing IDs raise explicit domain error; never silently omit.
        #   - Returned provenance/trust fields round-trip exactly.
        #   - No mutation or trust recomputation.

        async with self.session_factory() as session:
            async with session.begin():

                row = await session.scalar(
                    select(Ledger).where(
                        Ledger.evidence_id == evidence_id,
                        Ledger.investigation_id == UUID(investigation_id)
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
            trust=TrustLevel(row.trust),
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

        target_investigation_id = UUID(str(investigation_id))
        target_evidence_id = UUID(str(evidence_id))

        anchor = select(
            Ledger.evidence_id.label("evidence_id"),
            literal(0).label("depth"),
            literal(0).label("direction"),
            array([Ledger.evidence_id]).label("path"),
            literal(False).label("is_cycle"),
        ).where(
            Ledger.evidence_id == target_evidence_id,
            Ledger.investigation_id == target_investigation_id,
        )

        chain = anchor.cte("evidence_chain", recursive=True)

        is_backward = and_(
            chain.c.direction <= 0,
            EvidenceRelationships.source_evidence_id == chain.c.evidence_id,
        )
        next_evidence_id = case(
            (is_backward, EvidenceRelationships.target_evidence_id),
            else_=EvidenceRelationships.source_evidence_id,
        )
        next_depth = case(
            (is_backward, chain.c.depth - 1),
            else_=chain.c.depth + 1,
        )
        next_direction = case(
            (is_backward, -1),
            else_=1,
        )

        step = (
            select(
                next_evidence_id.label("evidence_id"),
                next_depth.label("depth"),
                next_direction.label("direction"),
                (chain.c.path + array([next_evidence_id])).label("path"),
                (next_evidence_id == func.any_(chain.c.path)).label("is_cycle"),
            )
            .select_from(chain)
            .join(
                EvidenceRelationships,
                or_(
                    and_(
                        chain.c.direction <= 0,
                        EvidenceRelationships.source_evidence_id == chain.c.evidence_id,
                    ),
                    and_(
                        chain.c.direction >= 0,
                        EvidenceRelationships.target_evidence_id == chain.c.evidence_id,
                    ),
                ),
            )
            .where(
                chain.c.is_cycle.is_(False),
                EvidenceRelationships.investigation_id == target_investigation_id,
                EvidenceRelationships.relationship_type == "supersedes",
            )
        )

        chain = chain.union_all(step)

        stmt = (
            select(
                Ledger,
                chain.c.is_cycle,
                func.array_agg(EvidenceEntities.entity_id)
                .filter(EvidenceEntities.entity_id.is_not(None))
                .label("entity_ids"),
            )
            .select_from(chain)
            .outerjoin(
                Ledger,
                and_(
                    Ledger.evidence_id == chain.c.evidence_id,
                    Ledger.investigation_id == target_investigation_id,
                ),
            )
            .outerjoin(
                EvidenceEntities,
                and_(
                    EvidenceEntities.evidence_id == Ledger.evidence_id,
                    EvidenceEntities.investigation_id == target_investigation_id,
                ),
            )
            .group_by(Ledger.evidence_id, chain.c.depth, chain.c.is_cycle)
            .order_by(chain.c.depth.asc())
        )

        async with self.session_factory() as session:
            async with session.begin():
                rows = (await session.execute(stmt)).all()

        if not rows:
            raise ValueError("Evidence record not found")

        if any(is_cycle or row is None for row, is_cycle, _ in rows):
            raise ValueError("Invalid supersession chain")

        return [
            Evidence(
                evidence_id=str(row.evidence_id),
                investigation_id=row.investigation_id,
                node_execution_id=row.node_execution_id,
                task_id=row.task_id,
                tool_call_id=row.tool_call_id,
                entity_ids=sorted(entity_ids or [], key=str),
                payload=row.payload,
                trust=TrustLevel(row.trust),
                observed_at=row.observed_at,
            )
            for row, _, entity_ids in rows
        ]

    async def read_entity_evidence(self, investigation_id: str, entity_id: str) -> list[Evidence]:
        """Read all evidence associated with a given entity reference."""
        #   - Uses evidence_entities relation.
        #   - Returns all immutable evidence linked to entity.
        #   - Deterministic ordering: observed_at, then evidence_id.
        #   - Investigation isolation enforced.
        #   - Includes superseded evidence; get_snapshot decides active visibility.
        #   - Unknown entity returns empty list.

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
                trust=TrustLevel(row.trust),
                observed_at=row.observed_at,
            )
            for row in result
            if row is not None
        ]
