"""Recovery priority bounds for one fixed physical EV and appliance schedule."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import TYPE_CHECKING

from ..domain import encode
from .chronology import Order, Starts
from .linear import Matrix, Miss, Session
from .replay import Candidate, Command, Replay
from .request import Request

if TYPE_CHECKING:
    from .joint import Piece


@dataclass(frozen=True, slots=True)
class Priority:
    cutoff: datetime
    pv: float
    deficit: float
    prefixes: tuple[tuple[datetime, float], ...]
    schedule: str
    crossing: datetime | None = None

    @property
    def grid(self) -> float:
        return max(0.0, self.prefixes[-1][1] - self.pv)

    @property
    def remaining(self) -> float:
        return max(0.0, self.deficit - self.prefixes[-1][1])


def fingerprint(req: Request, commands: tuple[Command, ...], starts: Starts) -> str:
    return sha256(encode((req.digest, commands, starts)).encode()).hexdigest()


class Restoration:
    """Optimistic relaxation until each prefix is established. An exact
    witness must attain all bounds with physical sources and directions."""

    def __init__(self, req: Request, cutoff: datetime, m: Matrix, order: Order):
        self.schedule = fingerprint(req, order.commands, order.starts)
        self.opening = req.observation.ess_kwh
        self.deficit = req.caps.ess_automatic_kwh - self.opening
        self.cutoff = cutoff
        self.req = req
        self.solar = m.col(hi=self.deficit)
        self.credits: list[int] = []
        self.prefixes: list[int] = []
        self.bounds: Priority | None = None

    def add(self, m: Matrix, part: Piece) -> None:
        s = part.span
        if s.ev is None or part.duration is not None:
            raise Miss("Recovery requires attained fixed chronology")
        a = s.interval
        charge = part.columns[7]
        gain = m.col(hi=self.deficit)
        level = m.col(hi=self.deficit)
        row = {level: 1.0, gain: -1.0}
        if self.prefixes:
            row[self.prefixes[-1]] = -1.0
        m.equal(row, 0)
        self.prefixes.append(level)
        m.row({charge: 1.0, gain: -1.0}, 0)
        m.row({part.ess_stock: 1.0, level: -1.0}, self.opening)
        if a.end <= self.cutoff and (a.pv_ac_kw or a.pv_dc_kw):
            # Upper bound on eligible AC input after household and EV.
            # AC output and input cannot coexist. Direct DC counts separately.
            surplus = max(0.0, a.pv_ac_kw - a.house_kw - s.appliance - s.ev)
            credit = m.col(hi=self.deficit)
            self.credits.append(credit)
            m.row({gain: 1.0, credit: -1.0}, 0)
            m.row({charge: 1.0, credit: -1.0}, 0)
            m.row(
                {part.columns[5]: self.req.caps.dc_efficiency, credit: -1.0},
                -surplus * self.req.caps.ac_charge_efficiency * a.hours,
            )

    def finish(self, m: Matrix) -> None:
        m.equal({self.solar: 1.0, **dict.fromkeys(self.credits, -1.0)}, 0)

    def establish(
        self, session: Session, pieces: list[Piece], deadline: float
    ) -> dict[int, tuple[float, float]]:
        bounds: dict[int, tuple[float, float]] = {}

        def maximize(j: int) -> float:
            value = min(self.deficit, max(0.0, session.maximize(j, deadline, bounds)))
            bounds[j] = (value, value)
            return value

        pv = maximize(self.solar) if self.credits else 0.0
        levels = []
        for j, part in zip(self.prefixes, pieces, strict=True):
            # Until restoration, the actual store cannot discharge. This is
            # valid by induction on the already established earlier prefixes.
            bounds[part.columns[8]] = (0.0, 0.0)
            value = maximize(j)
            levels.append((part.span.interval.end, value))
            if value >= self.deficit - 1e-9:
                break
            stock = self.opening + value
            bounds[part.ess_stock] = (stock, stock)
        self.bounds = Priority(self.cutoff, pv, self.deficit, tuple(levels), self.schedule)
        return bounds


def verify_priority(req: Request, candidate: Candidate, trace: Replay, bound: Priority) -> Priority:
    if bound.schedule != fingerprint(req, candidate.commands, candidate.starts):
        raise Miss("Stale recovery schedule")
    opening = req.observation.ess_kwh
    remaining = req.caps.ess_automatic_kwh - opening
    if abs(bound.deficit - remaining) > 1e-9:
        raise Miss("Stale recovery deficit")
    pv = 0.0
    crossing = None
    levels = []
    index = 0
    for seg in trace.segments:
        row = candidate.dispatch[seg.dispatch_index]
        hours = (seg.end - seg.start).total_seconds() / 3600
        gain = min(remaining, hours * row.charge)
        if remaining > 1e-9 and row.discharge:
            raise Miss("Discharge before recovery")
        if seg.end <= bound.cutoff and row.charge:
            solar_rate = max(0.0, row.charge - seg.meter_effects_kw[1] * req.caps.ac_charge_efficiency)
            pv += gain * solar_rate / row.charge
        if crossing is None and remaining > 0 and gain >= remaining - 1e-9 and row.charge:
            crossing = min(seg.end, seg.start + timedelta(seconds=3600 * remaining / row.charge))
        remaining -= gain
        if seg.end == row.end:
            level = bound.deficit - remaining
            if (
                index >= len(bound.prefixes)
                or bound.prefixes[index][0] != seg.end
                or abs(bound.prefixes[index][1] - level) > 1e-9
            ):
                raise Miss("Recovery prefix not attained")
            levels.append((seg.end, level))
            index += 1
            if remaining <= 1e-9:
                break
    if index != len(bound.prefixes) or abs(pv - bound.pv) > 1e-9:
        raise Miss("Recovery PV bound not attained")
    return Priority(bound.cutoff, pv, bound.deficit, tuple(levels), bound.schedule, crossing)


def earlier(a: Priority, b: Priority, opening: datetime) -> int:
    """Positive means a wins. Compare piecewise linear stock at union of contacts."""
    if abs(a.pv - b.pv) > 1e-9:
        return 1 if a.pv > b.pv else -1

    def at(curve: Priority, t: datetime) -> float:
        start, level = opening, 0.0
        for end, value in curve.prefixes:
            if curve.crossing and curve.crossing <= end:
                end = curve.crossing
            if t <= end:
                return level + (value - level) * ((t - start) / (end - start))
            start, level = end, value
        return level

    for t in sorted({t for t, _ in (*a.prefixes, *b.prefixes)} | {t for t in (a.crossing, b.crossing) if t}):
        delta = at(a, t) - at(b, t)
        if abs(delta) > 1e-9:
            return 1 if delta > 0 else -1
    return 0
