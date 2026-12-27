"""Joint starting points for appliance placements and disconnected charging opportunities."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from itertools import batched
from zoneinfo import ZoneInfo

from ..ev_power import exposure_kw
from .authority import existing_ledger
from .chronology import Order, Sources, Span, Starts, timeline
from .linear import Miss
from .preferences import pressure
from .proposals import compress, domains
from .replay import _waveform
from .request import QUARTER, Request, envelope, quarter
from .retiming import Offer, Setting, Targets, delivery, levels
from .scheduling import endpoint, idle_opening, ready_after_handover
from .service import idle_commands

Choices = list[tuple[str, tuple[datetime, ...]]]
Rank = tuple[float, float, float, float, float, float]


def ranked_starts(req: Request, order: Order, available: Callable[[], bool], *,
                  choices: Choices | None = None, limits: dict[datetime, float] | None = None) -> Iterator[Starts]:
    """Rank batches of legal placements without materializing the Cartesian product.

    Profile contacts are piecewise constant. Reuse each placement's sparse load
    across siblings and abandon overloaded branches even with full converter
    output. This is a proposal screen only. Ordinary search and proofs keep
    their original domains.
    """
    if choices is None:
        choices = domains(req, executable=True)
    if not choices or any(not times for _, times in choices):
        return
    if all(len(ts) == 1 for _, ts in choices) and order.starts:
        return
    profiles = {a.identity: (a.curve(), a.standby_w) for a in req.appliances}
    zone = ZoneInfo(req.policy.timezone)
    left = max(req.start, min(times[0] for _, times in choices))
    right = min(req.end, max(times[-1] + timedelta(seconds=profiles[k][0].times[-1]) for k, times in choices))
    # Include the whole affected quarters. Equal maximum peaks can differ in
    # how much import room is left across the other quarters.
    left = max(req.start, quarter(left, zone))
    right = min(req.end, quarter(right - timedelta(microseconds=1), zone) + QUARTER)
    caps_by_quarter = limits if limits is not None else dict(existing_ledger(req))
    prefix = req.observation.quarter_import_kwh if left == req.start else 0.0
    wave = _waveform(req, order.commands, [])
    times = [a for a, _, _ in wave]
    points = {left, right, *(a for a in times if left < a < right),
              *(p.start for s in req.series for p in s.periods if left < p.start < right)}
    contact = quarter(left, zone) + QUARTER
    while contact < right:
        points.add(contact)
        contact += QUARTER
    for key, starts in choices:
        for t in starts:
            if not available():
                return
            for offset in profiles[key][0].times:
                edge = t + timedelta(seconds=offset)
                if left < edge < right:
                    points.add(edge)
    edges = sorted(points)
    source, caps = Sources(req), req.caps
    base, spare, load = [], [], []
    hours, buckets, buy, sell = [], [], [], []
    for a, b in zip(edges, edges[1:]):
        if not available():
            return
        power = wave[bisect_right(times, a) - 1][2]
        house = source.at("house", a) - source.at("pv_ac", a)
        spare.append(caps.grid_connection_kw + caps.ac_discharge_kw - house - exposure_kw(caps, power))
        dc = min(caps.ac_discharge_kw, caps.ac_discharge_efficiency * source.at("pv_dc", a))
        base.append(house + power - dc)
        load.append(0.0)
        hours.append((b - a).total_seconds() / 3600)
        buckets.append(quarter(a, zone))
        buy.append(source.at("purchase", a))
        sell.append(source.at("sale", a))

    def rank() -> Rank:
        price = peak = excess = discharge = 0.0
        quarters = {buckets[0]: prefix}
        for i, kw in enumerate(load):
            net = base[i] + kw
            peak = max(peak, net)
            price += net * hours[i] * (buy[i] if net >= 0 else sell[i])
            excess += max(0.0, kw - spare[i]) * hours[i]
            # At equal forecast cost, avoid forcing the ESS to cover an
            # overlap just to stay within the physical connection limit.
            discharge += max(0.0, net - caps.grid_connection_kw) * hours[i]
            q = buckets[i]
            quarters[q] = quarters.get(q, 0.0) + max(0.0, net) * hours[i]
        weighted = pressure(quarters, caps_by_quarter, prefix)
        return (round(excess, 9), round(price, 9), round(discharge, 9),
                round(4 * max(quarters.values()), 9), round(peak, 9), round(weighted, 9))

    # Review the tightest domains first. Every appliance adds nonnegative
    # power including standby, so later placements cannot repair an overload.
    position = {t: i for i, t in enumerate(edges)}
    rows: list[tuple[str, list[tuple[datetime, list[tuple[int, float]]]]]] = []
    for key, starts in choices:
        profile, standby = profiles[key]
        options = []
        for t in starts:
            if not available():
                return
            first = position[max(left, t)] if not standby else 0
            last = position[min(right, t + timedelta(seconds=profile.times[-1]))] if not standby else len(load)
            draw = [(i, profile.mean_kw(t, edges[i], edges[i + 1], standby)) for i in range(first, last)]
            if order.windows or all(kw <= spare[i] + 1e-9 for i, kw in draw):
                options.append((t, draw))
        if not options:
            return
        rows.append((key, options))
    rows.sort(key=lambda row: (len(row[1]), row[0]))
    chosen: dict[str, datetime] = {}

    def walk(index: int) -> Iterator[tuple[Rank, Starts]]:
        if index == len(rows):
            selection = tuple((k, chosen[k]) for k, _ in choices)
            yield rank(), selection
            return
        key, options = rows[index]
        for t, draw in options:
            if not available():
                return
            if not order.windows and any(load[i] + kw > spare[i] + 1e-9 for i, kw in draw):
                continue
            chosen[key] = t
            for i, kw in draw:
                load[i] += kw
            yield from walk(index + 1)
            for i, kw in draw:
                load[i] -= kw

    # Limit sorting memory, never the number of placements that can be tried.
    for batch in batched(walk(0), 1024):
        # Try a different supply or cost profile before symmetric placements
        # with the same estimate. All tied placements remain available.
        used = {value for value, selection in batch if selection == order.starts}
        tied = []
        for value, selection in sorted(batch):
            if not available():
                return
            if selection == order.starts:
                continue
            if value in used:
                tied.append(selection)
                continue
            used.add(value)
            yield selection
        for selection in tied:
            if not available():
                return
            yield selection


def openings(req: Request, spans: list[Span], choices: Choices, power: float,
             release: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """Only immovable loads can force a gap before a placement has been chosen."""
    fixed = {k: ts[0] for k, ts in choices if len(ts) == 1}
    profiles = [(a.curve(), fixed[a.identity], a.standby_w) for a in req.appliances if a.identity in fixed]
    c = req.caps
    result: list[tuple[datetime, datetime]] = []
    for span in spans:
        p = span.interval
        if p.start >= end:
            break
        left, right = max(release, p.start), min(end, p.end)
        if right <= left or not span.available:
            continue
        required = exposure_kw(c, power) + p.house_kw + sum(
            curve.mean_kw(t, left, right, standby) for curve, t, standby in profiles
        )
        if required > p.pv_ac_kw + c.ac_discharge_kw + c.grid_connection_kw + 1e-9:
            continue
        if result and result[-1][1] == left:
            result[-1] = (result[-1][0], right)
        else:
            result.append((left, right))
    return result


def fill(req: Request, need: list[tuple[datetime, float]], windows: list[tuple[datetime, datetime]],
         setting: Setting, available: Callable[[], bool], *, early_from: int | None = None,
         delays: list[datetime] | None = None) -> Iterator[Order]:
    """Try charging just to a goal, front-loading for a later trip, or moving to a real edge."""
    end, target = need[-1]
    initial = {c.at: (c.phases, c.amps) for c in idle_commands(req)}

    def enough(edits: Targets, until: datetime) -> bool:
        wave = _waveform(req, compress(edits, (), {}).commands, [])
        return all(delivery(req, wave, t) + 1e-9 >= amount for t, amount in need if t <= until)

    def advance(i: int, done: float, edits: Targets) -> Iterator[tuple[int, float, Targets]]:
        a, b = windows[i]
        if not enough(edits, a):
            return
        future = [v for t, v in need if t > a and v > done + 1e-9]
        here = max((v for t, v in need if t <= b), default=0.0)
        early = early_from is not None and i >= early_from
        if here <= done + 1e-9 and not early:
            yield i + 1, done, edits
        starts = [a]
        if delays:
            starts.extend(t for t in delays if a < t < b)
        for start in starts:
            if not available():
                return
            prefix = {**edits, start: setting}
            try:
                possible = delivery(req, _waveform(req, compress(prefix, (), {}).commands, []), b)
            except (ValueError, Miss):
                continue
            quantities = [*future, min(target, possible)]
            if early:
                quantities.reverse()
            for amount in dict.fromkeys(quantities):
                if amount <= done + 1e-9 or amount < here - 1e-9 or amount > possible + 1e-9:
                    continue
                try:
                    order = endpoint(req, prefix, (), b, amount, cover=True)
                    if order:
                        updated = {c.at: (c.phases, c.amps) for c in order.commands}
                        if enough(updated, b):
                            yield i + 1, amount, updated
                except (ValueError, Miss):
                    continue
        if here <= done + 1e-9 and early:
            yield i + 1, done, edits

    # Dense forecasts can contain more disconnected intervals than Python
    # recursion permits. Only keep the active path and its remaining choices.
    stack = [iter([(0, 0.0, initial)])]
    while stack and available():
        item = next(stack[-1], None)
        if item is None:
            stack.pop()
            continue
        i, done, edits = item
        if i == len(windows) or done >= target - 1e-9:
            if enough(edits, end):
                yield compress(edits, (), {})
        else:
            stack.append(advance(i, done, edits))


def spans_visits(req: Request) -> bool:
    """Can charging before leaving reduce the work required after a return?"""
    need = envelope(req.goals, req.start, req.end, req.observation.ev_kwh, req.caps, req.policy)
    if not need:
        return False
    deadline = need[-1][0]
    return any(g.kind == "trip" and req.start < g.deadline and g.return_at and g.return_at < deadline
               for g in req.goals) or any(
        not p.value and req.start < p.start and p.end < deadline for p in req.connection
    )


def revisit(req: Request, available: Callable[[], bool], useful: Callable[[int], bool]) -> Iterator[Offer]:
    """After service is secured, vary which visit starts charging ahead for later goals.

    The parent's edits already explore the clock, so avoid enumerating every
    combination of start times again. Keep the full construction search for
    missing service and placement interactions.
    """
    need = envelope(req.goals, req.start, req.end, req.observation.ev_kwh, req.caps, req.policy)
    if not need:
        return
    spans, _, _ = timeline(req, (), None)
    openings_to_try = tuple(dict.fromkeys((idle_opening(req), ready_after_handover(req))))
    tried: set[tuple[int, tuple[datetime, ...]]] = set()
    for power, setting in levels(req):
        if not available():
            return
        for start in openings_to_try:
            windows = openings(req, spans, [], power, start, need[-1][0])
            for i in reversed(range(len(windows))):
                if not available():
                    return
                orders = fill(req, need, windows, setting, available, early_from=i)
                if order := next(orders, None):
                    # A higher current may be the first that avoids charging
                    # after a return. Always try that distinct use of visits.
                    route = (setting[0], tuple(c.at for c in order.commands if c.amps))
                    if route in tried and not useful(setting[0]):
                        continue
                    tried.add(route)
                    yield Offer("split service", order, visit=setting)


def patterns(req: Request, choices: Choices, available: Callable[[], bool]) -> Iterator[Order]:
    need = envelope(req.goals, req.start, req.end, req.observation.ev_kwh, req.caps, req.policy)
    if not need:
        yield Order(idle_commands(req))
        return
    base = tuple((k, ts[0]) for k, ts in choices)
    spans, _, _ = timeline(req, base, None)
    end, target = need[-1]
    delays = sorted({*(t for t, _ in need), *(p.start for s in req.series for p in s.periods),
                     *(s.quarter for s in spans if s.quarter <= end)})
    seen: set[Order] = set()
    # A coarse forecast may have no useful change before a tight goal.
    # Also try the handover boundary itself, allowing for the full startup.
    for opening in dict.fromkeys((idle_opening(req), ready_after_handover(req))):
        for early_from, edges in ((None, None), (0, None), (None, delays)):
            for power, setting in levels(req):
                if not available():
                    return
                windows = openings(req, spans, choices, power, opening, end)
                hours = sum((b - a).total_seconds() for a, b in windows) / 3600
                if not windows or hours * power * req.caps.ev_efficiency + 1e-9 < target and opening == req.start:
                    continue
                for order in fill(req, need, windows, setting, available, early_from=early_from, delays=edges):
                    if order not in seen:
                        seen.add(order)
                        yield order


def arrangements(req: Request, available: Callable[[], bool], *,
                 limits: dict[datetime, float] | None = None,
                 retained: Callable[[], bool] | None = None) -> Iterator[Offer]:
    """Offer the first ranked placement of each EV pattern before its runners-up."""
    choices = domains(req, executable=True)
    if any(not times for _, times in choices):
        return
    pending: list[tuple[Order, Iterator[Starts]]] = []
    for order in patterns(req, choices, available):
        if not choices:
            yield Offer("split service", order)
            continue
        ranked = ranked_starts(req, order, available, choices=choices, limits=limits)
        first = next(ranked, None)
        if first:
            yield Offer("joint service", replace(order, starts=first))
            # Once service is covered the separate placement stream works
            # from a checked parent. Still try the other service patterns.
            if retained and retained():
                pending.clear()
            else:
                pending.append((order, ranked))
    while pending and available() and not (retained and retained()):
        remaining = []
        for order, ranked in pending:
            starts = next(ranked, None)
            if starts:
                yield Offer("joint service", replace(order, starts=starts))
                remaining.append((order, ranked))
        pending = remaining
