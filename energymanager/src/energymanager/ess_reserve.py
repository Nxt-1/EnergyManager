"""Persist the measured origin of an ESS reserve recovery window."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from .domain import DEFAULT_ESS_RECOVERY_HYSTERESIS_PP, Capabilities


class EssReserve:
    """Latch the first measured low SoC until the automatic minimum is restored."""

    def __init__(self, used_at: datetime | None = None) -> None:
        self.used_at = used_at

    def observe(self, at: datetime, stock_kwh: float, caps: Capabilities) -> None:
        if not 0 <= stock_kwh <= caps.ess_capacity_kwh:
            return
        target = caps.ess_automatic_kwh
        band = caps.ess_recovery_hysteresis_pp
        if band is None:
            band = DEFAULT_ESS_RECOVERY_HYSTERESIS_PP
        trigger = max(0., target - caps.ess_capacity_kwh * band / 100)
        # The same percentage can round differently at the sensor and configuration boundaries.
        if stock_kwh >= target - 1e-12:
            self.used_at = None
        elif self.used_at is None and stock_kwh <= trigger + 1e-12:
            self.used_at = at

    def snapshot(self, at: datetime, stock_kwh: float, automatic_kwh: float) -> dict[str, Any] | None:
        if self.used_at is None or self.used_at > at or stock_kwh >= automatic_kwh:
            return None
        return {
            "used_at": self.used_at.isoformat(),
            "solar_wait_until": (self.used_at + timedelta(hours=3)).isoformat(),
            "measured_deficit_kwh": automatic_kwh - stock_kwh,
        }
