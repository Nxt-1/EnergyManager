"""Propose changes to checked charging runs while retaining the rest of the week."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from math import fsum

from ..ev_power import expected_kw
from ..ev_timing import ROUTINE_OFF_SECONDS
from .chronology import Order, Sources, Starts, Window
from .continuity import Group, groups
from .evaluation import Verified
from .linear import Miss
from .proposals import compress
from .replay import Replay, _waveform, replay
from .request import Request
from .scheduling import endpoint, idle_opening, ready_after_handover

Setting = tuple[int, int]
Targets = dict[datetime, Setting]
Wave = list[tuple[datetime, datetime, float]]


def delivery(req: Request, wave: Wave, end: datetime, start: datetime | None = None) -> float:
    left = start or req.start
    return fsum(
        (min(end, b) - max(left, a)).total_seconds() * power
        for a, b, power in wave if power and a < end and b > left
    ) * req.caps.ev_efficiency / 3600


def levels(req: Request) -> list[tuple[float, Setting]]:
    c = req.caps
    return sorted(
        (expected_kw(c, p, a), (p, a))
        for p in c.phases for a in range(c.minimum_current_a, c.maximum_current_a + 1)
    )


@dataclass(frozen=True, slots=True)
class Move:
    index: int
    start: datetime
    setting: Setting
    kind: str
    pause: tuple[datetime, datetime] | None = None

    def apply(self, edits: Targets) -> None:
        edits[self.start] = self.setting
        if self.pause:
            stop, resume = self.pause
            edits[stop] = (0, 0)
            edits[resume] = self.setting


@dataclass(frozen=True, slots=True)
class Offer:
    kind: str
    order: Order
    moves: tuple[Move, ...] = ()
    visit: Setting | None = None


@dataclass(frozen=True, slots=True)
class Work:
    group: Group
    amount: float
    cumulative: float
    due: bool
    tight: bool
    capped: bool
    flexible: bool


@dataclass(frozen=True, slots=True)
class Band:
    start: datetime
    end: datetime
    net: float
    buy: float
    sell: float
    appliance: float


def forecast(req: Request, trace: Replay) -> list[Band]:
    """Use a simple surplus estimate for suggestions only. LP2 still owns all ESS flows."""
    source = Sources(req)
    c = req.caps
    result: list[Band] = []
    for span in trace.segments:
        t = span.start
        solar = source.at("pv_ac", t) + min(c.ac_discharge_kw, c.ac_discharge_efficiency * source.at("pv_dc", t))
        net = solar - source.at("house", t) - span.appliance_kw
        band = Band(t, span.end, net, source.at("purchase", t), source.at("sale", t), span.appliance_kw)
        if result and replace(result[-1], start=t, end=span.end) == band:
            result[-1] = replace(result[-1], end=span.end)
        else:
            result.append(band)
    return result


class Retiming:
    def __init__(self, req: Request, parent: Verified, windows: tuple[Window, ...], available: Callable[[], bool]):
        self.req = req
        self.parent = parent
        self.available = available
        candidate = parent.candidate
        self.commands = {c.at: (c.phases, c.amps) for c in candidate.commands}
        self.wave = _waveform(req, candidate.commands, [])
        # LP2 may have moved a stop. Match by its identity before assigning new
        # command IDs. Freezing a rounded stop can lose a binding target on replay.
        actual = {c.identity: c.at for c in candidate.commands if not c.amps}
        self.windows = {actual[w.identity]: (w.earliest, w.latest) for w in windows if w.identity in actual}
        self.original = compress(self.commands, candidate.starts, self.windows)
        self.work: list[Work] = []
        self.bands: list[Band] = []
        self.edges = sorted({p.start for s in req.series for p in s.periods})
        self.opening = idle_opening(req)
        self.ready = ready_after_handover(req)
        self.rates = levels(req)
        if any(c.amps for c in candidate.commands):
            trace = replay(req, req, candidate)
            self.bands = forecast(req, trace)
            for group in groups(req, candidate, trace, False, singles=True):
                if not available():
                    break
                self.work.append(self.measure(group))

    def measure(self, group: Group) -> Work:
        req, goals = self.req, self.parent.audit.goals
        amount = delivery(req, self.wave, group.end, group.start)
        cumulative = delivery(req, self.wave, group.end)
        gaps = [g.target - g.stock for g in goals
                if g.at == group.latest and g.stock is not None and g.stock - amount < g.target - 1e-9]
        stock = req.observation.ev_kwh + cumulative - sum(
            g.withdrawal(req.policy) for g in req.goals if req.start < g.deadline < group.end
        )
        capacity = req.caps.ev_capacity_kwh
        capped = any(abs(stock - c) < 1e-8 for c in (capacity, capacity * req.policy.normal_soc_percent / 100))
        flexible = (not group.active and amount > 1e-8 and group.start in self.commands
                    and not any(group.start < g.at < group.end for g in goals))
        return Work(group, amount, cumulative + max([0.0, *gaps]), bool(gaps),
                    any(abs(x) < 1e-8 for x in gaps), capped, flexible)

    def fit(self, edits: Targets, move: Move) -> datetime | None:
        """Invert the actual startup, ramp and phase trace to meet cumulative battery delivery."""
        req, work = self.req, self.work[move.index]
        prefix = {t: v for t, v in edits.items() if t < move.start}
        prefix.setdefault(req.start, (0, 0))
        move.apply(prefix)
        order = endpoint(req, prefix, (), work.group.latest, work.cumulative, cover=work.tight, capped=work.capped)
        if not order:
            return None
        last = order.commands[-1]
        stop = req.end if last.amps else last.at
        if move.start < stop <= work.group.latest and (not move.pause or stop > move.pause[1]):
            return stop
        return None

    def options(self, index: int) -> list[Move]:
        req, work = self.req, self.work[index]
        group = work.group
        left, right = group.earliest, group.latest
        if not work.flexible or left >= right:
            return []
        for kw, setting in self.rates:
            if not self.available():
                return []
            if kw * req.caps.ev_efficiency * (right - left).total_seconds() / 3600 + 1e-9 < work.amount:
                continue
            try:
                stop = self.fit(self.commands, Move(index, left, setting, "earliest"))
            except (ValueError, Miss):
                continue
            if stop:
                break
        else:
            return []
        duration = stop - left
        latest = right - duration
        lead = latest - timedelta(minutes=req.policy.completion_margin_minutes)
        bands = [replace(b, start=max(left, b.start), end=min(right, b.end))
                 for b in self.bands if b.start < right and b.end > left]
        # Integrate the rough marginal cost across real edges, including starts
        # whose *end* coincides with a change of tariff, PV or household load.
        times = [b.start for b in bands]
        integral = [0.0]
        slopes = []
        for b in bands:
            local = min(kw, max(0.0, b.net))
            slope = local * b.sell + (kw - local) * b.buy
            slopes.append(slope)
            integral.append(integral[-1] + (b.end - b.start).total_seconds() * slope)

        def cost(at: datetime) -> float:
            i = bisect_right(times, at) - 1
            return integral[i] + (at - times[i]).total_seconds() * slopes[i]

        def price(at: datetime) -> float:
            return round((cost(at + duration) - cost(at)) / 3600, 9)

        moves: list[Move] = []

        def add(kind: str, t: datetime, pause: tuple[datetime, datetime] | None = None) -> None:
            if left <= t <= latest and t >= self.ready and not any(
                m.start == t and m.pause == pause for m in moves
            ):
                moves.append(Move(index, t, setting, kind, pause))

        if work.due:
            edge = bisect_right(self.edges, lead)
            if edge:
                add("margin edge", self.edges[edge - 1])
            add("margin", lead)
        solar = [b.start for i, b in enumerate(bands)
                 if b.net >= kw and b.start <= latest and (not i or bands[i - 1].net < kw)]
        if solar:
            add("surplus", min(solar, key=lambda t: (price(t), t)))
        starts = {left, latest, *(t for t in times if t <= latest), *(t - duration for t in times if t - duration >= left)}
        preferred = lead if work.due else group.start
        add("price", min(starts, key=lambda t: (price(t), abs(t - preferred), t)))

        priority = self.parent.audit.priority
        cheapest = min(b.buy for b in bands)
        blocks: list[tuple[datetime, datetime]] = []
        for b in bands:
            if b.start <= left or b.end >= right:
                continue
            if (b.appliance or kw - b.net > min(req.caps.grid_connection_kw, req.observation.monthly_peak_kw)
                    or b.buy > cheapest or (priority and b.start < priority.cutoff)):
                if blocks and blocks[-1][1] == b.start:
                    blocks[-1] = (blocks[-1][0], b.end)
                else:
                    blocks.append((b.start, b.end))
        for start, end in blocks:
            resume = max(start + timedelta(seconds=ROUTINE_OFF_SECONDS), end)
            begin = max(left, self.ready, start - duration / 2)
            if begin < start and begin + duration + (resume - start) <= right:
                add("split", begin, (start, resume))
        add("same start", group.start)
        add("latest", latest)
        add("earliest", max(left, self.opening))
        return moves

    def repair(self, edits: Targets, work: Work) -> datetime:
        """A changed preceding phase can alter startup in the next untouched run."""
        req, group = self.req, work.group
        wave = _waveform(req, compress(edits, (), {}).commands, [])
        missing = work.cumulative - delivery(req, wave, group.end)
        if abs(missing) <= 1e-8:
            return group.end
        power = next((kw for a, b, kw in reversed(wave) if a < group.end <= b and kw), None)
        if not power or not work.flexible or edits.get(group.end) != (0, 0):
            raise Miss("Cannot restore unchanged delivery")
        stop = group.end + timedelta(seconds=missing * 3600 / (power * req.caps.ev_efficiency))
        if not max(t for t in edits if t < group.end) < stop <= group.latest or stop in edits:
            raise Miss("No room to restore unchanged delivery")
        del edits[group.end]
        if stop < req.end:
            edits[stop] = (0, 0)
        return stop

    def build(self, moves: tuple[Move, ...], kind: str) -> Offer | None:
        if not moves or not self.available():
            return None
        req = self.req
        changes = {m.index: m for m in moves}
        edits = self.commands.copy()
        windows = self.windows.copy()
        prior = req.start
        changed = False
        try:
            for i, work in enumerate(self.work):
                group = work.group
                move = changes.get(i)
                if move:
                    if move.start < prior:
                        return None
                    for t in tuple(edits):
                        if group.start <= t < group.end or (t == group.end and not edits[t][1]):
                            del edits[t]
                            windows.pop(t, None)
                    edits.setdefault(req.start, (0, 0))
                    end = self.fit(edits, move)
                    if not end:
                        return None
                    move.apply(edits)
                    if end < req.end:
                        edits.setdefault(end, (0, 0))
                    prior, changed = end, True
                else:
                    if prior > group.start:
                        return None
                    prior = self.repair(edits, work) if changed else group.end
                    changed = False
            order = compress(edits, self.original.starts, windows)
            if order == self.original:
                return None
            wave = _waveform(req, order.commands, [])
            for at in [req.end, *(g.at for g in self.parent.audit.goals)]:
                if abs(delivery(req, wave, at) - delivery(req, self.wave, at)) > 1e-8:
                    return None
            return Offer(kind, order, moves)
        except (Miss, ValueError):
            return None

    def proposals(self, jobs: Iterator[Starts]) -> Iterator[Offer]:
        options = {i: moves for i in range(len(self.work)) if (moves := self.options(i))}
        indices = sorted(options, key=lambda i: (self.work[i].group.runs == 1, i))
        prime = tuple(options[i][0] for i in indices)
        adjacent = sorted(prime, key=lambda m: m.index)
        pairs = list(zip(adjacent, adjacent[1:]))
        if solo := self.build(prime[:1], "single"):
            yield solo
        first = next(jobs, None)
        if first:
            yield Offer("appliance", replace(self.original, starts=first))
            if solo:
                yield Offer("joint", replace(solo.order, starts=first))
        if pairs:
            if pair := self.build(pairs[0], "pair"):
                yield pair
            if second := self.build(prime[1:2], "single"):
                yield second
        combined = self.build(prime, "all") if len(prime) > 1 else solo
        if len(prime) > 2:
            if combined:
                yield combined
            interrupted = tuple(m for m in prime if self.work[m.index].group.runs > 1)
            if interrupted != prime and (subset := self.build(interrupted, "interrupted")):
                yield subset
        for i in indices:
            for move in options[i]:
                if move.kind == "split" and (offer := self.build((move,), move.kind)):
                    yield offer
        for i in indices:
            if not self.work[i].due:
                continue
            for move in options[i][1:]:
                if move.kind in ("margin", "surplus", "price", "earliest"):
                    if offer := self.build((move,), move.kind):
                        yield offer
                    changed = tuple(move if m.index == i else m for m in prime)
                    if len(prime) > 1 and (offer := self.build(changed, "retime all")):
                        yield offer
            break
        starts = first
        index = 2
        while self.available() and (starts or index < len(prime)):
            if starts:
                if starts != first:
                    yield Offer("appliance", replace(self.original, starts=starts))
                if combined:
                    yield Offer("joint", replace(combined.order, starts=starts))
                starts = next(jobs, None)
            if index < len(prime):
                if offer := self.build(prime[index:index + 1], "single"):
                    yield offer
                if offer := self.build(pairs[index - 1], "pair"):
                    yield offer
                index += 1
        for level in range(1, max(map(len, options.values()), default=0)):
            for i in indices:
                if not self.available():
                    return
                if level < len(options[i]) and (offer := self.build((options[i][level],), "alternate")):
                    yield offer
                    if first:
                        yield Offer("joint", replace(offer.order, starts=first))
