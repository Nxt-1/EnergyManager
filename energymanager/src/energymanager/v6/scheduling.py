"""Bounded physical proposal screens. Only verified joint results may leave search."""

from __future__ import annotations

import json
from math import ceil
from itertools import groupby, product
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from time import monotonic
from zoneinfo import ZoneInfo

from ..ev_power import bracket_amps, expected_kw, exposure_kw
from ..ev_timing import ROUTINE_OFF_SECONDS, SAME_PHASE_START_DELIVERY_SECONDS, STOP_CONFIRM_SECONDS

from .chronology import Order, Sources, Starts, Window, timeline
from .evaluation import Verified
from .joint import Joint
from .linear import Miss
from .proposals import compress
from .replay import _waveform
from .request import QUARTER, Event, Request, envelope, quarter
from .service import Proof, Scope, entry, idle_commands


def conflict(req: Request, deadline: float) -> Proof | None:
    """Necessary conditions using every legal start, even when starts interact.
    Independently minimizing each job's overlap only relaxes the joint problem."""
    if not req.appliances:
        return None
    queued = [a for a in req.appliances if not a.actual_start]
    for a in queued:
        earliest = max(req.start, req.hold, a.ready)
        if not a.asap and earliest + timedelta(seconds=a.mean_seconds) > a.deadline:
            return Proof(
                "mean_finish",
                a.identity,
                a.deadline,
                (a.deadline - earliest).total_seconds(),
                a.mean_seconds,
                req.digest,
            )
    if not queued or not req.observation.ev_state_known:
        return None
    src = Sources(req)
    c = req.caps
    external = Scope.capture(req).terminal_unknown
    for goal in req.goals:
        if external and goal.deadline > external:
            continue
        end = goal.deadline
        if not req.start < end <= req.end:
            continue
        required = (
            goal.target(c, req.policy)
            - req.observation.ev_kwh
            + sum(g.withdrawal(req.policy) for g in req.goals if req.start < g.deadline < end)
        )
        if required <= 0:
            continue
        # A later EV-only contradiction is a service shortfall, not proof
        # of competition. Require the queued demand to separate the bound.
        cuts = sorted(
            {req.start, end, *(p.start for s in req.series for p in s.periods if req.start < p.start < end)}
        )
        supply = sum(
            (b - a).total_seconds()
            / 3600
            * (c.grid_connection_kw + c.ac_discharge_kw + src.at("pv_ac", a) - src.at("house", a))
            for a, b in zip(cuts, cuts[1:])
        )
        flexible = 0.0
        for job in req.appliances:
            if monotonic() >= deadline:
                raise Miss("Conflict screen cutoff")
            domain = job.starts(req.start, req.end, req.hold, req.opportunities)
            if not domain:
                return None
            curve = job.curve()
            energy = (
                min(curve.mean_kw(t, req.start, end, job.standby_w) for t in domain)
                * (end - req.start).total_seconds()
                / 3600
            )
            if job.actual_start:
                supply -= energy
            else:
                flexible += energy
        if supply * c.ev_efficiency >= required and (supply - flexible) * c.ev_efficiency < required - 1e-9:
            return Proof(
                "competing_load", goal.id, end, (supply - flexible) * c.ev_efficiency, required, req.digest
            )
    return None


def crossing_orders(req: Request, order: Order, end: datetime) -> Iterator[Order]:
    """Try a later opening around an imminent load change or meter reset."""
    release, opening = entry(req)
    if opening[0] or release >= end:
        return
    on = next((c for c in order.commands if c.amps), None)
    if not on or on.at != release or on.phases != req.observation.ev_phases:
        return
    # The measured level that covers a short deadline can finish before a
    # concurrent appliance, expiring their shared grant. Also try the same
    # block ending at the deadline. The usual proof checks both endpoints.
    if req.caps.ev_power_profile and order.starts and len(order.commands) == 2:
        off = order.commands[-1]
        if not off.amps and off.at < end:
            delayed = end - (off.at - on.at)
            yield compress({req.start: (0, 0), delayed: (on.phases, on.amps), end: (0, 0)}, order.starts, {})
    events: list[Event] = []
    _waveform(req, order.commands, events)
    first = next((e.at for e in events if e.kind == "start"), None)
    if not first:
        return
    delivery = timedelta(seconds=SAME_PHASE_START_DELIVERY_SECONDS)
    exposure = timedelta(seconds=ROUTINE_OFF_SECONDS + STOP_CONFIRM_SECONDS)
    boundaries = {quarter(first, ZoneInfo(req.policy.timezone)) + QUARTER, end}
    boundaries.update(e.at for e in req.events)
    boundaries.update(p.start for source in req.series for p in source.periods)
    positions = dict(order.starts)
    boundaries.update(positions[j.identity] + timedelta(seconds=offset)
                      for j in req.appliances for offset, _ in j.points)
    edges = [t for t in boundaries if first < t <= first + exposure]
    if not edges:
        return
    last = min(max(edges), end - delivery)
    cuts = sorted({first, last, *(t - dt for t in boundaries for dt in (timedelta(), exposure, delivery)
                                  if first < t - dt < last)})
    for left, right in zip(cuts, cuts[1:]):
        if right <= first:
            continue
        mid = left + (right - left) / 2
        for at in (mid, right):
            edits = {req.start: (0, 0), at: (on.phases, on.amps)}
            if end < req.end:
                edits[end] = (0, 0)
            sibling = compress(edits, order.starts, {})
            if left < at < right:
                yield replace(sibling, windows=(Window(sibling.commands[1].identity, left, right),))
            elif at == right:
                yield sibling


def steady(req: Request, starts: Starts, partial: bool) -> Iterator[Order]:
    """Whole-current siblings from actual release and later service opportunities."""
    c = req.caps
    release, _ = entry(req)
    yield Order(idle_commands(req), starts)
    goals = sorted({g.deadline for g in req.goals if req.start < g.deadline <= req.end})
    if not goals:
        return
    # Test the end of forecast uncertainty before exhaustively trying dense
    # sample edges. Keep the actual release and all earlier obligations intact.
    openings = [release]
    margins = req.headroom()
    if margins and not partial:
        delayed = max(margins) + QUARTER
        if release < delayed < goals[0]:
            openings.append(delayed)
    # A single steady block may cross a departure. Propose the successive
    # cumulative deficits on connected spans, still subject to full joint LP2.
    if not partial and len(goals) > 1:
        needs = envelope(req.goals, req.start, req.end, req.observation.ev_kwh, c, req.policy)
        for opening, phase in product(openings, c.phases):
            edits = {x.at: (x.phases, x.amps) for x in idle_commands(req)}
            proposal = None
            previous = req.start
            for index, (due, total) in enumerate(needs):
                if index == 0 and len(needs) > 1:
                    total = min(
                        needs[-1][1],
                        max(
                            total,
                            c.ev_capacity_kwh * req.policy.normal_soc_percent / 100 - req.observation.ev_kwh,
                        ),
                    )
                returns = [
                    g.return_at
                    for g in req.goals
                    if g.return_at and previous <= g.deadline < due and g.return_at < due
                ]
                begin = max(opening, previous, *returns)
                if begin >= due:
                    proposal = None
                    break
                for current in range(c.minimum_current_a, c.maximum_current_a + 1):
                    edits[begin] = (phase, current)
                    proposal = endpoint(req, edits, starts, due, total, cover=True)
                    if proposal:
                        break
                if not proposal:
                    break
                edits = {x.at: (x.phases, x.amps) for x in proposal.commands}
                previous = due
            if proposal:
                yield proposal
    optimistic = (
        c.grid_connection_kw
        + c.ac_discharge_kw
        + max(p.value for s in req.series if s.kind == "pv_ac" for p in s.periods)
    )
    for end in goals if partial else reversed(goals):
        candidates = openings.copy()
        positions = dict(starts)
        edges = {
            positions[job.identity] + timedelta(seconds=offset)
            for job in req.appliances
            for offset, _ in job.points
        }
        edges.update(p.start for s in req.series for p in s.periods)
        edges.update(g.return_at for g in req.goals if g.return_at)
        if partial:
            edges.update(goals)
        edges.update(p.start for p in req.connection if p.value)
        candidates += sorted(t for t in edges if release < t < end)
        need = (
            max((g.target(c, req.policy) for g in req.goals if g.deadline == end), default=0.0)
            - req.observation.ev_kwh
            + sum(g.withdrawal(req.policy) for g in req.goals if req.start < g.deadline < end)
        )
        for t in candidates:
            if t >= end:
                continue
            for phase in c.phases:
                currents = range(c.minimum_current_a, c.maximum_current_a + 1)
                for amps in currents:
                    if partial:
                        # Even the most optimistic instantaneous source mix
                        # must support this steady power somewhere.
                        if phase * amps * c.voltage / 1000 > optimistic:
                            continue
                    edits = {**{c.at: (c.phases, c.amps) for c in idle_commands(req)}, t: (phase, amps)}
                    if end < req.end:
                        edits[end] = (0, 0)
                    if not partial:
                        if need <= 0:
                            continue
                        # First compatible bracket for this start. Full
                        # guidance and subsequent trials remain independent.
                        hours = (end - t).total_seconds() / 3600
                        if hours * expected_kw(c, phase, amps) * c.ev_efficiency < need:
                            continue
                        order = endpoint(req, edits, starts, end, need)
                        if order:
                            yield order
                            if t == release:
                                yield from crossing_orders(req, order, end)
                            break
                        continue
                    order = compress(edits, starts, {})
                    yield order
                    if t == release:
                        yield from crossing_orders(req, order, end)


def endpoint(
    req: Request,
    edits: dict[datetime, tuple[int, int]],
    starts: Starts,
    end: datetime,
    amount: float,
    *,
    capped: bool = False,
    cover: bool = False,
) -> Order | None:
    """Invert the shared trace on the first segment reaching the battery budget."""
    order = compress(edits, starts, {})
    total = 0.0
    for left, right, power in _waveform(req, order.commands, []):
        if left >= end:
            break
        if not power:
            continue
        seconds = (min(end, right) - left).total_seconds()
        rate = power * req.caps.ev_efficiency / 3600
        if total + rate * seconds >= amount - 1e-9:
            length = min(seconds, max(0.0, (amount - total) / rate))
            # The last executable microsecond may never enlarge a cap.
            stop = left + (
                timedelta(microseconds=int(length * 1_000_000))
                if capped
                else timedelta(microseconds=ceil(length * 1_000_000))
                if cover
                else timedelta(seconds=length)
            )
            if stop < req.hold:
                return None
            updates = {t: v for t, v in edits.items() if t < stop}
            if stop < req.end:
                updates[stop] = (0, 0)
            return compress(updates, starts, {})
        total += rate * seconds
    return None

def plausible_supply(req: Request, order: Order) -> bool:
    """Quickly exclude impossible placements before checking the full joint dispatch."""
    spans, _, _ = timeline(req, order.starts, order)
    c = req.caps
    # A low opening alone cannot rule out battery support after a refill.
    # The joint allocation checks the projected stock for the actual load.
    discharge = c.ac_discharge_kw
    if req.observation.ess_kwh < c.ess_automatic_kwh and Scope.capture(req).recovery:
        discharge = 0.0
    for s in spans:
        a = s.interval
        load = a.house_kw + s.appliance + exposure_kw(c, s.ev or 0.0) - a.pv_ac_kw
        output = max(discharge, min(c.ac_discharge_kw, a.pv_dc_kw * c.ac_discharge_efficiency))
        if load > c.grid_connection_kw + output + 1e-9 or (s.ev and not s.available):
            return False
    return True


def economic_orders(req: Request, starts: Starts, incumbent: Verified) -> Iterator[Order]:
    """Bounded economic comparisons alongside the guided block search.

    Reuse the hardware trace to price real alternatives near the lead,
    latest completion and forecast edges. Recheck the whole horizon.
    """
    yield Order(idle_commands(req), starts)
    release, entered = entry(req)
    c = req.caps
    due = sorted(
        (g.deadline, g.target(c, req.policy))
        for g in req.goals
        if release < g.deadline <= req.end and g.target(c, req.policy) > req.observation.ev_kwh
    )
    if not due:
        return
    end, target = due[0]
    amount = target - req.observation.ev_kwh
    edges = sorted({p.start for series in req.series for p in series.periods if release < p.start < end})
    for phase in c.phases:
        for amps in range(c.minimum_current_a, c.maximum_current_a + 1):
            hours = (end - release).total_seconds() / 3600
            if hours * expected_kw(c, phase, amps) * c.ev_efficiency < amount:
                continue
            edits = {req.start: entered, release: (phase, amps)}
            first = endpoint(req, edits, starts, end, amount)
            if not first:
                continue
            yield first
            finish = first.commands[-1].at if not first.commands[-1].amps else req.end
            length = finish - release
            lead = end - timedelta(minutes=req.policy.completion_margin_minutes)
            for at in dict.fromkeys(
                [end - length, lead - length, *edges[:2], *(e - length for e in edges[:2])]
            ):
                if release < at < end:
                    delayed = {
                        **{cmd.at: (cmd.phases, cmd.amps) for cmd in idle_commands(req)},
                        at: (phase, amps),
                    }
                    peer = endpoint(req, delayed, starts, end, amount)
                    if peer:
                        yield peer
            break

    # A lower measured level may require both sides of a price spike.
    # Compare finishing the split run at the required amount as well.
    if c.ev_power_profile and incumbent.audit.preferences.interruptions:
        needs = envelope(req.goals, req.start, req.end, req.observation.ev_kwh, c, req.policy)
        if needs and incumbent.audit.charged > needs[-1][1] + 1e-9:
            kept = incumbent.candidate
            schedule = {cmd.at: (cmd.phases, cmd.amps) for cmd in kept.commands}
            trimmed = endpoint(req, schedule, kept.starts, *needs[-1], cover=True)
            if trimmed:
                yield trimmed


def idle_application(req: Request) -> bool:
    """Only a genuinely new start depends on receiving this calculation."""
    execution = json.loads(req.execution_bytes)
    if not execution.get("capture", {}).get("application"):
        return False
    charger = execution["charger"]
    return not (entry(req)[1][1] or execution["commitments"] or charger.get("pending")
                or charger.get("allowed") or charger.get("phase_committed") or charger.get("force") == 2)


def ready_after_handover(req: Request) -> datetime:
    release = entry(req)[0]
    if not idle_application(req):
        return release
    return max(release, req.start + timedelta(seconds=req.policy.planning_budget_seconds))


def idle_opening(req: Request) -> datetime:
    """Prefer a real forecast edge the idle charger can still receive after handover."""
    ready = ready_after_handover(req)
    if ready == entry(req)[0]:
        return ready
    return min((p.start for s in req.series for p in s.periods if p.start >= ready), default=ready)


def opening_block(req: Request, proposal: Order, *, after_handover: bool = False) -> Order | None:
    """Replace a deficient first tranche, keeping the guided suffix available."""
    c = req.caps
    needs = envelope(req.goals, req.start, req.end, req.observation.ev_kwh, c, req.policy)
    if not needs:
        return None
    end, amount = needs[0]
    start, opening = entry(req)
    if after_handover:
        start = idle_opening(req)
    if end <= start or end >= req.end:
        return None
    delivered = sum(
        (min(b, end) - a).total_seconds() * x * c.ev_efficiency / 3600
        for a, b, x in _waveform(req, proposal.commands, [])
        if a < end
    )
    if delivered >= amount - 1e-9:
        return None
    suffix = {x.at: (x.phases, x.amps) for x in proposal.commands if x.at >= end}
    if not suffix:
        return None
    for phase in sorted(c.phases):
        for amp in range(c.minimum_current_a, c.maximum_current_a + 1):
            prefix = endpoint(
                req, {req.start: opening, start: (phase, amp)}, proposal.starts, end, amount, cover=True
            )
            if prefix:
                edits = {x.at: (x.phases, x.amps) for x in prefix.commands}
                return compress(edits | suffix, proposal.starts, {})
    return None


def service_windows(model: Joint, starts: Starts, powers: tuple[float, ...]) -> Order | None:
    """Propose every connected visit before searching individual blocks.

    Preserve the relaxed cumulative work at each disconnection. Bracket
    high-power quarter means with adjacent legal currents. Interior switch
    times are movable in their source cells. Only full joint replay can
    establish service, timing, dispatch or authority.
    """
    req = model.req
    c = req.caps
    release, opening = entry(req)
    goals = envelope(req.goals, req.start, req.end, req.observation.ev_kwh, c, req.policy)
    if len(goals) < 2:
        return None
    edits = {req.start: opening}
    windows: dict[datetime, tuple[datetime, datetime]] = {}
    total = 0.0
    for valid, group in groupby(
        zip(model.pieces, powers, strict=True), key=lambda pair: pair[0].span.available
    ):
        if not valid:
            continue
        cells = [
            (x.span.interval, power, x.span.quarter) for x, power in group if x.span.interval.start >= release
        ]
        if not cells:
            continue
        start = cells[0][0].start
        end = cells[-1][0].end
        total = min(goals[-1][1], total + sum(t.hours * y * c.ev_efficiency for t, y, _ in cells))
        checks = [(d, k) for d, k in goals if start < d < end]
        previous = sum(
            (b - a).total_seconds() * power * c.ev_efficiency / 3600
            for a, b, power in _waveform(req, compress(edits, starts, {}).commands, [])
        )
        if total <= previous + 1e-9:
            continue
        due = min([end] + [d for d, k in checks if k >= total - 1e-9])
        rate = max(
            (k - previous) * 3600 / (d - start).total_seconds() / c.ev_efficiency
            for d, k in [*checks, (due, total)]
        )
        phase = next(
            (x for x in sorted(c.phases) if expected_kw(c, x, c.maximum_current_a) >= rate), max(c.phases)
        )
        minimum_kw = expected_kw(c, phase, c.minimum_current_a)
        # A long sparse tail can follow the first checkpoint at minimum
        # current. Otherwise propose a single continuous block across it.
        edge = checks[0][0] if checks else due
        tail = (due - edge).total_seconds() * minimum_kw * c.ev_efficiency / 3600
        _, first_amp = bracket_amps(c, phase, rate)
        # With another checkpoint inside the visit and room to increase
        # current, try a steady setting before introducing repeated steps.
        steady_room = c.ev_power_profile is not None and bool(checks) and first_amp < c.maximum_current_a
        split = rate >= expected_kw(c, 1, c.minimum_current_a) and not steady_room
        if split and (not checks or tail >= total - checks[0][1]):
            for q, grp in groupby(cells, key=lambda x: x[2]):
                rows = [(t, y) for t, y, _ in grp if t.start < edge]
                if not rows:
                    break
                h = sum(t.hours for t, _ in rows)
                if phase > min(c.phases):
                    value = sum(t.hours * y for t, y in rows) / h
                else:
                    background = sum(t.hours * (t.house_kw - t.pv_ac_kw) for t, _ in rows) / h
                    value = max(0.0, min(rate, model.caps[q] * 4 + c.ac_discharge_kw - background))
                low, high = bracket_amps(c, phase, value)
                t = rows[0][0].start
                edits[t] = (phase, high) if high else (0, 0)
                if high > low:
                    lower_kw = expected_kw(c, phase, low)
                    delta = expected_kw(c, phase, high) - lower_kw
                    share = (value - lower_kw) / delta
                    if c.ev_power_profile and phase == 1 and not checks:
                        # If the two measured levels put the switch near the
                        # start, the first source cell alone can leave too
                        # little room for the next visit. Let the LP move a
                        # switch in the middle cell instead.
                        share = max(share, 0.5)
                    mid = t + timedelta(hours=h * share)
                    for cell, _ in rows:
                        if cell.start <= mid < cell.end:
                            if mid == cell.start:
                                mid = cell.start + (cell.end - cell.start) / 2
                            edits[mid] = (phase, low) if low else (0, 0)
                            windows[mid] = (cell.start, cell.end)
                            break
            if not checks:
                if due < req.end:
                    edits[due] = (0, 0)
                continue
            edits[edge] = (phase, c.minimum_current_a)
            proposal = endpoint(req, edits, starts, end, total, cover=True)
        else:
            proposal = None
            for amp in range(max(c.minimum_current_a, first_amp), c.maximum_current_a + 1):
                edits[start] = (phase, amp)
                proposal = endpoint(req, edits, starts, due, total, cover=True)
                if proposal:
                    break
        if not proposal:
            return None
        edits = {cmd.at: (cmd.phases, cmd.amps) for cmd in proposal.commands}
        stop = proposal.commands[-1].at
        for cell, _, _ in cells:
            if cell.start < stop < cell.end:
                windows[stop] = (cell.start, cell.end)
    order = compress(edits, starts, {})
    return replace(
        order,
        windows=tuple(Window(cmd.identity, *windows[cmd.at]) for cmd in order.commands if cmd.at in windows),
    )
