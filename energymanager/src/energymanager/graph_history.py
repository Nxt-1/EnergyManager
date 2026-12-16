"""Bounded graph projections of archived measurements; never controller inputs."""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .domain import instant
from .energy import measurements, power_components
from .ess_history import ess_history
from .store import Store


SERIES = ("grid", "ess", "solar", "house", "ev", "ess_soc", "ev_soc", "monthly_peak")


def graph_sources(sample: dict[str, Any]) -> dict[str, list[str]]:
    readings = sample.get("source_readings", {})
    direct_grid = ("grid_import_kw", "grid_export_kw")
    power_keys = ("pv_ac_kw", "ess_kw", "ev_kw")
    house_keys = {
        "direct": ("house_kw",), "total_consumption": ("house_kw", "ev_kw"),
        "signed_grid": ("house_kw", *power_keys),
    }.get(sample.get("house_source", ""), (*direct_grid, *power_keys))
    grid_keys = ("house_kw", *power_keys) if "house_kw" in readings else direct_grid
    groups = {
        "grid": grid_keys, "ess": ("ess_kw",), "solar": ("pv_ac_kw", "pv_dc_kw"),
        "house": house_keys, "ev": ("ev_kw",), "ess_soc": ("ess_soc",),
        "ev_soc": ("ev_soc",), "monthly_peak": ("monthly_peak_kw",),
    }
    return {name: [readings[key]["entity_id"] for key in keys if key in readings] for name, keys in groups.items()}


def graph_values(sample: dict[str, Any], ev_capacity: float, ess_capacity: float,
                 demo: bool) -> dict[str, float | None]:
    values: dict[str, float | None] = dict.fromkeys(SERIES)
    peak = sample.get("monthly_peak_kw")
    peak_valid = sample.get("monthly_peak_valid", sample.get("quality") == "measured")
    if (not demo and peak_valid and isinstance(peak, (int, float)) and not isinstance(peak, bool)
            and math.isfinite(peak) and peak >= 0):
        values["monthly_peak"] = peak * 1000
    direct_grid = not demo and "grid_import_kw" in sample
    if direct_grid:
        imported, exported = sample["grid_import_kw"], sample.get("grid_export_kw")
        if all(isinstance(value, (float, int)) and math.isfinite(value) for value in (imported, exported)):
            values["grid"] = (imported - exported) * 1000
    independent = not demo and "source_readings" in sample
    if not independent and sample.get("quality") != ("SYNTHETIC" if demo else "measured"):
        return values
    powers = power_components(sample)
    if not direct_grid and powers is not None:
        values["grid"] = (powers["house"] + powers["ev"] - sample["pv_ac_kw"] - sample["ess_power_kw"]) * 1000
    if independent:
        for name, key in (("ess", "ess_power_kw"), ("ev", "ev_power_kw"), ("house", "house_kw")):
            power = sample.get(key)
            if isinstance(power, (int, float)) and not isinstance(power, bool) and math.isfinite(power):
                values[name] = power * 1000
        ac, dc = sample.get("pv_ac_kw"), sample.get("pv_dc_kw")
        if (isinstance(ac, (int, float)) and isinstance(dc, (int, float))
                and not isinstance(ac, bool) and not isinstance(dc, bool) and math.isfinite(ac + dc)):
            values["solar"] = (ac + dc) * 1000
    elif powers is not None:
        values.update(ess=sample["ess_power_kw"] * 1000, solar=powers["solar"] * 1000,
                      house=powers["house"] * 1000, ev=powers["ev"] * 1000)
    for name, fallback in (("ev", ev_capacity), ("ess", ess_capacity)):
        energy = sample.get(f"{name}_kwh")
        capacity = sample.get(f"{name}_capacity_kwh", fallback)
        if (isinstance(energy, (int, float)) and isinstance(capacity, (int, float))
                and math.isfinite(energy) and math.isfinite(capacity) and 0 <= energy <= capacity
                and capacity > 0 and (independent or name != "ev" or sample.get("ev_state_known") is not False)):
            values[f"{name}_soc"] = energy / capacity * 100
    return values


class SeriesBucket:
    """Keep endpoints and extrema within each uninterrupted run of valid readings."""

    def __init__(self) -> None:
        self.first: tuple[float, float] | None = None
        self.last: tuple[float, float] | None = None
        self.low: tuple[float, float] | None = None
        self.high: tuple[float, float] | None = None
        self.completed: list[tuple[float, float | None]] = []

    def add(self, at: float, value: float | None) -> None:
        if value is None:
            if self.first is not None or not self.completed:
                self.completed.extend(self.run_points())
                # A null at the run boundary breaks the line without hiding valid neighbours.
                self.completed.append((at, None))
                self.first = self.last = self.low = self.high = None
            return
        point = (at, value)
        self.first = self.first or point
        self.last = point
        if self.low is None or value < self.low[1]:
            self.low = point
        if self.high is None or value > self.high[1]:
            self.high = point

    def run_points(self) -> list[tuple[float, float]]:
        return sorted({point for point in (self.first, self.low, self.high, self.last) if point is not None})

    def points(self) -> list[tuple[float, float | None]]:
        return [*self.completed, *self.run_points()]


class StepBucket:
    """Keep exact change timestamps; blank an overloaded bucket rather than move steps."""

    def __init__(self) -> None:
        self.changes: list[tuple[float, float | None]] = []
        self.last: tuple[float, float | None] | None = None
        self.overflow = False

    def add(self, at: float, value: float | None) -> None:
        if not self.last or value != self.last[1]:
            if len(self.changes) < 4:
                self.changes.append((at, value))
            else:
                self.overflow = True
        self.last = (at, value)

    def points(self) -> list[tuple[float, float | None]]:
        points = list(self.changes)
        if self.last and self.last != points[-1]:
            points.append(self.last)
        if self.overflow or len(points) > 4:
            return [(points[0][0], None)]
        return points


def graph_history(path: Path | Store, start: datetime, end: datetime, now: datetime, points: int,
                  max_age_seconds: float, ev_capacity: float, ess_capacity: float,
                  demo: bool) -> dict[str, Any]:
    start, end, now = instant(start), instant(end), instant(now)
    if not 0 < (end - start).total_seconds() <= 8 * 86400:
        raise ValueError("Graph history ranges must be positive and at most eight elapsed days")
    if not 100 <= points <= 2000:
        raise ValueError("Graph history points must be between100 and2000 per series")
    stop = min(end, now)
    width = max(1.0, (end - start).total_seconds() / (points // 4))
    buckets: dict[str, dict[int, SeriesBucket | StepBucket]] = {name: {} for name in SERIES}
    count = 0
    capacity_fallback = False
    source_changes: list[tuple[float, dict[str, list[str]]]] = []
    ess_readings: list[tuple[datetime, float | None, str | None]] = []

    def add(at: datetime, values: dict[str, float | None]) -> None:
        if not start <= at <= stop:
            return
        index = min(points // 4 - 1, int((at - start).total_seconds() / width))
        for name in SERIES:
            bucket = buckets[name].setdefault(index, StepBucket() if name == "monthly_peak" else SeriesBucket())
            bucket.add(at.timestamp() * 1000, values[name])

    previous: datetime | None = None
    empty: dict[str, float | None] = dict.fromkeys(SERIES)
    if stop >= start:
        for sample in measurements(path, start - timedelta(seconds=max_age_seconds), stop,
                                   timeout_seconds=5):
            at = instant(sample["at"])
            if previous is not None and (at - previous).total_seconds() > max_age_seconds:
                add(previous + timedelta(seconds=max_age_seconds), empty)
            values = graph_values(sample, ev_capacity, ess_capacity, demo)
            if not demo:
                source = sample.get("source_readings", {}).get("ess_kw", {})
                ess_readings.append((at, values["ess"], source.get("received_at")))
                sources = graph_sources(sample)
                if not source_changes or sources != source_changes[-1][1]:
                    source_changes.append((at.timestamp() * 1000, sources))
            if at < start and values["monthly_peak"] is not None:
                buckets["monthly_peak"].setdefault(0, StepBucket()).add(
                    start.timestamp() * 1000, values["monthly_peak"])
            add(at, values)
            if start <= at <= stop and any(value is not None for value in values.values()):
                count += 1
                if values["ev_soc"] is not None or values["ess_soc"] is not None:
                    capacity_fallback |= "ev_capacity_kwh" not in sample or "ess_capacity_kwh" not in sample
            previous = at
        if previous is not None and (stop - previous).total_seconds() > max_age_seconds:
            add(previous + timedelta(seconds=max_age_seconds), empty)
        if previous is not None and stop - previous <= timedelta(seconds=max_age_seconds):
            tail = dict(empty)
            tail["monthly_peak"] = values["monthly_peak"]
            # Extend only this sensor, without invalidating other series in the same bucket.
            index = min(points // 4 - 1, int((stop - start).total_seconds() / width))
            buckets["monthly_peak"].setdefault(index, StepBucket()).add(stop.timestamp() * 1000, tail["monthly_peak"])
    return {"start": start.isoformat(), "end": end.isoformat(), "as_of": now.isoformat(),
            "bucket_seconds": width, "sample_count": count, "capacity_fallback": capacity_fallback,
            "source_changes": source_changes,
            "ess_history": ess_history(path, ess_readings, start, stop, max_age_seconds),
            "series": {name: [point for _, bucket in sorted(groups.items()) for point in bucket.points()]
                       for name, groups in buckets.items()}}
