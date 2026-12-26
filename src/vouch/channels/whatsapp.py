"""Provide the whatsapp module."""

import httpx

from vouch.channels.adapter import ChannelAdapter
from vouch.config import settings


class WhatsAppAdapter(ChannelAdapter):
    """Represent WhatsAppAdapter."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        """Initialize the   init   instance."""
        self.client = client

    async def send_message(self, recipient: str, message: str) -> str:
        """Implement the send message operation."""
        url = (
            f"https://graph.facebook.com/"
            f"{settings.whatsapp_graph_api_version}/"
            f"{settings.whatsapp_phone_number_id}/messages"
        )

        response = await self.client.post(
            url,
            headers={
                "Authorization": f"Bearer {settings.whatsapp_access_token}",
            },
            json={
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                "to": recipient,
                "type": "text",
                "text": {"body": message},
            },
        )
        response.raise_for_status()
        return response.json()  # noqa: SCT103  # ty: ignore[unsound-return]
