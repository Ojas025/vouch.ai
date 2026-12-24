from uuid import UUID

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from vouch.channels.adapter import ChannelAdapter
from vouch.db.models import Submission

async def send_response_message(session_factory: async_sessionmaker[AsyncSession], submission_id: UUID, msg: str, adapter: ChannelAdapter):
    """Respond to the user with the result of the investigation."""

    # Retrieve recipient_id
    async with session_factory() as session:
        async with session.begin():
            submission = await session.get(Submission, submission_id)

            if not submission:
                raise ValueError(f"Submission {submission_id} not found")

            # redelivered after a successful send; skip the provider call
            if submission.status == "responded":
                return

            recipient_id = submission.recipient_id

            if not recipient_id:
                raise ValueError(f"Submission {submission_id} has no response recipient")

    # Send the message via the appropriate chsannel adapter
    await adapter.send_message(recipient_id, msg)

    # persist only after a successful send so failed sends stay retryable
    async with session_factory() as session:
        async with session.begin():
            await session.execute(
                update(Submission)
                .where(Submission.id == submission_id)
                .values(status="responded")
            )
