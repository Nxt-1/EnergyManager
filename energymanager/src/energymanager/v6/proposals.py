"""Bounded external proposals. Only the joint evaluation can establish eligibility."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from itertools import product

from ..domain import instant
from ..ev_power import bracket_amps, expected_kw
from .chronology import Order, Starts, Window
from .joint import Joint
from .replay import Candidate, Command, _waveform
from .request import Request, envelope


def domains(req: Request, *, executable: bool = False) -> list[tuple[str, tuple[datetime, ...]]]:
    choices = [
        (a.identity, a.starts(req.start, req.end, req.hold, req.opportunities)) for a in req.appliances
    ]
    # A worker cannot return a queued start already in the past. This
    # restriction is never used in the covering proof or its validation.
    if executable and json.loads(req.execution_bytes).get("capture", {}).get("application"):
        from time import monotonic

        now = req.start + timedelta(seconds=max(0.0, monotonic() - req.started))
        running = {a.identity for a in req.appliances if a.actual_start}
        choices = [(key, tuple(t for t in times if key in running or t > now)) for key, times in choices]
    return choices


def placements(req: Request, *, executable: bool = False) -> Iterator[Starts]:
    choices = domains(req, executable=executable)
    if not all(times for _, times in choices):
        return
    first = tuple((key, times[0]) for key, times in choices)
    last = tuple((key, times[-1]) for key, times in choices)
    yield first
    if first != last:
        yield last
    for selection in product(*(times for _, times in choices)):
        trial = tuple((key, t) for (key, _), t in zip(choices, selection, strict=True))
        if trial != first and trial != last:
            yield trial


def options(req: Request, power: float) -> list[tuple[int, int]]:
    c = req.caps
    result = [(0, 0)]
    for phase in c.phases:
        for amps in bracket_amps(c, phase, power):
            pair = phase, max(c.minimum_current_a, amps)
            if pair not in result:
                result.append(pair)
    return result


def target(req: Request, phase: int, amps: int) -> float:
    return expected_kw(req.caps, phase, amps)


def compress(
    edits: dict[datetime, tuple[int, int]], starts: Starts, windows: dict[datetime, tuple[datetime, datetime]]
) -> Order:
    commands: list[Command] = []
    free = []
    last = None
    for at, pair in sorted(edits.items()):
        if pair == last:
            continue
        key = f"request_{len(commands)}"
        commands.append(Command(key, at, *pair))
        if at in windows and last and last[1] and not pair[1]:
            free.append(Window(key, *windows[at]))
        last = pair
    return Order(tuple(commands), starts, tuple(free))


def follow(model: Joint, starts: Starts, powers: tuple[float, ...], *, upper: bool = False) -> Order:
    req = model.req
    execution = json.loads(req.execution_bytes)
    state = execution["charger"]
    entered = (execution["initial_phase"], state.get("current_a") or req.caps.minimum_current_a)
    release = max(req.hold, instant(execution["commitment_until"]))
    edits: dict[datetime, tuple[int, int]] = {}
    error = 0.0
    for piece, power in zip(model.pieces, powers, strict=True):
        s = piece.span
        t = s.interval.start
        if t < release:
            pair = (
                entered
                if t < instant(execution["commitment_until"]) or req.observation.ev_power_kw > 0
                else (0, 0)
            )
        elif not s.available or not power:
            pair = (0, 0)
        else:
            choices = options(req, power)
            desired = power + error / s.interval.hours
            if upper:
                choices = [x for x in choices if target(req, *x) >= power - 1e-9] or choices
            pair = min(choices, key=lambda x: (abs(target(req, *x) - desired), x != entered))
        error += (power - target(req, *pair)) * s.interval.hours
        entered = pair
        edits[t] = pair
    return compress(edits, starts, {})


def separated_stops(model: Joint, order: Order, powers: tuple[float, ...]) -> Order | None:
    """Let LP2 shorten distinct ON blocks where rounding up overfills their last cell."""
    stops = {c.at for c in order.commands if not c.amps}
    edits = {c.at: (c.phases, c.amps) for c in order.commands}
    windows: dict[datetime, tuple[datetime, datetime]] = {}
    if len(stops) < 2:
        return None
    pair = (0, 0)
    for piece, mean in zip(model.pieces, powers, strict=True):
        cell = piece.span.interval
        pair = edits.get(cell.start, pair)
        if cell.end not in stops or cell.start < model.req.hold:
            continue
        kw = target(model.req, *pair)
        if not 0 < mean < kw:
            continue
        stop = cell.start + (cell.end - cell.start) * (mean / kw)
        if cell.start < stop < cell.end:
            del edits[cell.end]
            edits[stop] = (0, 0)
            windows[stop] = (cell.start, cell.end)
            pair = (0, 0)
    return compress(edits, order.starts, windows) if len(windows) >= 2 else None


def recover(model: Joint, order: Order) -> Order | None:
    """One proposal pass from the true forecast. No ESS or energy repair after LP2."""
    req = model.req
    c, o = req.caps, req.observation
    needs = dict(envelope(req.goals, req.start, req.end, o.ev_kwh, c, req.policy))
    wave = _waveform(req, order.commands, [])
    boundaries = sorted({*(p.span.interval.start for p in model.pieces), req.end, *(t for t, _, _ in wave)})
    edits = {cmd.at: (cmd.phases, cmd.amps) for cmd in order.commands}
    windows: dict[datetime, tuple[datetime, datetime]] = {}
    delivered = withdrawn = 0.0
    wi = 0
    normal = c.ev_capacity_kwh * req.policy.normal_soc_percent / 100
    justified = o.ev_kwh + max(needs.values(), default=0.0)
    for t, end in zip(boundaries, boundaries[1:]):
        while wave[wi][1] <= t:
            wi += 1
        power = wave[wi][2]
        cap = min(c.ev_capacity_kwh, max(normal, justified - withdrawn))
        before = o.ev_kwh + delivered - withdrawn
        delivered += (end - t).total_seconds() * power * c.ev_efficiency / 3600
        if power and o.ev_kwh + delivered - withdrawn > cap + 1e-9:
            stop = t + timedelta(seconds=max(0.0, cap - before) * 3600 / (power * c.ev_efficiency))
            if stop < req.hold or stop >= req.end:
                return None
            until = min(
                (g.deadline for g in req.goals if g.withdrawal(req.policy) and g.deadline >= end),
                default=req.end,
            )
            edits = {k: v for k, v in edits.items() if not stop <= k < until}
            edits[stop] = (0, 0)
            if t < stop < end:
                windows[stop] = (t, end)
            return compress(edits, order.starts, windows)
        if delivered < needs.get(end, 0.0) - 1e-9:
            # Extend an existing ON run before trying a new start. LP2 can
            # choose the actual OFF time within the available cell.
            for i in range(len(order.commands) - 1, 0, -1):
                off = order.commands[i]
                on = order.commands[i - 1]
                if off.amps or off.at >= end or off.at < req.hold:
                    continue
                span = next((x.span for x in model.pieces if x.span.interval.start == off.at), None)
                if span is None or not span.available:
                    continue
                stop = min(end, span.interval.end)
                interior = off.at + (stop - off.at) / 2
                if not off.at < interior < stop or not on.amps:
                    continue
                del edits[off.at]
                edits[interior] = (0, 0)
                windows[interior] = (off.at, stop)
                return compress(edits, order.starts, windows)
            # Otherwise start in an eligible OFF span before the checkpoint.
            for piece in reversed(model.pieces):
                a = piece.span.interval
                if a.end > end or not piece.span.available or a.start < req.hold:
                    continue
                prev = edits[max(k for k in edits if k <= a.start)]
                if prev[1]:
                    continue
                want = (needs[end] - delivered) / (c.ev_efficiency * a.hours)
                pair = min(
                    (x for x in options(req, want) if x[1]),
                    key=lambda x: (target(req, *x) < want, abs(target(req, *x) - want)),
                )
                edits[a.start] = pair
                if a.end < req.end:
                    edits.setdefault(a.end, (0, 0))
                return compress(edits, order.starts, {})
            return None
        withdrawn += sum(g.withdrawal(req.policy) for g in req.goals if g.deadline == end)
    return None


def blocks(model: Joint, powers: tuple[float, ...]) -> Iterator[tuple[datetime, datetime, float]]:
    protected = {e.at for e in model.req.events}
    i = 0
    while i < len(powers):
        start = model.pieces[i].span
        j = i + 1
        while j < len(powers):
            s = model.pieces[j].span
            if (
                s.interval.start in protected
                or not s.available
                or abs(powers[i] - powers[j]) > 1e-9
                or (
                    s.appliance,
                    s.purchase,
                    s.sale,
                    s.interval.house_kw,
                    s.interval.pv_ac_kw,
                    s.interval.pv_dc_kw,
                )
                != (
                    start.appliance,
                    start.purchase,
                    start.sale,
                    start.interval.house_kw,
                    start.interval.pv_ac_kw,
                    start.interval.pv_dc_kw,
                )
            ):
                break
            j += 1
        if powers[i] > 0 and start.available and start.interval.start >= model.req.hold:
            yield start.interval.start, model.pieces[j - 1].span.interval.end, powers[i]
        i = j


def bracket(req: Request, kept: Candidate, left: datetime, right: datetime, power: float) -> Iterator[Order]:
    """The retained AC integral, not guide energy, determines the two switch times."""
    active = [c for c in kept.commands if left < c.at < right]
    current = next(c for c in reversed(kept.commands) if c.at <= left)
    if not current.amps or any(c.phases != current.phases for c in active):
        return
    phase = current.phases
    low, high = bracket_amps(req.caps, phase, power)
    if not req.caps.minimum_current_a <= low < high <= req.caps.maximum_current_a:
        return
    total = sum(
        d.ev_kw * (min(d.end, right) - max(d.start, left)).total_seconds()
        for d in kept.dispatch
        if d.start < right and left < d.end
    )
    seconds = (right - left).total_seconds()
    lower_kw = target(req, phase, low)
    above = (total - seconds * lower_kw) / (target(req, phase, high) - lower_kw)
    if not 0 < above < seconds:
        return
    for a, b, first in ((low, high, seconds - above), (high, low, above)):
        edits = {c.at: (c.phases, c.amps) for c in kept.commands if not left <= c.at < right}
        if right < req.end:
            after = next(c for c in reversed(kept.commands) if c.at <= right)
            edits[right] = (after.phases, after.amps)
        switch = left + timedelta(seconds=first)
        if not left < switch < right:
            continue
        edits[left] = (phase, a)
        edits[switch] = (phase, b)
        yield compress(edits, kept.starts, {})
