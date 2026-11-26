"""Measured AC delivery over the current and recently elapsed dispatch intervals."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta


class EssDelivery:
    """Retain observed power across plan IDs and integrate it on the plan's interval grid."""

    def __init__(self) -> None:
        self.at: datetime | None = None
        self.power_kw: float | None = None
        self.samples: deque[tuple[datetime, datetime, float | None]] = deque()

    def observe(self, at: datetime, power_kw: float | None, max_gap_seconds: float) -> None:
        if self.at is not None and at < self.at:
            return
        if self.at is not None and self.at < at:
            known = (at - self.at).total_seconds() <= max_gap_seconds
            self.samples.append((self.at, at, self.power_kw if known else None))
        self.at, self.power_kw = at, power_kw
        oldest = at - timedelta(minutes=5)
        while self.samples and self.samples[0][1] <= oldest:
            self.samples.popleft()

    def available(self, start: datetime, end: datetime, adopted: datetime, at: datetime, kw: float) -> float:
        """Return AC kWh still authorized in this direction, with a fail-closed partial prefix."""
        if not start <= adopted <= at < end or abs(kw) < 1e-8:
            return 0.
        # A replan grants only its future slice. Measured use in any common
        # part of the calculation interval still reduces its original ceiling.
        remaining_slice = abs(kw) * (end - adopted).total_seconds() / 3600
        allowance = abs(kw) * (end - start).total_seconds() / 3600
        cursor = start
        for left, right, measured in self.samples:
            if right <= start:
                continue
            if left > cursor or measured is None:
                return 0.
            used_kw = max(0., measured if kw > 0 else -measured)
            right = min(right, at)
            allowance -= used_kw * (right - max(left, cursor)).total_seconds() / 3600
            remaining_slice -= used_kw * max(0., (right - max(left, adopted)).total_seconds()) / 3600
            cursor = right
            if cursor >= at:
                break
        return max(0., min(remaining_slice, allowance)) if cursor >= at else 0.
