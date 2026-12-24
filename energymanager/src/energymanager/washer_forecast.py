"""Observed washer demand and uncertainty. No knowledge of other loads or plan triggers."""

from __future__ import annotations

import math
from datetime import datetime
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
from numpy.typing import NDArray

from .appliance_average import average_recordings
from .domain import instant
from .store import Store
from .v6.request import QUARTER, quarter

Vector = NDArray[np.float64]
CHECKPOINTS = (300, 600, 780)


def integral(times: Vector, watts: Vector) -> Vector:
    return np.r_[0., np.cumsum(np.diff(times) * watts[:-1])] / 3_600_000


def load_profile(store: Store, mode: str, program: str, members: list[str], first: float) -> WasherProfile:
    traces: list[list[tuple[float, float]]] = []
    average = average_recordings(store, mode, "washing_machine", program, members, traces=traces)
    return WasherProfile(average["points"], traces, first)


class WasherProfile:
    """Pre-integrate each contributor's positive departures from the frozen mean once."""

    def __init__(self, points: list[dict[str, float]], traces: list[list[tuple[float, float]]],
                 first: float = 0.) -> None:
        self.times = np.array([p["seconds"] for p in points])
        self.mean = np.array([p["power_w"] for p in points])
        self.energy = integral(self.times, self.mean)
        self.duration = float(self.times[-1])
        self.horizon = math.ceil(self.duration / 60) * 60 + 900
        # Only these suffixes can be queried during this run. Keep one maximum
        # per suffix, independent of the number of contributors.
        starts = np.arange(first, self.horizon, 900.)
        left = (starts[:, None] + np.array((0, *CHECKPOINTS))).ravel()
        right = np.repeat(starts + 900., 1 + len(CHECKPOINTS))
        excess = np.zeros_like(left)
        heaters: list[float] = []
        spins: list[int] = []
        self.fast = self.extended = self.late = False
        for trace in traces:
            times, power = np.array(trace).T
            # Equal and opposite changes can disappear from the mean.
            grid = np.union1d(times, self.times)
            held = power[np.searchsorted(times, grid, side="right") - 1]
            mean = self.mean[np.searchsorted(self.times, grid, side="right") - 1]
            curve = integral(grid, np.maximum(held - mean, 0.))
            excess = np.maximum(excess, np.interp(right, grid, curve) - np.interp(left, grid, curve))
            seconds = np.arange(math.ceil(times[-1]))
            values = power[np.searchsorted(times, seconds, side="right") - 1]
            hot = seconds[values > 1000]
            if len(hot):
                heaters.append(float(np.median(values[hot])))
                self.extended |= bool(np.any((hot >= 780) & (hot < 1200)))
                self.late |= bool(hot[-1] > 1440)
            motor = (values >= 100) & (values <= 800)
            edges = np.flatnonzero(np.diff(np.r_[False, motor, False]))
            ends = [int(b) for a, b in edges.reshape(-1, 2) if b - a >= 180 and a >= 1800]
            if ends:
                spin = ends[-1]
                spins.append(spin)
                self.fast |= bool(np.median(values[spin-150:spin-10]) > 300)
            else:
                # A reviewed trim may omit the drop. Keep the higher terminal allowance.
                spins.append(max(0, len(seconds) - 60))
                self.fast = True
        self.excess = {round(float(t), 6): float(value) for t, value in zip(left, excess)}
        self.spin = min(spins)
        self.heat_threshold = 0.55 * median(heaters) if heaters else 1000.

    def budget(self, start: float, end: float) -> float:
        """Remaining kWh for one (possibly partial) quarter, including the safety buffer."""
        first, last = np.interp([start, end], self.times, self.energy)
        historical = self.excess[round(start, 6)]

        def band(left: float, right: float, floor_w: float, rate_w: float) -> float:
            seconds = max(0., min(right, end) - max(left, start))
            return min(floor_w / 4000, rate_w * seconds / 3_600_000)

        floor = max(
            band(0, self.duration + 900, 45, 150),
            band(0, 720, 450, 2500),
            band(600, 3300, 500 if self.extended and self.late else 150, 2500),
            band(self.spin - 3600, self.duration + 600, 80 if self.fast else 70, 350),
            band(self.spin - 900, self.duration + 600, 210 if self.fast else 70, 550),
        )
        margin = max(historical, min(floor, historical + 0.1))
        buffer = 0.05 * (margin + last - first) + (0.0125 if start < 1800 else 0.)
        return float(min(margin + buffer, historical + 0.125))


class WasherRun:
    """One observed run. All decisions use sample holds available at the cutoff."""

    def __init__(self, row: dict[str, Any], members: list[str]) -> None:
        self.identity = row["id"]
        self.program = row["program"]
        self.members = members
        self.start = instant(row["started_at"])
        self.samples: list[tuple[float, float]] = []
        self.profile: WasherProfile | None = None
        self.drop: float | None = None
        self.valid = True

    def observe(self, at: float, power: float | None, drop: float | None) -> None:
        seconds = at - self.start.timestamp()
        if (power is None or power > 2600 or (self.samples and seconds - self.samples[-1][0] > 15)
                or (self.drop is not None and drop is None)):
            self.valid = False
            return
        self.drop = drop
        self.samples.append((seconds, power))

    def matched_power(self, at: datetime) -> float | None:
        if not self.valid or not self.profile or not self.samples:
            return None
        elapsed = (at - self.start).total_seconds()
        if elapsed < 0 or elapsed > self.profile.horizon or abs(elapsed - self.samples[-1][0]) > 15:
            return None
        return self.samples[-1][1]

    def forecast(self, at: datetime, zone: ZoneInfo) -> dict[str, Any] | None:
        profile = self.profile
        elapsed = (at - self.start).total_seconds()
        if not profile or self.matched_power(at) is None or elapsed < self.samples[-1][0]:
            return None
        times, power = np.array(self.samples).T
        grid = np.union1d(times, profile.times[profile.times < elapsed])
        grid = np.r_[grid, elapsed]
        actual = power[np.searchsorted(times, grid, side="right") - 1]
        mean = profile.mean[np.searchsorted(profile.times, grid, side="right") - 1]
        debit = integral(grid, np.maximum(actual - mean, 0))

        def settled(cutoff: float) -> bool:
            # Short spikes don't establish a heater cycle. A new pulse blocks release.
            on = off = None
            for t, watts in self.samples:
                if t > cutoff:
                    break
                if watts >= profile.heat_threshold:
                    if on is None:
                        on = t
                elif on is not None:
                    if t - on >= 15:
                        off = t
                    on = None
            return on is None and off is not None and cutoff - off >= 120

        margins = {}
        q = quarter(at, zone)
        if (q - self.start).total_seconds() not in profile.excess:
            return None
        while (start := (q - self.start).total_seconds()) < profile.horizon:
            end = start + 900
            allowance = profile.budget(start, end)
            if start <= elapsed:
                before = np.interp(start, grid, debit)
                for offset in CHECKPOINTS:
                    cutoff = start + offset
                    if 0 < cutoff <= elapsed and settled(cutoff):
                        spent = np.interp(cutoff, grid, debit) - before
                        allowance = min(allowance, spent + profile.budget(cutoff, end))
                # Live quarter imports already include any positive departure to date.
                allowance = max(0., allowance - (debit[-1] - before))
            if self.drop is not None:
                allowance = min(allowance, 0.001 if start < self.drop + 120 else 0.)
            if allowance:
                margins[q.isoformat()] = float(allowance)
            q += QUARTER
        index = int(np.searchsorted(profile.times, elapsed, side="right")) - 1
        points = [] if self.drop is not None else list(zip(profile.times[index:].tolist(), profile.mean[index:].tolist()))
        return dict(id=self.identity, program=self.program, members=self.members, start=self.start.isoformat(),
                    points=points, reserve_kwh=margins, spin_drop_seconds=self.drop)
