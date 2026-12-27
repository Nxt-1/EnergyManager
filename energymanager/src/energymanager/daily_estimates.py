"""Persist one immutable energy baseline per installation-local day and operating mode."""

from __future__ import annotations

import asyncio
import sqlite3
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from .domain import instant
from .energy import POWER_KEYS, PowerTotals, daily_energy, end_of_day_energy
from .grid_energy import GridEnergy
from .store import StorageUnavailable

if TYPE_CHECKING:
    from .service import Application


class DailyEstimates:
    def __init__(self, application: Application) -> None:
        self.application = application
        self.grid = GridEnergy(application)
        self.task: asyncio.Task[None] | None = None
        self.read_lock = asyncio.Lock()
        self.actual: dict[str, Any] | None = None
        self.actual_key: tuple[str, float] | None = None
        self.requested_at: datetime | None = None
        self.checkpoint = PowerTotals()
        self.read_at = 0.0
        self.error: str | None = None

    def key(self, at: datetime) -> str:
        app = self.application
        day = at.astimezone(ZoneInfo(app.policy.timezone)).date().isoformat()
        return f"daily_estimate:{app.demo}:{app.policy.timezone}:{day}"

    def view(self, at: datetime) -> dict[str, Any] | None:
        estimate = self.application.store.get(self.key(at))
        # Pre-upgrade fallback estimates contain integrated grid subtotals. Do not reuse those.
        if estimate and estimate.get("kind") == "first_available" and not estimate.get("grid_source"):
            estimate = {**estimate, "kwh": {**estimate["kwh"], "import": None, "export": None}}
        return estimate

    def start(self) -> None:
        self.task = asyncio.create_task(self.run())

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def power(self, at: datetime) -> dict[str, Any]:
        """Coalesce dashboard and background reads without blocking the control loop."""
        async with self.read_lock:
            app = self.application
            age = app.policy.measurement_max_age_seconds
            key = (self.key(at), age)
            previous = self.actual if key == self.actual_key else None
            if self.requested_at is not None and self.requested_at > instant(at):
                previous = None
            if previous is not None and monotonic() - self.read_at < 30:
                return previous

            # A cancelled or failed reader must not advance the shared checkpoint.
            checkpoint = self.checkpoint.copy() if previous is not None else PowerTotals()
            try:
                result = await asyncio.to_thread(daily_energy, app.store, at, app.policy.timezone,
                                                 age, app.demo, checkpoint)
            except (TimeoutError, sqlite3.OperationalError, StorageUnavailable) as exc:
                result = dict(previous) if previous is not None else {
                    "date": at.astimezone(ZoneInfo(app.policy.timezone)).date().isoformat(),
                    "timezone": app.policy.timezone, "demo": app.demo, "as_of": at.isoformat(),
                    "kwh": None, "source": "Power archive unavailable",
                }
                result["partial"] = True
                result["power_error"] = f"{type(exc).__name__}: {exc}"
                result["channels"] = {name: {**row, "partial": True}
                                      for name, row in result.get("channels", {}).items()}
                if previous is None:
                    self.checkpoint = PowerTotals()
            else:
                self.checkpoint = checkpoint
            self.requested_at = instant(at)
            self.actual, self.actual_key, self.read_at = result, key, monotonic()
            return result

    async def recorded(self, at: datetime) -> dict[str, Any]:
        power = await self.power(at)
        grid = await self.grid.refresh(at)
        values = dict(power["kwh"] or dict.fromkeys(POWER_KEYS))
        values.update({key: row["kwh"] for key, row in grid.items()})
        return {**power, "kwh": values if any(value is not None for value in values.values()) else None,
                "channels": {**power.get("channels", {}), **grid}, "power_source": power["source"],
                "source": "P1 cumulative energy counters; other channels: " + power["source"]}

    async def capture(self) -> None:
        app = self.application
        now = app.now()
        if self.view(now) is not None:
            return
        plan, revision = app.accepted, app.revision
        age = (now - app.observation.at).total_seconds()
        quality = "SYNTHETIC" if app.demo else "measured"
        if not app.ess_valid or app.observation.quality != quality or not -5 <= age <= app.policy.measurement_max_age_seconds:
            return
        if not plan or not plan.get("valid") or plan.get("revision") != revision:
            return
        timezone = app.policy.timezone
        local = now.astimezone(ZoneInfo(timezone))
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
        summary: dict[str, Any] = {
            "date": local.date().isoformat(), "timezone": timezone, "as_of": midnight.isoformat(),
            "kwh": dict.fromkeys(("import", "export", "solar_ac", "solar_dc", "solar", "house", "ev",
                                  "ess_charge", "ess_discharge"), 0.0), "partial": False,
        }
        maximum_age = app.policy.forecast_max_age_seconds
        efficiency = app.snapshot.capabilities.ac_discharge_efficiency
        totals = end_of_day_energy(summary, plan, revision, maximum_age, efficiency)
        kind = "midnight"
        if totals is None:
            # Starting/upgrading later cannot manufacture a forecast that existed at midnight.
            summary = await self.recorded(now)
            if summary.get("power_error"):
                return  # A stale display subtotal cannot be frozen into today's prediction.
            totals = end_of_day_energy(summary, plan, revision, maximum_age, efficiency)
            kind = "first_available"
        if totals is None or self.key(now) != self.key(app.now()) or plan is not app.accepted or revision != app.revision:
            return
        if not app.ess_valid or app.observation.quality != quality:
            return
        record = {"date": local.date().isoformat(), "timezone": timezone, "demo": app.demo,
                  "captured_at": app.now().isoformat(), "basis_at": summary["as_of"], "kind": kind,
                  "partial": summary["partial"], "plan_id": plan["id"], "revision": revision, "kwh": totals,
                  "grid_source": "P1 cumulative energy counters"}
        app.store.put(self.key(now), record)
        app.store.event("daily_energy_estimate", record)

    async def run(self) -> None:
        while True:
            try:
                await self.grid.refresh(self.application.now())
                await self.capture()
                await self.power(self.application.now())
                self.error = None
            except (OSError, sqlite3.Error, StorageUnavailable, TimeoutError, ValueError, KeyError) as exc:
                message = f"Daily estimate unavailable: {type(exc).__name__}: {exc}"
                if message != self.error:
                    self.application.store.event("daily_estimate_error", {"reason": message})
                self.error = message
            now = self.application.now()
            local = now.astimezone(ZoneInfo(self.application.policy.timezone))
            midnight = (local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).astimezone(UTC)
            await asyncio.sleep(min(5, max(0.01, (midnight - now).total_seconds())))
