"""Persist the measured origin of an ESS reserve recovery window."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any


class EssReserve:
    """Open a refill window only after measured discharge follows a peak request."""

    def __init__(self, used_at: datetime | None = None) -> None:
        self.used_at = used_at
        self.pending_until: datetime | None = None

    def requested(self, at: datetime, watchdog_seconds: float) -> None:
        self.pending_until = at + timedelta(seconds=watchdog_seconds)

    def observe(
        self, at: datetime, stock_kwh: float, automatic_kwh: float, battery_output_kw: float,
    ) -> None:
        if stock_kwh >= automatic_kwh:
            self.used_at = None
        elif (self.used_at is None and battery_output_kw > .01
              and self.pending_until is not None and at <= self.pending_until):
            self.used_at = at

    def snapshot(self, at: datetime, stock_kwh: float, automatic_kwh: float) -> dict[str, Any] | None:
        if self.used_at is None or self.used_at > at or stock_kwh >= automatic_kwh:
            return None
        return {
            "used_at": self.used_at.isoformat(),
            "solar_wait_until": (self.used_at + timedelta(hours=3)).isoformat(),
            "measured_deficit_kwh": automatic_kwh - stock_kwh,
        }
