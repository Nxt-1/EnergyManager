"""Force-start contacts and the separate interrupted-start exposure."""

from __future__ import annotations

import json
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Iterable
from zoneinfo import ZoneInfo

from ..ev_timing import (
    RESTART_SETTLE_SECONDS,
    ROUTINE_OFF_SECONDS,
    STOP_CONFIRM_SECONDS,
    routine_off_remaining,
)
from .linear import Miss
from .replay import Candidate, Command, Replay
from .request import Event, QUARTER, Request, quarter
from .service import Scope

if TYPE_CHECKING:
    from .joint import Joint

RESPONSE = timedelta(seconds=STOP_CONFIRM_SECONDS)
RESTART = RESPONSE + timedelta(seconds=RESTART_SETTLE_SECONDS)


@dataclass(frozen=True, slots=True)
class Start:
    at: datetime
    hold: timedelta
    off: datetime
    power: float
    previous_stop: datetime | None
    entered: bool

    @property
    def end(self) -> datetime:
        return self.at + self.hold + RESPONSE


def contacts(req: Request, commands: tuple[Command, ...], events: Iterable[Event]) -> list[Start]:
    """The last target at an instant owns the next span, even at a due readback."""
    charger = json.loads(req.execution_bytes)["charger"]
    remaining = routine_off_remaining(req.start, charger)
    starts = []
    previous_stop = None
    times = [c.at for c in commands]
    active = None
    if remaining:
        amps = charger.get("current_a") or req.caps.minimum_current_a
        power = amps * req.observation.ev_phases * req.caps.voltage / 1000
        active = Start(
            req.start,
            timedelta(seconds=remaining),
            req.end,
            max(req.observation.ev_power_kw, power),
            None,
            True,
        )
    for event in events:
        if event.kind == "off":
            previous_stop = event.at
            if active:
                starts.append(
                    Start(
                        active.at, active.hold, event.at, active.power, active.previous_stop, active.entered
                    )
                )
                active = None
        elif event.kind == "start":
            command = commands[bisect_right(times, event.at) - 1]
            power = command.phases * command.amps * req.caps.voltage / 1000
            active = Start(
                event.at, timedelta(seconds=ROUTINE_OFF_SECONDS), req.end, power, previous_stop, False
            )
    if active:
        starts.append(active)
    return starts


def constrain(model: Joint, events: list[Event]) -> None:
    """Restrict the current event order only. A covering relaxation must stay unrestricted."""
    assert model.order
    req = model.req
    zone = ZoneInfo(req.policy.timezone)
    pieces = model.pieces
    times = [p.span.interval.start for p in pieces]
    manual = model.scope.manual if not model.scope.advisory else None
    efficiency = req.caps.ev_efficiency
    shifts, matrix = model.shifts, model.matrix

    def separate(left: datetime, right: datetime, wait: timedelta) -> None:
        lower = (left + wait - right).total_seconds()
        terms: dict[int, float] = {}
        if right in shifts:
            terms[shifts[right]] = 1.0
        if left in shifts:
            col = shifts[left]
            terms[col] = terms.get(col, 0.0) - 1.0
        minimum = sum(a * (matrix.lo[j] if a > 0 else matrix.hi[j]) for j, a in terms.items() if a)
        if minimum < lower:
            if not terms:
                raise Miss("Insufficient EV permission window")
            matrix.row(terms, lower)

    for start in contacts(req, model.order.commands, events):
        separate(start.at, start.off, start.hold)
        if start.previous_stop:
            separate(start.previous_stop, start.at, RESTART)
        if manual:
            if not manual.usable:
                raise Miss("EV start outside manual scope")
            separate(start.at, manual.end, start.hold)
        if start.end > req.end:
            raise Miss("Missing EV stop coverage")
        at = start.at
        index = bisect_right(times, at) - 1
        if not start.entered and not any(
            p.span.ev for p in pieces[index : bisect_right(times, start.off - timedelta(microseconds=1))]
        ):
            raise Miss("New EV start without delivery")
        energy = start.power * (start.end - at).total_seconds() / 3600 * efficiency
        # At S the prospective branch replaces future nominal charging.
        limit = min(req.caps.ev_capacity_kwh, manual.ceiling) if manual else req.caps.ev_capacity_kwh
        if index:
            limit += sum(g.withdrawal(req.policy) for g in req.goals if g.deadline == times[index])
            stock = pieces[index - 1].ev_stock
            matrix.hi[stock] = min(matrix.hi[stock], limit - energy)
            if matrix.hi[stock] < matrix.lo[stock]:
                raise Miss("EV start exceeds capacity")
        elif req.observation.ev_kwh + energy > limit:
            raise Miss("EV start exceeds opening capacity")
        if manual:
            matrix.row({p.columns[0]: efficiency for p in pieces[:index]}, 0.0, manual.allowance - energy)
        # Within this order each moving exposure endpoint stays in its own
        # material interval. Prefix imports remain joint LP decisions.
        q = quarter(at, zone)
        while q < start.end:
            boundary = min(q + QUARTER, req.end)
            prefix = req.observation.quarter_import_kwh if q <= req.start else 0.0
            terms = {}
            fixed = prefix
            first = max(0, bisect_right(times, q) - 1)
            for i in range(first, len(pieces)):
                part = pieces[i]
                span = part.span
                a = span.interval
                if a.start >= boundary:
                    break
                if a.end <= at:
                    terms[part.columns[1]] = 1.0
                    continue
                left = max(at, a.start)
                if a.start < at:
                    if part.duration is not None:
                        raise Miss("Moving prefix crosses EV start")
                    terms[part.columns[1]] = (at - a.start) / (a.end - a.start)
                load = a.house_kw + span.appliance - a.pv_ac_kw
                exposed = max(0.0, load + start.power)
                passive = max(0.0, load)
                overlap = max(0.0, (min(a.end, start.end) - left).total_seconds())
                if overlap and exposed > req.caps.grid_connection_kw + 1e-9:
                    raise Miss("Instantaneous EV start exposure")
                fixed += (passive * (a.end - left).total_seconds() + (exposed - passive) * overlap) / 3600
                if at in shifts:
                    col = shifts[at]
                    if left == at:
                        terms[col] = terms.get(col, 0.0) - exposed / 3600
                    if a.start < start.end <= a.end:
                        terms[col] = terms.get(col, 0.0) + (exposed - passive) / 3600
            available = model.caps[q] - fixed
            if available < -1e-9 and not terms:
                raise Miss("Insufficient EV start quarter")
            if sum(v * (matrix.hi[j] if v > 0 else matrix.lo[j]) for j, v in terms.items() if v) > available:
                matrix.row({j: -v for j, v in terms.items()}, -available)
            q += QUARTER


def check_starts(
    req: Request,
    candidate: Candidate,
    trace: Replay,
    scope: Scope,
    caps: dict[datetime, float],
    *,
    expiry: datetime | None = None,
    passive: float = 0.0,
    surviving: float = 0.0,
) -> None:
    """Reconstruct each alternative from dispatch, without native rows or credited contingency energy."""
    from .chronology import Sources

    starts = contacts(req, candidate.commands, trace.events)
    if not starts:
        return
    src = Sources(req)
    zone = ZoneInfo(req.policy.timezone)
    manual = scope.manual if not scope.advisory else None
    times = [s.start for s in trace.segments]
    charged = [0.0]
    for s in trace.segments:
        charged.append(
            charged[-1] + s.ev_kw * (s.end - s.start).total_seconds() * req.caps.ev_efficiency / 3600
        )
    for start in starts:
        if (
            start.off < start.at + start.hold
            or start.end > req.end
            or start.previous_stop
            and start.at < start.previous_stop + RESTART
        ):
            raise Miss("Invalid executable EV permission window")
        index = bisect_right(times, start.at) - 1
        if not start.entered and not any(
            s.ev_kw
            for s in trace.segments[index : bisect_right(times, start.off - timedelta(microseconds=1))]
        ):
            raise Miss("New EV start without delivery")
        amount = start.power * (start.end - start.at).total_seconds() * req.caps.ev_efficiency / 3600
        stock = (
            req.observation.ev_kwh
            + charged[index]
            - sum(g.withdrawal for g in trace.checkpoints if g.at <= start.at)
        )
        if stock + amount > req.caps.ev_capacity_kwh + 1e-9:
            raise Miss("Uncovered EV start capacity")
        if manual and (
            not manual.usable
            or start.at + start.hold > manual.end
            or stock + amount > manual.ceiling + 1e-9
            or charged[index] + amount > manual.allowance + 1e-9
        ):
            raise Miss("Uncovered manual EV start")
        q = quarter(start.at, zone)
        while q < start.end:
            energy = req.observation.quarter_import_kwh if q <= req.start else 0.0
            spent = energy
            check_expiry = expiry is not None and q <= expiry < q + QUARTER
            for i in range(max(0, bisect_right(times, q) - 1), len(times)):
                seg = trace.segments[i]
                if seg.start >= q + QUARTER:
                    break
                if seg.end <= start.at:
                    power = candidate.dispatch[seg.dispatch_index].import_kw
                else:
                    power = src.at("house", seg.start) + seg.appliance_kw - src.at("pv_ac", seg.start)
                    if seg.start < start.end:
                        peak = max(0.0, power + start.power)
                        if peak > req.caps.grid_connection_kw + 1e-9:
                            raise Miss("Uncovered instantaneous EV load")
                        duration = (min(seg.end, start.end) - seg.start).total_seconds()
                        energy += (peak - max(0.0, power)) * duration / 3600
                        if check_expiry and expiry and seg.start < expiry:
                            spent += (
                                (peak - max(0.0, power))
                                * (min(seg.end, start.end, expiry) - seg.start).total_seconds()
                                / 3600
                            )
                energy += max(0.0, power) * (seg.end - seg.start).total_seconds() / 3600
                if check_expiry and expiry and seg.start < expiry:
                    spent += max(0.0, power) * (min(seg.end, expiry) - seg.start).total_seconds() / 3600
            if q not in caps or energy > caps[q] + 1e-9:
                raise Miss("Uncovered EV start quarter")
            if check_expiry and energy > max(spent + passive, surviving) + 1e-9:
                raise Miss("Expired EV start coverage")
            q += QUARTER
