"""Provide the rate limit module."""

import time
from threading import Lock


class RateLimiter:
    """Limit tool calls with a token-bucket algorithm.

    Usage:
        limiter = RateLimiter(30, 0.5)
        if limiter.allow():
            ...
    """

    def __init__(self, max_tokens: int, refill_rate: float) -> None:
        """Initialize the   init   instance."""
        self.max_tokens = max_tokens
        self.tokens = max_tokens
        self.refill_rate = refill_rate
        self.last_refill = time.monotonic()
        self.lock = Lock()

    def allow(self) -> bool:
        """Implement the allow operation."""
        with self.lock:
            now = time.monotonic()
            elapsed = now - self.last_refill

            self.tokens = min(self.max_tokens, self.tokens + elapsed * self.refill_rate)
            self.last_refill = now

            if self.tokens >= 1:
                self.tokens -= 1
                return True
            return False  # noqa: SCT102
