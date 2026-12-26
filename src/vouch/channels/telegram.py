"""Provide the telegram module."""

import httpx

from vouch.channels.adapter import ChannelAdapter
from vouch.config import settings


class TelegramAdapter(ChannelAdapter):
    """Represent TelegramAdapter."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        """Initialize the   init   instance."""
        self.client = client

    async def send_message(self, recipient: str, message: str) -> str:
        """Implement the send message operation."""
        url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"

        response = await self.client.post(
            url,
            json={
                "chat_id": recipient,
                "text": message,
            },
        )
        response.raise_for_status()
        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(f"Telegram sendMessage failed: {result}")

        return result["result"]  # ty: ignore[unsound-return]
