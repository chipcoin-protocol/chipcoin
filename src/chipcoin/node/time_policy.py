"""Temporary wall-clock admission policy for future-dated chain data.

This does not replace the existing previous-block timestamp consensus rule.
"""

from __future__ import annotations

import time

from ..consensus.validation import ValidationError


MAX_FUTURE_BLOCK_SECONDS = 2 * 60 * 60


class FutureTimestampError(ValidationError):
    """The object can be reconsidered once wall time reaches retry_after."""

    def __init__(self, timestamp: int, now: int) -> None:
        self.timestamp = timestamp
        self.retry_after = timestamp - MAX_FUTURE_BLOCK_SECONDS
        super().__init__(f"timestamp {timestamp} is temporarily too far in the future")


def require_admissible_timestamp(timestamp: int, *, now: int | None = None) -> None:
    """Reject only future timestamps beyond the bounded admission window."""

    current = int(time.time()) if now is None else now
    if timestamp > current + MAX_FUTURE_BLOCK_SECONDS:
        raise FutureTimestampError(timestamp, current)
