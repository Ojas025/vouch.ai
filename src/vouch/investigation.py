from datetime import timedelta
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import case, func, type_coerce, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.types import Interval

from vouch.agents.models import SynthesisOutput
from vouch.db.models import Investigations
from vouch.ingestion import Channel
from vouch.lease import Lease
from vouch.logger import get_logger

logger = get_logger(__name__)


class ExecutionOutcome(StrEnum):
    COMPLETED = "completed"
    RETRY = "retry"
    DEAD = "dead"


class InvalidLease(Exception):
    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


class InvestigationOutput(BaseModel):
    synthesis: SynthesisOutput
    submission_id: UUID
    investigation_id: UUID
    channel: Channel
    status: ExecutionOutcome


async def complete_investigation(result: InvestigationOutput, lease: Lease, session_factory) -> ExecutionOutcome:
    """Persist investigation outcome."""
    now = func.clock_timestamp()

    try:
        async with session_factory() as session:
            async with session.begin():
                # validate lease
                stmt = (
                    update(Investigations)
                    .where(
                        Investigations.status == "processing",
                        Investigations.investigation_id == lease.investigation_id,
                        Investigations.lease_owner == lease.owner,
                        Investigations.fencing_token == lease.fencing_token,
                        Investigations.lease_expires_at > now
                    )
                    .values(
                        status = "completed",
                        completed_at = now,
                        lease_owner = None,
                        lease_expires_at = None,
                        lease_renewed_at = None,
                        result = result.model_dump(mode="json"),
                        last_error = None,
                        not_before = None
                    ).returning(Investigations.status)
                )

                updated_status = (await session.execute(stmt)).scalar_one_or_none()

                if updated_status is None:
                    raise InvalidLease("Lease expired, lost, or no longer valid")

        return ExecutionOutcome.COMPLETED

    except InvalidLease:
        logger.warning(
            "Investigation lease lost",
            extra={"event": "investigation.lease_lost", "component": "investigation", "investigation_id": str(lease.investigation_id), "outcome": "failure"},
        )
        raise

    except SQLAlchemyError:
        logger.exception("Investigation result persistence failed", extra={"event": "investigation.result_persist_failed", "component": "investigation", "outcome": "failure"})
        raise


async def handle_failure(error: str, lease: Lease, retry_delay: float, session_factory) -> ExecutionOutcome:
    """Persist investigation failure"""
    now = func.clock_timestamp()

    assert retry_delay > 0, "retry-delay must not be negative"
    retry_at = now + type_coerce(timedelta(seconds=retry_delay), type_=Interval())

    try:
        async with session_factory() as session:
            async with session.begin():
                stmt = (
                    update(Investigations)
                    .where(
                        Investigations.status == "processing",
                        Investigations.investigation_id == lease.investigation_id,
                        Investigations.lease_owner == lease.owner,
                        Investigations.fencing_token == lease.fencing_token,
                        Investigations.lease_expires_at > now
                    )
                    .values(
                        status = case(
                            (Investigations.attempts < Investigations.max_attempts, "retry"),
                            else_="dead"
                        ),
                        not_before = case(
                            (
                                Investigations.attempts < Investigations.max_attempts,
                                retry_at
                            ),
                            else_=None
                        ),
                        lease_owner = None,
                        lease_expires_at = None,
                        lease_renewed_at = None,
                        result = None,
                        last_error = error,
                    ).returning(Investigations.status)
                )

                updated_status = (await session.execute(stmt)).scalar_one_or_none()

                if updated_status is None:
                    raise InvalidLease("Lease expired, lost, or no longer valid")

        return ExecutionOutcome(updated_status)

    except InvalidLease:
        logger.warning(
            "Investigation lease lost: %s",
            lease.investigation_id
        )
        raise

    except SQLAlchemyError:
        logger.exception("Investigation failure persistence failed", extra={"event": "investigation.failure_persist_failed", "component": "investigation", "outcome": "failure"})
        raise
