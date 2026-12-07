"""Time source.

Everything that needs "now" goes through a Clock so tests can freeze time
instead of monkey-patching datetime.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Iterator


class Clock:
    """Real wall clock."""

    def now(self) -> datetime:
        return datetime.now()

    def today(self) -> date:
        return self.now().date()

    def days(self, n: int) -> Iterator[date]:
        """Yield the n days ending today (oldest first)."""
        end = self.today()
        for offset in range(n - 1, -1, -1):
            yield end - timedelta(days=offset)


class FixedClock(Clock):
    """A clock pinned to one instant; ``advance`` moves it forward."""

    def __init__(self, now: datetime):
        self._now = now

    def now(self) -> datetime:
        return self._now

    def advance(self, **kwargs: float) -> datetime:
        self._now = self._now + timedelta(**kwargs)
        return self._now

    def set(self, now: datetime) -> datetime:
        self._now = now
        return self._now
