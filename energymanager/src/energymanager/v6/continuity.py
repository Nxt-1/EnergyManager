"""Bounded same-delivery alternatives for an independently checked EV schedule."""

from __future__ import annotations

import json
from bisect import bisect_right
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import groupby, islice
from math import fsum

from ..domain import instant
from ..ev_power import expected_kw
from .chronology import Order, Sources, Starts
from .evaluation import Verified
from .linear import Miss
from .proposals import compress, placements
from .replay import Candidate, Replay, _waveform, replay
from .request import Request
from .scheduling import endpoint, plausible_supply
from .service import entry


@dataclass(frozen=True)
class Group:
    start: datetime
    end: datetime
    latest: datetime
    active: bool
    runs: int
    earliest: datetime


def groups(req: Request, tape: Candidate, trace: Replay, whole: bool, *, singles: bool = False) -> list[Group]:
    """Use availability episodes and ON targets, including zero-power phase preparation."""
    commands = tape.commands
    times = [c.at for c in commands]
    execution = json.loads(req.execution_bytes)
    release, _ = entry(req)
    for commitment in execution["commitments"]:
        release = max(release, instant(commitment["end"]))
    active = req.observation.ev_power_kw > 0 or execution["charger"].get("phase_committed", False)
    cuts = [g.deadline for g in req.goals if g.kind == "trip" or not whole]
    result = []
    for available, episode in groupby(trace.segments, key=lambda row: row.available):
        if not available:
            continue
        spans = list(episode)
        end = spans[-1].end
        if end <= release:
            continue
        openings = []
        for on, block in groupby(
            spans, key=lambda row: bool(commands[bisect_right(times, row.start) - 1].amps)
        ):
            rows = list(block)
            if on and rows[-1].end > release:
                openings.append((max(release, rows[0].start), rows[-1].end))
        current: list[Group] = []
        for left, right in openings:
            if (
                current
                and (whole or left - current[-1].end <= timedelta(hours=3))
                and not any(current[-1].end <= t <= left for t in cuts)
            ):
                old = current.pop()
                current.append(Group(old.start, right, end, old.active, old.runs + 1, old.earliest))
            else:
                entered = not current and active and spans[0].start == req.start
                earliest = max(release, current[-1].end if current else spans[0].start)
                earliest = max([earliest, *(t for t in cuts if t <= left)])
                current.append(Group(release if entered else left, right, end, entered, 1, earliest))
        for index, group in enumerate(current):
            if not singles and group.runs < 2 and not (group.active and openings[0][0] > release):
                continue
            limit = current[index + 1].start if index + 1 < len(current) else end
            latest = min((g.deadline for g in req.goals if group.end <= g.deadline < limit), default=limit)
            result.append(Group(group.start, group.end, latest, group.active, group.runs, group.earliest))
    return result


class Continuity:
    def __init__(self, req: Request, kept: Verified, available: Callable[[], bool]):
        self.req = req
        self.kept = kept
        self.available = available
        self.sources = Sources(req)
        self.rows = kept.candidate.dispatch
        self.original = {c.at: (c.phases, c.amps) for c in kept.candidate.commands}
        self.trace = replay(req, req, kept.candidate)
        self.short = groups(req, kept.candidate, self.trace, False)

    def energy(self, at: datetime) -> float:
        return fsum((min(at, x.end) - x.start).total_seconds() * x.ev_kw for x in self.rows if x.start < at)

    def estimate(self, start: datetime, seconds: float, power: float) -> float:
        end = start + timedelta(seconds=seconds)
        caps = self.req.caps
        src = self.sources
        cost = 0.0
        for row in self.rows:
            if row.start >= end:
                break
            if row.end <= start:
                continue
            t = row.start
            pv = src.at("pv_ac", t) + min(
                caps.ac_discharge_kw, caps.ac_discharge_efficiency * src.at("pv_dc", t)
            )
            local = max(0.0, min(power, pv - src.at("house", t)))
            cost += (min(end, row.end) - max(start, t)).total_seconds() * (
                local * src.at("sale", t) + (power - local) * src.at("purchase", t)
            )
        return cost

    def fit(
        self, group: Group, edits: dict[datetime, tuple[int, int]], mode: str, edge: datetime | None
    ) -> bool:
        req = self.req
        caps = req.caps
        left, right = group.start, group.end
        volume = self.energy(right) - self.energy(left)
        if volume <= 0:
            return False
        duration = (right - left).total_seconds()
        powers = sorted(
            (expected_kw(caps, p, a), p, a)
            for p in caps.phases
            for a in range(caps.minimum_current_a, caps.maximum_current_a + 1)
        )
        # Reserve a rough startup/ramp allowance for placement only. The shared
        # forecast determines whether the requested energy actually fits.
        kw, phase, amps = next((x for x in powers if x[0] * max(0, duration - 100) >= volume), powers[-1])
        slack = max(0.0, duration - volume / kw - 100)
        start = left
        limit = right
        if edge is not None and left <= edge < group.latest:
            start = edge
            limit = group.latest
        elif mode == "centre":
            start += timedelta(seconds=slack / 2)
        elif mode == "price" and slack:
            options = (left + timedelta(seconds=slack * i / 8) for i in range(9))
            start = min(
                options,
                key=lambda t: (
                    self.estimate(t, duration - slack, kw),
                    abs((t - left).total_seconds() - slack / 2),
                ),
            )
        prefix = {t: pair for t, pair in edits.items() if t < left}
        prefix[left] = (0, 0)
        prefix[start] = (phase, amps)
        amount = self.energy(right) * caps.ev_efficiency / 3600
        if mode != "align" and any(
            g.at >= right and g.stock is not None and abs(g.stock - g.target) < 1e-8
            for g in self.kept.audit.goals
        ):
            amount += 1e-9
        stock = (
            req.observation.ev_kwh
            + amount
            - sum(g.withdrawal(req.policy) for g in req.goals if req.start < g.deadline < right)
        )
        ceiling = min(
            (caps.ev_capacity_kwh, caps.ev_capacity_kwh * req.policy.normal_soc_percent / 100),
            key=lambda x: abs(stock - x),
        )
        capped = 0 < stock - ceiling < 1e-8
        if capped:
            amount -= stock - ceiling + 1e-12

        def fitted() -> datetime | None:
            order = endpoint(req, prefix, (), limit, amount, capped=capped)
            if not order:
                return None
            last = order.commands[-1]
            return req.end if last.amps else last.at

        stop = fitted()
        if mode == "align" and stop and stop < right:
            # Keep shared support until the original end, including startup.
            prefix.pop(start)
            prefix[left] = (0, 0)
            start += right - stop
            prefix[start] = (phase, amps)
            stop = fitted()
        if not stop or not start < stop <= limit:
            return False
        for t in tuple(edits):
            if left <= t <= right:
                del edits[t]
        edits.update(prefix)
        if stop < req.end and stop not in edits:
            edits[stop] = (0, 0)
        return True

    def proposals(
        self, support: bool, note: Callable[[str], None]
    ) -> Iterator[tuple[str, Order]]:
        req = self.req
        starts = self.kept.candidate.starts

        def strategies() -> Iterator[tuple[str, datetime | None]]:
            if support:
                yield "align", None
            yield "price", None
            if any(g.active for g in self.short):
                yield "continue", None
            priority = self.kept.audit.priority
            if priority:
                for t, _ in priority.prefixes:
                    if any(g.start < t < g.latest for g in self.short):
                        yield "recovery", t
                        break
            for job in req.appliances:
                begin = dict(starts)[job.identity]
                for seconds, _ in reversed(job.points):
                    t = begin + timedelta(seconds=seconds)
                    if any(g.start < t < g.latest for g in self.short):
                        yield "load", t
            yield "centre", None
            yield "early", None

        seen = {compress(self.original, starts, {})}
        for mode, edge in strategies():
            if not self.available():
                return
            selected = groups(req, self.kept.candidate, self.trace, True) if mode == "early" else self.short
            edits = self.original.copy()
            changed = False
            for group in selected:
                if not self.available():
                    return
                try:
                    proposed = edits.copy()
                    if self.fit(group, proposed, mode, edge):
                        if (
                            len(selected) > 1
                            and req.appliances
                            and not plausible_supply(req, compress(proposed, starts, {}))
                        ):
                            note(mode + " retained blocked group")
                            continue
                        edits = proposed
                        changed = True
                    else:
                        note(mode + " skipped group")
                except (ValueError, Miss) as err:
                    note(mode + " " + str(err))
            if not changed:
                continue
            try:
                order = compress(edits, starts, {})
                wave = _waveform(req, order.commands, [])
                for at in [
                    req.end,
                    *(
                        g.deadline
                        for g in req.goals
                        if g.kind == "trip" and req.start < g.deadline <= req.end
                    ),
                ]:
                    delivered = fsum((min(at, b) - a).total_seconds() * kw for a, b, kw in wave if a < at)
                    if abs(delivered - self.energy(at)) * req.caps.ev_efficiency / 3600 > 1e-8:
                        raise Miss("changed departure or terminal delivery")
                for jobs in self.placements(starts):
                    if not self.available():
                        return
                    attempt = Order(order.commands, jobs)
                    if attempt in seen:
                        note(mode + " duplicate")
                        break
                    seen.add(attempt)
                    if req.appliances and not plausible_supply(req, attempt):
                        note(mode + " supply screen")
                        continue
                    yield mode, attempt
                    break
            except (Miss, ValueError) as err:
                note(mode + " " + str(err))

    def placements(self, starts: Starts) -> Iterator[Starts]:
        if not self.req.appliances:
            yield starts
            return
        # Keep the retained placement even when the Cartesian product is large.
        legal = list(islice(placements(self.req, executable=True), 8))
        if legal and all(t >= first for (_, t), (_, first) in zip(starts, legal[0], strict=True)):
            yield starts
        yield from (jobs for jobs in legal if jobs != starts)
