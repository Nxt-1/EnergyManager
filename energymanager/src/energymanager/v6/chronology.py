"""Compile a restricted physical order in local seconds. Hardware belongs to execution."""

from __future__ import annotations

import json
from bisect import bisect_right
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from ..domain import Interval, instant
from ..ev_timing import ROUTINE_OFF_SECONDS, STOP_CONFIRM_SECONDS
from ..forecasts import apply_requirements
from .linear import Miss
from .replay import Candidate, Command, _placements, _waveform
from .request import QUARTER, Event, Request, quarter

Starts = tuple[tuple[str, datetime], ...]


@dataclass(frozen=True, slots=True)
class Window:
    identity: str
    earliest: datetime
    latest: datetime


@dataclass(frozen=True, slots=True)
class Order:
    commands: tuple[Command, ...]
    starts: Starts = ()
    windows: tuple[Window, ...] = ()


@dataclass(frozen=True, slots=True)
class Span:
    interval: Interval
    appliance: float
    purchase: float
    sale: float
    quarter: datetime
    ev: float | None
    available: bool


class Sources:
    def __init__(self, request: Request):
        self.data = {s.kind: (tuple(p.start for p in s.periods), s.periods) for s in request.series}

    def at(self, kind: str, t: datetime) -> float:
        times, periods = self.data[kind]
        return periods[bisect_right(times, t) - 1].value


def timeline(
    req: Request, starts: Starts, order: Order | None, *, physical: list[Event] | None = None,
) -> tuple[list[Span], dict[datetime, Window], dict[datetime, datetime]]:
    events = list(req.events)
    profiles = _placements(req, Candidate("", "", (), starts, ()), events)
    fixed = {req.start, req.end, *(e.at for e in events if req.start <= e.at <= req.end)}
    fixed.update(p.start for s in req.series for p in s.periods if req.start < p.start < req.end)
    zone = ZoneInfo(req.policy.timezone)
    q = quarter(req.start, zone) + QUARTER
    while q < req.end:
        fixed.add(q)
        q += QUARTER
    points = fixed.copy()
    wave = []
    movable: dict[datetime, Window] = {}
    owners: dict[datetime, datetime] = {}
    if order:
        if physical is None:
            physical = []
        wave = _waveform(req, order.commands, physical)
        points.update(t for t, _, _ in wave)
        points.update(c.at for c in order.commands)
        # Passive readbacks split replay, but need no independent LP decision
        # when both sides carry identical power and no other constraint changes.
        times = sorted(points)
        material = sorted(fixed)
        by_id = {c.identity: i for i, c in enumerate(order.commands)}
        occupied: set[int] = set()
        free_times = {
            other.at
            for other in order.commands
            if any(other.identity == win.identity for win in order.windows)
        }
        for w in order.windows:
            if w.identity not in by_id:
                raise Miss("Unknown request")
            i = by_id[w.identity]
            c = order.commands[i]
            at = c.at
            k = bisect_right(times, at) - 1
            prev = order.commands[i - 1]
            if (
                not i
                or at in fixed
                or k in occupied
                or sum(other.at == at for other in order.commands) != 1
                or not w.earliest <= at <= w.latest
                or (c.amps and c.phases != prev.phases and
                    (prev.amps or not any(e.at == at and e.kind == "start" for e in physical)))
            ):
                raise Miss("Not an isolated request edge")
            # Clip the legal domain to this order only. A collision is a
            # closed endpoint, not a reason to introduce an epsilon delay.
            end = order.commands[i + 1].at if i + 1 < len(order.commands) else req.end
            group = [at, *(t for t, _, _ in wave if at < t < end)]
            lower, upper = w.earliest - at, w.latest - at
            if any(e.at == at and e.kind == "start" for e in physical):
                # Shifting S also moves the end of the prospective branch.
                # Its affine coefficients change at every material edge.
                stop = at + timedelta(seconds=ROUTINE_OFF_SECONDS + STOP_CONFIRM_SECONDS)
                edge = bisect_right(material, stop)
                if edge == len(material):
                    raise Miss("Missing prospective stop horizon")
                lower = max(lower, material[edge - 1] - stop)
                upper = min(upper, material[edge] - stop)
            for t in group:
                j = bisect_right(times, t) - 1
                if t in fixed or j in occupied:
                    raise Miss("Coupled or fixed waveform edge")
                # Adjacent free requests share a nonnegative duration
                # row. Their reference positions are not fixed anchors.
                if times[j - 1] not in group and times[j - 1] not in free_times:
                    lower = max(lower, times[j - 1] - t)
                if times[j + 1] not in group and times[j + 1] not in free_times:
                    upper = min(upper, times[j + 1] - t)
                owners[t] = at
            movable[at] = replace(w, earliest=at + lower, latest=at + upper)
            occupied.update(bisect_right(times, t) - 1 for t in group)
    times = sorted(points)
    src = Sources(req)
    raw = tuple(
        Interval(t, u, src.at("house", t), src.at("pv_ac", t), src.at("pv_dc", t))
        for t, u in zip(times, times[1:])
    )
    obs = req.observation
    periods = apply_requirements(raw, req.goals, obs, req.caps, req.policy)
    contacts = json.loads(req.execution_bytes)
    release = max(req.hold, instant(contacts["commitment_until"]))
    connected = tuple(p.start for p in req.connection)
    result = []
    wi = 0
    for s in periods:
        t = s.start
        while wave and wave[wi][1] <= t:
            wi += 1
        power = wave[wi][2] if wave else None
        eligible = (
            s.available
            and s.ev_state_known
            and obs.ev_phase_known
            and (not connected or bool(req.connection[bisect_right(connected, t) - 1].value))
        )
        if not wave:
            if t < release:
                power = 0.0
            for obligation in contacts["commitments"]:
                if instant(obligation["start"]) <= t < instant(obligation["end"]):
                    power = obligation["power_kw"]
        load = sum(curve.mean_kw(start, t, s.end, idle) for start, curve, idle in profiles)
        result.append(
            Span(s, load, src.at("purchase", t), src.at("sale", t), quarter(t, zone), power, eligible)
        )
    return result, movable, owners
