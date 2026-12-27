"""Read-only daily energy estimates from the existing measurement archive."""

from __future__ import annotations

import json
import math
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Generator, Iterator
from time import monotonic
from zoneinfo import ZoneInfo

from .domain import instant
from .store import Store, read_history


def measurements(path: Path | Store, start: datetime, end: datetime, *,
                 timeout_seconds: float | None = None) -> Generator[dict[str, Any], None, None]:
    """Stream archived observations in observation-time order."""
    timeout = timeout_seconds or 5
    deadline = monotonic() + timeout
    with read_history(path, timeout) as connection:
        if isinstance(path, Store) and path.postgres:
            with connection.stream(
                "SELECT body FROM events WHERE kind='measurement' AND observed_at BETWEEN ? AND ? "
                "ORDER BY observed_at, sequence", (start, end),
            ) as rows:
                for (body,) in rows:
                    if monotonic() > deadline:
                        raise TimeoutError("Archive query exceeded its time budget; choose a shorter range")
                    yield json.loads(body)
            return
        rows = connection.execute(
            "SELECT body FROM events WHERE kind='measurement' "
            "AND julianday(json_extract(body,'$.at')) BETWEEN julianday(?) AND julianday(?) "
            "ORDER BY julianday(json_extract(body,'$.at')), sequence",
            (start.isoformat(), end.isoformat()),
        )
        previous: dict[str, Any] | None = None
        for (body,) in rows:
            if monotonic() > deadline:
                raise TimeoutError("Archive query exceeded its time budget; choose a shorter range")
            sample = json.loads(body)
            # The loop archives cached snapshots too. Count a validated read only once.
            if previous is not None and instant(sample["at"]) != instant(previous["at"]):
                yield previous
            elif previous is not None and previous.get("quality") in ("measured", "SYNTHETIC"):
                # Later watchdog failures can archive the same old timestamp as unknown.
                # They must not erase the originally valid read's short coverage.
                continue
            previous = sample
        if previous is not None:
            yield previous


POWER_KEYS = ("solar", "solar_ac", "solar_dc", "house", "ev", "ess_charge", "ess_discharge")
# Leave room inside the five-second archive deadline even when reads slow down.
DAILY_BATCH_SECONDS = 2


def _valid_powers(sample: dict[str, Any]) -> dict[str, float]:
    powers: dict[str, float] = {}
    for key, name in (("pv_ac_kw", "solar_ac"), ("pv_dc_kw", "solar_dc"), ("house_kw", "house"),
                      ("ev_power_kw", "ev"), ("ess_power_kw", "ess")):
        value = sample.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            continue
        if name == "ess":
            powers["ess_charge"] = max(0., -value)
            powers["ess_discharge"] = max(0., value)
        elif name == "ev" or value >= 0:
            powers[name] = value
    if "solar_ac" in powers and "solar_dc" in powers:
        powers["solar"] = powers["solar_ac"] + powers["solar_dc"]
    return powers


def power_components(sample: dict[str, Any]) -> dict[str, float] | None:
    """The graph's legacy grid calculation still requires a complete observation."""
    powers = _valid_powers(sample)
    return powers if len(powers) == len(POWER_KEYS) else None


def _daily_samples(path: Path | Store, start: datetime, end: datetime) -> Iterator[tuple[datetime, dict[str, Any]]]:
    previous = None
    while True:
        restart_at = monotonic() + DAILY_BATCH_SECONDS
        with closing(measurements(path, start, end, timeout_seconds=5)) as rows:
            for sample in rows:
                at = instant(sample["at"])
                # Inclusive archive bounds and SQLite's millisecond rounding can repeat a boundary.
                if at < start or at > end or (previous is not None and at <= previous):
                    continue
                yield at, sample
                previous = at
                if monotonic() >= restart_at:
                    start = at
                    break
            else:
                return


@dataclass
class PowerTotals:
    """Energy before the reading at cursor. Its duration is still open."""
    cursor: datetime | None = None
    kwh: dict[str, float] = field(default_factory=lambda: dict.fromkeys(POWER_KEYS, 0.))
    covered: dict[str, float] = field(default_factory=lambda: dict.fromkeys(POWER_KEYS, 0.))
    through: dict[str, datetime] = field(default_factory=dict)
    complete_seconds: float = 0.

    def copy(self) -> PowerTotals:
        return PowerTotals(self.cursor, self.kwh.copy(), self.covered.copy(), self.through.copy(), self.complete_seconds)

    def integrate(self, sample: dict[str, Any], midnight: datetime, end: datetime, max_age: timedelta,
                  demo: bool) -> None:
        assert self.cursor is not None
        right = min(end, self.cursor + max_age)
        seconds = (right - max(midnight, self.cursor)).total_seconds()
        if seconds <= 0:
            return
        quality = sample.get("quality")
        # A live frame can have valid individual readings despite a failed combined observation.
        independent = not demo and quality == "unknown" and "source_readings" in sample
        if not independent and quality != ("SYNTHETIC" if demo else "measured"):
            return
        powers = _valid_powers(sample)
        if len(powers) == len(POWER_KEYS):
            self.complete_seconds += seconds
        for key, power in powers.items():
            self.kwh[key] += power * seconds / 3600
            self.covered[key] += seconds
            self.through[key] = right


def daily_energy(path: Path | Store, now: datetime, timezone: str, max_age_seconds: float,
                 demo: bool, checkpoint: PowerTotals | None = None) -> dict[str, Any]:
    """Advance the caller's closed intervals and include a provisional tail only in this result."""
    now = instant(now)
    local = now.astimezone(ZoneInfo(timezone))
    start = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)
    age = timedelta(seconds=max_age_seconds)
    totals = checkpoint if checkpoint is not None else PowerTotals()
    previous = None
    for at, sample in _daily_samples(path, totals.cursor or start - age, now):
        # Replay the freshness window next time, including the last reading before it.
        # This also keeps an asynchronous writer's uncommitted tail out of the checkpoint.
        if totals is checkpoint and at > now - age:
            totals = totals.copy()
        if previous is not None:
            totals.integrate(previous, start, at, age, demo)
        totals.cursor = at
        previous = sample
    if previous is not None:
        if totals is checkpoint:
            totals = totals.copy()
        totals.integrate(previous, start, now, age, demo)
    elapsed = (now - start).total_seconds()
    values = {key: value if key in totals.through else None for key, value in totals.kwh.items()}
    channels = {
        key: {"kwh": values[key], "covered_seconds": seconds, "partial": elapsed - seconds > 1,
              "as_of": totals.through[key].isoformat() if key in totals.through else None}
        for key, seconds in totals.covered.items()
    }
    return {"date": local.date().isoformat(), "timezone": timezone, "demo": demo, "as_of": now.isoformat(),
            "kwh": {**values, "import": None, "export": None} if totals.through else None,
            "channels": channels, "covered_seconds": totals.complete_seconds,
            "elapsed_seconds": elapsed, "partial": elapsed - totals.complete_seconds > 1,
            "source": "SYNTHETIC power integration" if demo else "Recorded power integration"}


def end_of_day_energy(summary: dict[str, Any], plan: dict[str, Any] | None,
                      revision: int, forecast_max_age: float,
                      discharge_efficiency: float) -> dict[str, float | None] | None:
    """Add the current plan's remaining AC flows to the recorded daily subtotal."""
    if summary["kwh"] is None or not plan or not plan.get("valid") or plan.get("revision") != revision:
        return None
    at = instant(summary["as_of"])
    issued = instant(plan["forecast_at"])
    if not 0 <= (at - issued).total_seconds() <= forecast_max_age:
        return None
    local = at.astimezone(ZoneInfo(summary["timezone"]))
    end = (local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).astimezone(UTC)
    totals = dict(summary["kwh"])
    cursor = at
    flows = plan["flows"]
    for index, interval in enumerate(plan["intervals"]):
        left, right = max(at, instant(interval["start"])), min(end, instant(interval["end"]))
        if right <= left:
            continue
        if left != cursor:
            return None  # Never treat an uncovered part of the remainder as zero energy.
        hours = (right - left).total_seconds() / 3600
        charge=flows["ac_in"][index]
        discharge=flows["ac_out"][index]
        powers={"import":flows["import_kw"][index],"export":flows["export_kw"][index],
                  "solar_ac": interval["pv_ac_kw"], "solar_dc": interval["pv_dc_kw"],
                  "solar": interval["pv_ac_kw"] + interval["pv_dc_kw"], "house": interval["house_kw"],
                  "ev":flows["ev_kw"][index],
                  "ess_charge": charge, "ess_discharge": discharge}
        if any(not math.isfinite(value) or value < -1e-6 for value in powers.values()):
            return None
        for key, power in powers.items():
            subtotal = totals.get(key)
            if subtotal is not None:
                totals[key] = subtotal + max(0, power) * hours
        cursor = right
        if cursor == end:
            return totals
    return None
