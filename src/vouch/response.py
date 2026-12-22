from uuid import UUID
import httpx

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from vouch.config import settings
from vouch.db.models import Submission
from vouch.ingestion import Channel

async def send_telegram_response(sender_id: str, msg: str):
    """Send a response message to the user via Telegram."""

    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"

    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            url,
            json={
                "chat_id": sender_id,
                "text": msg,
            },
        )
        response.raise_for_status()
        result = response.json()

    if not result.get("ok"):
        raise RuntimeError(f"Telegram sendMessage failed: {result}")

    return result["result"]

async def send_whatsapp_response(sender_number: str, msg: str):
    """Send a response message to the user via WhatsApp."""

    url = (
        f"https://graph.facebook.com/"
        f"{settings.whatsapp_graph_api_version}/"
        f"{settings.whatsapp_phone_number_id}/messages"
    )

    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(
            url,
            headers={
                "Authorization": f"Bearer {settings.whatsapp_access_token}",
            },
            json={
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": sender_number,
                "type": "text",
                "text": {"body": msg},
            },
        )
        response.raise_for_status()
        result = response.json()

    return result

async def send_response_message(session_factory: async_sessionmaker[AsyncSession], submission_id: UUID, msg: str, channel: Channel):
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

            if channel != Channel.WEB and not recipient_id:
                raise ValueError(f"Submission {submission_id} has no response recipient")

    match channel:
        case Channel.TELEGRAM:
            await send_telegram_response(recipient_id, msg)
        case Channel.WHATSAPP:
            await send_whatsapp_response(recipient_id, msg)
        case Channel.WEB:
            # web results are polled by the client; nothing to deliver
            pass

    # persist only after a successful send so failed sends stay retryable
    async with session_factory() as session:
        async with session.begin():
            await session.execute(
                update(Submission)
                .where(Submission.id == submission_id)
                .values(status="responded")
            )
