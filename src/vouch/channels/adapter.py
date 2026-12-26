"""Provide the adapter module."""

from typing import Protocol


class ChannelAdapter(Protocol):
    """Represent ChannelAdapter."""

    async def send_message(self, recipient: str, message: str) -> str:
        """Send a message to the recipient via the channel.

        Args:
            recipient (str): The recipient's identifier (e.g., phone number, user ID).
            message (str): The message content to be sent.

        Returns:
            str: A unique identifier for the sent message.
        """
        ...
