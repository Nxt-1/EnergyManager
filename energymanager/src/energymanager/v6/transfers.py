"""Bounded EV order proposals. All dispatch and authority must be established afresh."""

from __future__ import annotations

import json
from bisect import bisect_right
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from fractions import Fraction
from math import ceil, lcm

from ..domain import instant
from ..ev_power import expected_kw
from ..ev_timing import RESTART_SETTLE_SECONDS, SAME_PHASE_START_DELIVERY_SECONDS, STOP_CONFIRM_SECONDS
from .chronology import Order, Sources
from .replay import Candidate, Command, _waveform
from .request import Request

MICROSECOND = timedelta(microseconds=1)
GUIDE_DEFICIT = Fraction("1e-10")
MAX_DEFICIT = Fraction("1e-9")


@dataclass(frozen=True)
class Margin:
    at: datetime
    surplus: Fraction
    headroom: Fraction


class Delivery:
    """Count exact power × microseconds for transfers between different settings."""

    def __init__(self, req: Request, commands: tuple[Command, ...]) -> None:
        # Calibrated levels have 0.1 W resolution. The nominal model uses
        # one ampere at its configured voltage, including fractional volts.
        watts = Fraction(1, 10) if req.caps.ev_power_profile else Fraction(str(req.caps.voltage))
        self.kw_per_unit = float(watts / 1000)
        self.unit = watts * Fraction(str(req.caps.ev_efficiency)) / 3_600_000_000_000
        self.spans = [
            (start, end, self.units(power))
            for start, end, power in _waveform(req, commands, [])
            if power
        ]
        self.total = self.area(req.end)
        self.margins: list[Margin] = []
        opening = Fraction(str(req.observation.ev_kwh))
        capacity = Fraction(str(req.caps.ev_capacity_kwh))
        deadlines = {g.deadline for g in req.goals if req.start < g.deadline <= req.end}
        for at in sorted(deadlines | {req.end}):
            goals = [g for g in req.goals if g.deadline == at]
            withdrawal = sum((Fraction(str(g.withdrawal(req.policy))) for g in goals), Fraction())
            target = max([withdrawal, *(Fraction(str(g.target(req.caps, req.policy))) for g in goals)])
            stock = opening + self.area(at) * self.unit
            self.margins.append(Margin(at, stock - target, capacity - stock))
            opening -= withdrawal

    def units(self, kw: float) -> int:
        return round(kw / self.kw_per_unit)

    def area(self, at: datetime) -> int:
        return sum(
            units * ((min(end, at) - start) // MICROSECOND) for start, end, units in self.spans if start < at
        )

    def acceptable(self) -> bool:
        return all(m.surplus >= -GUIDE_DEFICIT and m.headroom >= 0 for m in self.margins)

    def preferred_surplus(self, req: Request) -> list[tuple[datetime, int]]:
        work = json.loads(req.work_bytes)
        lead = req.policy.completion_margin_minutes
        if not work or "closed_at" in work or not work.get("tranches") or lead <= 0:
            return []
        earned = Fraction(str(work["earned_kwh"]))
        result = []
        for tranche in work["tranches"]:
            at = instant(tranche["reference_deadline"]) - timedelta(minutes=lead)
            if (
                max(req.start, instant(tranche["released_at"]))
                <= at
                <= min(req.end, instant(tranche["deadline"]))
            ):
                required = Fraction(str(tranche["through_kwh"])) - earned
                result.append((at, max(0, self.area(at) - ceil(required / self.unit))))
        return result


def defer_opening(req: Request, candidate: Candidate) -> Order | None:
    commands = candidate.commands
    if len(commands) < 4 or req.hold > req.start or req.appliances or candidate.starts:
        return None
    first, stop = commands[:2]
    charger = json.loads(req.execution_bytes)["charger"]
    if (
        not first.amps
        or first.at != req.start
        or stop.amps
        or first.phases != charger.get("phase")
        or abs(req.observation.ev_power_kw) >= 0.1
        or charger.get("force") == 2
        or charger.get("allowed")
        or any(charger.get(k) for k in ("pending", "phase_committed", "phase_restart", "start_requested_at"))
    ):
        return None
    rows = candidate.dispatch
    begin = next((row for row in rows if row.ev_kw), None)
    opening_kw = expected_kw(req.caps, first.phases, first.amps)
    if (
        not begin
        or begin.start >= stop.at
        or begin.export_kw > 0
        or abs(begin.ev_kw - opening_kw) > 1e-9
    ):
        return None

    delivery = Delivery(req, commands)
    opening = delivery.units(opening_kw)
    preferred = delivery.preferred_surplus(req)
    # Reserve enough whole opening microseconds to avoid reproducing a rounded capacity overshoot.
    excess = max(Fraction(), -min(m.headroom for m in delivery.margins))
    if excess > MAX_DEFICIT:
        return None
    trim = ceil(excess / (opening * delivery.unit))
    times = [row.start for row in rows]
    prices = Sources(req)
    separation = timedelta(seconds=STOP_CONFIRM_SECONDS + RESTART_SETTLE_SECONDS)
    peers = []
    for i, cmd in enumerate(commands):
        if i <= 1 or cmd.amps:
            continue
        j = bisect_right(times, cmd.at) - 1
        if j < 1 or rows[j].start != cmd.at:
            continue
        power = expected_kw(req.caps, commands[i - 1].phases, commands[i - 1].amps)
        tail = delivery.units(power)
        if not tail or abs(rows[j - 1].ev_kw - power) > 1e-9 or rows[j].export_kw < power:
            continue
        if prices.at("sale", cmd.at) >= prices.at("purchase", begin.start):
            continue
        until = min([rows[j].end, *(m.at for m in delivery.margins if m.at >= cmd.at)])
        if i + 1 < len(commands):
            until = min(until, commands[i + 1].at - separation)
        gross = min(
            ((stop.at - begin.start) // MICROSECOND) * opening,
            ((until - cmd.at) // MICROSECOND) * tail,
            *(m.surplus // delivery.unit for m in delivery.margins if m.at <= cmd.at),
        )
        limit = min([gross, *(spare - trim * opening for at, spare in preferred if at < until)])
        step = lcm(opening, tail)
        amount = limit // step * step
        if amount > 0:
            peers.append((gross, amount, i, tail))
    if not peers:
        return None

    _, amount, index, tail = max(peers)
    moved = list(commands)
    moved[index] = replace(moved[index], at=moved[index].at + MICROSECOND * (amount // tail))
    transfer_end = moved[index].at
    edge = begin.start + MICROSECOND * (amount // opening + trim)
    if edge == stop.at:
        moved[:2] = [replace(first, phases=0, amps=0)]
    elif edge < stop.at:
        start = edge - timedelta(seconds=SAME_PHASE_START_DELIVERY_SECONDS)
        if start <= req.start:
            return None
        moved[:1] = [Command("defer", req.start, 0, 0), replace(first, at=start)]
    else:
        return None
    proposal = Order(tuple(moved), candidate.starts)
    shifted = Delivery(req, proposal.commands)
    if shifted.total != delivery.total - trim * opening or not shifted.acceptable():
        return None
    if any(shifted.area(at) < delivery.area(at) - spare for at, spare in preferred if at < transfer_end):
        return None
    return proposal


def adjacent_tail(commands: tuple[Command, ...]) -> int | None:
    if not commands or commands[-1].amps:
        return None
    index = max((i for i, c in enumerate(commands[:-1]) if not c.amps), default=-1) + 1
    run = commands[index:-1]
    if not index or len(run) < 5 or len({c.phases for c in run}) != 1:
        return None
    return index if max(c.amps for c in run) - min(c.amps for c in run) == 1 else None


def peak_order(req: Request, order: Order, guide: Candidate, required_kwh: float) -> Order | None:
    """Offer one fixed order from a mobile guide, before the conditional proof."""
    commands = guide.commands
    index = adjacent_tail(commands)
    if index is None or not order.windows:
        return None
    delivery = Delivery(req, commands)
    if not any(-MAX_DEFICIT <= m.surplus < -GUIDE_DEFICIT for m in delivery.margins):
        return None
    windows = {w.identity: w for w in order.windows}
    adjusted: set[str] = set()
    for k, margin in enumerate(delivery.margins):
        if margin.at > commands[-2].at:
            break
        if delivery.margins[k].surplus >= 0:
            continue
        if delivery.margins[k].surplus < -MAX_DEFICIT or len(adjusted) >= 3:
            return None
        for i, cmd in enumerate(commands[1:-1], 1):
            window = windows.get(cmd.identity)
            later = cmd.at + MICROSECOND
            if (
                cmd.amps
                or cmd.identity in adjusted
                or not window
                or cmd.at < window.earliest
                or later > min(margin.at, window.latest)
                or later >= commands[i + 1].at
            ):
                continue
            trial = commands[:i] + (replace(cmd, at=later),) + commands[i + 1 :]
            shifted = Delivery(req, trial)
            if shifted.area(margin.at) > delivery.area(margin.at):
                commands, delivery = trial, shifted
                adjusted.add(cmd.identity)
                break
        else:
            return None

    # The adjacent settings can have a different power increment at each amp.
    first, last = commands[index], commands[-1]
    low = min(c.amps for c in commands[index:-1])
    prefix = commands[:index]
    base = Delivery(req, prefix + (replace(first, amps=low), last))
    upper = Fraction(str(required_kwh)) // base.unit
    increment = expected_kw(req.caps, first.phases, low + 1) - expected_kw(req.caps, first.phases, low)
    duration = (upper - base.total) // base.units(increment)
    begin = next((at for at, _, _ in base.spans if at >= first.at), None)
    if begin is None or duration <= 0 or duration >= (last.at - begin) // MICROSECOND:
        return None
    switch = replace(commands[index + 1], amps=low, at=begin + duration * MICROSECOND)
    fixed = prefix + (replace(first, amps=low + 1), switch, last)
    final = Delivery(req, fixed)
    if final.total > upper or not final.acceptable():
        return None
    return Order(fixed, guide.starts)
