from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from vouch.ledger.models import Evidence, LedgerItemSnapshot

class AppendResult(BaseModel):
    evidence_ids: list[str]

class EvidenceLedger:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]):
        self.session_factory = session_factory

    def append_evidence_batch(self, evidence_batch: list[Evidence]) -> AppendResult:
        ...

    def read_latest_evidence(self):
        ...

    def read_supersession_chain(self, evidence_id: str) -> list[Evidence]:
        ...

    def read_entity_evidence(self, entity_ref: str) -> list[Evidence]:
        ...
