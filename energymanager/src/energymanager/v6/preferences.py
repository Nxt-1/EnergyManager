"""Executable preferences in elapsed time. These never establish eligibility."""

from __future__ import annotations

import json
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import groupby
from math import fsum

from ..domain import instant
from ..ev_power import expected_kw
from .replay import Candidate, Replay
from .request import Request

KNEES = ((0.60, 0.12), (0.85, 0.33), (0.95, 0.55))
PRESSURE = 0.012
ALLOCATION = 0.0001


@dataclass(frozen=True, slots=True)
class Metrics:
    readiness: float
    margins: tuple[tuple[str, float | None], ...]
    interruptions: int
    phases: int
    amperes: int
    variation_kw: float
    burst_kw: float
    exposure_days: float


@dataclass(frozen=True, slots=True)
class Score:
    financial: float
    pressure_kwh: float
    components: tuple[tuple[str, float], ...]
    calibration: str = "F6 balanced / checkpoint blend"

    @property
    def total(self) -> float:
        return self.financial + fsum(x for _, x in self.components)


def pressure(imports: dict[datetime, float], caps: dict[datetime, float], prefix: float) -> float:
    first = next(iter(imports))
    return fsum(
        w * (max(0.0, amount - k * caps[q]) - max(0.0, (prefix if q == first else 0.0) - k * caps[q]))
        for q, amount in imports.items()
        for k, w in KNEES
    )


def score(financial: float, metrics: Metrics, charged: float, weighted: float) -> Score:
    return Score(
        financial,
        weighted,
        (
            ("readiness", -0.012 * metrics.readiness),
            ("interruptions", 0.012 * metrics.interruptions),
            ("phase", 0.006 * metrics.phases),
            ("current", 0.00035 * metrics.amperes),
            ("variation", 0.001 * metrics.variation_kw),
            ("burst", 0.001 * metrics.burst_kw),
            ("care", 0.25 * metrics.exposure_days),
            ("allocation", -ALLOCATION * charged),
            ("headroom", PRESSURE * weighted),
        ),
    )


def readiness(req: Request, trace: Replay) -> float:
    work = json.loads(req.work_bytes)
    if not work or "closed_at" in work or not work.get("tranches"):
        return 0.0
    total = work["origins"][-1]["through_kwh"]
    measured = work["earned_kwh"]
    lead = req.policy.completion_margin_minutes
    # Integrate clipped cumulative energy exactly by exchanging the time
    # and energy integrals. Each increment earns only its remaining time.
    additions = []
    supplied = 0.0
    for s in trace.segments:
        if s.ev_end_before_drive is None:
            break
        if s.ev_kw:
            rate = s.ev_kw * req.caps.ev_efficiency / 3600
            additions.append((s.start, supplied, rate))
            supplied += rate * (s.end - s.start).total_seconds()
    reward = 0.0
    for t in work["tranches"]:
        release = instant(t["released_at"])
        reference = instant(t["reference_deadline"])
        end = min(reference, instant(t["deadline"]))
        seconds = (reference - release).total_seconds()
        if end <= max(req.start, release) or seconds <= 0:
            continue
        checkpoint = reference - timedelta(minutes=lead)
        weight = lead / (seconds / 60 + lead) if release <= checkpoint <= end and lead > 0 else 0.0
        low = max(0.0, t["from_kwh"] - measured)
        high = min(supplied, t["through_kwh"] - measured)
        for i, (start, base, rate) in enumerate(additions):
            if start >= end or base >= high:
                break
            left = max(low, base)
            right = min(
                high,
                additions[i + 1][1] if i + 1 < len(additions) else supplied,
                base + rate * (end - start).total_seconds(),
            )
            if right <= left:
                continue
            remaining = (end - start).total_seconds() - ((left + right) / 2 - base) / rate
            area = (right - left) * remaining / seconds
            at_lead = max(0.0, min(right, base + rate * (checkpoint - start).total_seconds()) - left)
            reward += (1 - weight) * area + weight * at_lead
    return min(1.0, reward / total) if total > 0 else 0.0


def continuity(req: Request, c: Candidate, trace: Replay) -> tuple[int, int, int, float, float]:
    charger = json.loads(req.execution_bytes)["charger"]
    work = json.loads(req.work_bytes) or {}
    active = bool(req.observation.ev_power_kw > 0 or charger.get("phase_committed"))
    seen = active or bool(work.get("earned_kwh", 0.0) and "closed_at" not in work)
    previous = (charger.get("phase"), charger.get("current_a")) if seen else None
    gaps = phases = amps = 0
    variation = burst = 0.0
    times = [x.at for x in c.commands]
    minimum = expected_kw(req.caps, 1, req.caps.minimum_current_a)
    for available, episode in groupby(trace.segments, key=lambda row: row.available):
        if not available:
            seen = active = False
            previous = None
            continue
        levels = []
        for kw, plateau in groupby(episode, key=lambda row: row.ev_kw):
            seconds = 0.0
            for s in plateau:
                seconds += (s.end - s.start).total_seconds()
                cmd = c.commands[bisect_right(times, s.start) - 1]
                if not cmd.amps:
                    active = False
                    continue
                gaps += int(seen and not active)
                if previous:
                    if previous[0]:
                        phases += int(previous[0] != cmd.phases)
                    if previous[1]:
                        amps += abs(previous[1] - cmd.amps)
                previous = (cmd.phases, cmd.amps)
                active = seen = True
            levels.append((kw, seconds / 3600))
        powers = [0.0, *(x for x, _ in levels), 0.0]
        variation += max(0.0, fsum(abs(x - y) for x, y in zip(powers, powers[1:])) - 2 * max(powers))
        for i, (kw, h) in enumerate(levels):
            burst += max(0.0, kw - max(powers[i], powers[i + 2], minimum)) / (1 + 12 * h)
    return gaps, phases, amps, variation, burst


def exposure(left: float, right: float, required: float, hours: float) -> float:
    # Average each positive part along the affine stock segment, including
    # the exact time at which the required discount saturates.
    def hinge(k: float) -> float:
        if right <= k:
            return 0.0
        if left >= k:
            return (left + right) / 2 - k
        return (right - k) ** 2 / (2 * (right - left))

    def discounted(k: float) -> float:
        return 0.5 * (hinge(k) + hinge(max(k, required)))

    return (discounted(0.80) + 3 * discounted(0.95)) * hours / (0.35 * 24)


def metrics(req: Request, c: Candidate, trace: Replay) -> Metrics:
    targets: dict[datetime, float] = {}
    withdrawals = set()
    for g in trace.checkpoints:
        if g.before is not None:
            targets[g.at] = max(targets.get(g.at, 0.0), min(g.target, req.caps.ev_capacity_kwh))
        if g.withdrawal:
            withdrawals.add(g.at)
    future = care = 0.0
    capacity = req.caps.ev_capacity_kwh
    for s in reversed(trace.segments):
        if s.ev_end_before_drive is None:
            future = 0.0
            continue
        future = max(future, targets.get(s.end, 0.0))
        hours = (s.end - s.start).total_seconds() / 3600
        right = s.ev_end_before_drive
        care += exposure(
            (right - hours * s.ev_kw * req.caps.ev_efficiency) / capacity,
            right / capacity,
            future / capacity,
            hours,
        )
        if s.start in withdrawals:
            future = 0.0
    margins = []
    for g in trace.checkpoints:
        margin = None
        if g.before is not None and g.before >= g.target - 1e-9:
            for s in reversed(trace.segments):
                if s.end > g.at or s.ev_end_before_drive is None:
                    continue
                margin = (g.at - s.start).total_seconds() / 60
                rate = s.ev_kw * req.caps.ev_efficiency / 60
                if (
                    rate
                    and s.ev_end_before_drive - rate * (s.end - s.start).total_seconds() / 60
                    < g.target - 1e-9
                ):
                    margin = (g.at - s.end).total_seconds() / 60 + max(
                        0.0, s.ev_end_before_drive - g.target
                    ) / rate
                    break
                if s.start in withdrawals:
                    break
        margins.append((g.identity, margin))
    return Metrics(readiness(req, trace), tuple(margins), *continuity(req, c, trace), care)
