from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from vouch.db.models import Ledger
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

        data = [Evidence.model_dump(e) for e in evidence_batch]
        supersession_ids = [e.supersedes_evidence_id for e in evidence_batch if e.supersedes_evidence_id is not None]

        incoming_ids = set(e.evidence_id for e in evidence_batch)

        if len(incoming_ids) != len(evidence_batch):
            raise ValueError("Duplicate evidence IDs in batch.")

        # - Atomic batch transaction.
        async with self.session_factory() as session:
            async with session.begin():

                if len(supersession_ids) > 0:
                    existing_supersession_ids = (await session.execute(
                        select(Ledger.evidence_id).where(Ledger.evidence_id.in_(supersession_ids))
                    )).scalars().all()

                    missing_ids = set(supersession_ids) - set(existing_supersession_ids)
                    if missing_ids:
                        raise ValueError(f"Supersedes evidence IDs not found in ledger: {missing_ids}")

                stmt = (
                    insert(Ledger).values(data).on_conflict_do_nothing(
                        index_elements=["evidence_id"],
                    ).returning(Ledger.evidence_id)
                )

                result = await session.execute(stmt)
                ids = result.scalars().all()

        return AppendResult(evidence_ids=list(ids))

    async def get_snapshot(self) -> list[Evidence]:
        """Get the current snapshot of the ledger."""
        #   - Include evidence not superseded by another evidence record.
        #   - Exclude superseded evidence from active evidence IDs.
        #   - Include referenced entity IDs deterministically.
        #   - Produce stable snapshot ID from investigation, active evidence IDs, and policy version.
        #   - Same database state produces same snapshot.
        #   - Historical evidence remains readable through get_evidence.

        async with self.session_factory() as session:
            async with session.begin():

                result = await session.scalars(
                    select(Ledger.evidence_id).distinct()
                )

                unique_ids = set(result.all())

                superseeded_ids = (
                    await session.scalars(
                        select(Ledger.supersedes_evidence_id).where(
                            Ledger.supersedes_evidence_id.isnot(None)
                        )
                    )
                ).all()

                active_ids = unique_ids - set(superseeded_ids)

                result = (
                    await session.scalars(
                        select(Ledger).where(
                            Ledger.evidence_id.in_(active_ids)
                        )
                    )
                ).all()

        return [Evidence.model_validate(e) for e in result]

    async def get_evidence(self, investigation_id: str, evidence_id: str) -> Evidence | None:
        """Get a specific evidence record by ID."""
        #   - Returns requested evidence only for requested investigation.
        #   - Preserves requested ID order.
        #   - Missing IDs raise explicit domain error; never silently omit.
        #   - Returned provenance/trust fields round-trip exactly.
        #   - No mutation or trust recomputation.

        async with self.session_factory() as session:
            async with session.begin():

                result = await session.scalar(
                    select(Ledger).where(
                        Ledger.evidence_id == evidence_id,
                        Ledger.investigation_id == investigation_id
                    )
                )

                if result is None:
                    logger.warning("Evidence not found in ledger", extra={"event": "ledger.evidence_not_found", "component": "ledger", "evidence_id": str(evidence_id), "outcome": "not_found"})

        return Evidence.model_validate(result) if result else None

    async def read_supersession_chain(self, evidence_id: str) -> list[Evidence]:
        """Read the chain of evidence supersessions starting from a given evidence ID."""
        #   - Returns complete chain oldest → newest.
        #   - Single unsuperseded evidence returns a one-item chain.
        #   - Missing evidence raises explicit domain error.
        #   - Cross-investigation links rejected.
        #   - Cycles cannot be returned or stored.
        #   - Original rows remain unchanged.

        async with self.session_factory() as session:
            async with session.begin():

                chain = (
                    select(Ledger).where(
                        Ledger.evidence_id == evidence_id
                    ).cte("evidence_chain", recursive=True)
                )

                parent_query = (
                    select(Ledger.supersedes_evidence_id.label("evidence_id")).join(
                        chain, Ledger.evidence_id == chain.c.evidence_id
                    ).where(
                        Ledger.supersedes_evidence_id.isnot(None)
                    )
                )

                child_query = (
                    select(Ledger).join(
                        chain, Ledger.supersedes_evidence_id == chain.c.evidence_id
                    )
                )

                chain = chain.union(parent_query, child_query)

                result = (
                    await session.scalars(
                        select(Ledger).where(
                            Ledger.evidence_id.in_(
                                select(chain.c.evidence_id)
                            )
                        )
                    )
                ).all()

        return [Evidence.model_validate(e) for e in result]

    async def read_entity_evidence(self, entity_id: str) -> list[Evidence]:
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
                        select(Ledger).where(
                            Ledger.evidence_entities.any(
                                Ledger.evidence_entities.entity_id == entity_id
                            )
                        ).order_by(Ledger.observed_at, Ledger.evidence_id)
                    )
                ).all()

        return [Evidence.model_validate(e) for e in result if e is not None]
