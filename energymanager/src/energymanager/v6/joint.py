"""Shared kWh model for guidance and fixed hardware orders. No operating entry point."""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from math import inf
from zoneinfo import ZoneInfo

from ..ev_power import expected_kw, exposure_kw
from .chronology import Order, Span, Starts, timeline
from .linear import Matrix, Miss, Session, Solution
from .preferences import ALLOCATION, KNEES, PRESSURE
from .recovery import Restoration
from .request import Event, Request, envelope, quarter
from .service import Scope
from .startup import constrain

FLOWS = (
    "ev_kw",
    "import_kw",
    "export_kw",
    "ac_in",
    "ac_out",
    "dc_store",
    "dc_invert",
    "charge",
    "discharge",
    "unused_ac",
    "unused_dc",
)
PAIRS = ((1, 2), (3, 4), (7, 8))


@dataclass(frozen=True, slots=True)
class Piece:
    span: Span
    columns: tuple[int, ...]
    limits: tuple[float, ...]
    duration: int | None
    ev_stock: int
    ess_stock: int

    def hours(self, x: tuple[float, ...]) -> float:
        return x[self.duration] if self.duration is not None else self.span.interval.hours


def baseline(req: Request, month: str) -> float:
    current = req.start.astimezone(ZoneInfo(req.policy.timezone)).strftime("%Y-%m")
    return max(req.policy.billing_floor_kw, req.observation.monthly_peak_kw if month == current else 0.0)


def ordinary(req: Request) -> None:
    req.validate()
    context = json.loads(req.context_bytes)
    if (
        context["permissions"]
        or context["recovery"]
        or req.previous_digest
        or req.purpose != "original"
        or not req.observation.ev_state_known
        or any(g.kind == "manual" for g in req.goals)
    ):
        raise Miss("Outside ordinary full-service scope")


class Joint:
    """One matrix per chronology. Reuse across compatible direction and timing trials."""

    def __init__(
        self,
        req: Request,
        starts: Starts = (),
        order: Order | None = None,
        guide: tuple[float, ...] | None = None,
        scope: Scope | None = None,
        limits: dict[datetime, float] | None = None,
        objective: str = "financial",
        balanced: bool = False,
        cover: bool = False,
        automatic: bool = False,
        existing_caps: dict[datetime, float] | None = None,
    ):
        if scope is None:
            ordinary(req)
            scope = Scope()
        else:
            req.validate()
            if req.previous_digest or req.purpose != "original":
                raise Miss("Unverified derived request")
        if cover and (order or guide or objective != "peak"):
            raise Miss("Cover must leave all controls free")
        if objective not in ("financial", "peak", "excess"):
            raise ValueError("Invalid joint objective")
        self.excess_lower: float | None = None
        self.excess_dual = b""
        self.objective = objective
        self.balanced = balanced and objective == "financial"
        self.limits = limits
        self.existing_caps = existing_caps or {}
        self.scope = scope
        self.req, self.order = req, order
        if order and (guide is not None or not order.commands):
            raise Miss("Invalid physical proposal")
        physical: list[Event] = []
        spans, self.windows, self.owners = timeline(req, order.starts if order else starts, order, physical=physical)
        if cover:
            # Even allow immediate continuous delivery during a hold.
            # Average any eligible physical trajectory over these cells.
            from dataclasses import replace

            spans = [replace(s, ev=None) for s in spans]
        m = self.matrix = Matrix()
        variables = {
            at: m.col((w.earliest - at).total_seconds(), (w.latest - at).total_seconds())
            for at, w in self.windows.items()
        }
        self.shifts = {t: variables[at] for t, at in self.owners.items()}
        self.contacts = {event.at for event in req.events}
        c, p, o = req.caps, req.policy, req.observation
        ctx = json.loads(req.context_bytes)
        zone = ZoneInfo(p.timezone)
        prefix = quarter(req.start, zone)
        passive: dict[datetime, float] = defaultdict(float)
        groups: dict[datetime, list[int]] = defaultdict(list)
        goals: dict[datetime, float] = defaultdict(float)
        drives: dict[datetime, float] = defaultdict(float)
        terminal = scope.terminal_unknown
        for g in req.goals:
            if req.start < g.deadline <= req.end and (not terminal or g.deadline <= terminal):
                if not (scope.partial or scope.unknown):
                    goals[g.deadline] = max(goals[g.deadline], g.target(c, p))
                if not scope.unknown and g.deadline != terminal:
                    drives[g.deadline] += g.withdrawal(p)
        # A partial departure can also lose credible stock before a
        # known return. Determine that boundary only on a fixed tape.
        if order and scope.partial and not scope.unknown:
            stock = o.ev_kwh
            for span in spans:
                t = span.interval.end
                stock += span.interval.hours * (span.ev or 0.0) * c.ev_efficiency
                if t == terminal or drives[t] > stock:
                    if self.shifts:
                        raise Miss("Unresolved stock boundary")
                    terminal = t
                    for time in tuple(drives):
                        if time >= terminal:
                            drives[time] = 0.0
                    break
                stock -= drives[t]
        needs = envelope(req.goals, req.start, terminal or req.end, o.ev_kwh, c, p)
        justified = o.ev_kwh + (needs[-1][1] if needs else 0.0)
        normal = c.ev_capacity_kwh * p.normal_soc_percent / 100
        self.pieces: list[Piece] = []
        self.restoration = Restoration(req, scope.recovery, m, order) if scope.recovery and order else None
        self.below_reserve = o.ess_kwh < c.ess_automatic_kwh and not scope.recovery and not cover
        withdrawn = 0.0
        for i, s in enumerate(spans):
            a = s.interval
            duration = None
            if a.start in self.shifts or a.end in self.shifts:
                duration = m.col()
                terms = {duration: 3600.0}
                if a.start in self.shifts:
                    terms[self.shifts[a.start]] = 1.0
                if a.end in self.shifts:
                    j = self.shifts[a.end]
                    terms[j] = terms.get(j, 0.0) - 1.0
                m.equal(terms, (a.end - a.start).total_seconds())
            peak_ev = (
                expected_kw(c, max(c.phases), c.maximum_current_a)
                if s.available and not scope.unknown and (not terminal or a.start < terminal)
                else 0.0
            )
            if s.ev is not None and s.ev > peak_ev + 1e-9:
                raise Miss("Ineligible EV power")
            rates = (
                peak_ev,
                c.grid_connection_kw,
                c.grid_connection_kw,
                c.ac_charge_kw,
                c.ac_discharge_kw,
                c.dc_charge_kw,
                a.pv_dc_kw,
                c.battery_charge_kw,
                c.battery_discharge_kw,
                a.pv_ac_kw if ctx["curtail_ac"] else 0.0,
                a.pv_dc_kw if ctx["curtail_dc"] else 0.0,
            )
            ids = []
            for j, limit in enumerate(rates):
                rate = s.purchase if j == 1 else -s.sale if j == 2 else 0.0
                if duration is None:
                    fixed = s.ev if j == 0 else None
                    ids.append(
                        m.col(
                            0 if fixed is None else fixed * a.hours,
                            (limit if fixed is None else fixed) * a.hours,
                            rate,
                        )
                    )
                else:
                    idx = m.col(hi=inf if limit else 0, cost=rate)
                    ids.append(idx)
                    if j == 0 and s.ev is not None:
                        m.equal({idx: 1, duration: -s.ev}, 0)
                    elif limit:
                        m.row({duration: limit, idx: -1}, 0)
            ev, buy, sell, ac_in, ac_out, store, invert, charge, discharge, unused_ac, unused_dc = ids
            # Keep full current within the physical connection even after
            # startup. Charge energy and cost at the forecast level. Skip the
            # row if even zero generation and maximum AC charging fit.
            if s.ev and c.ev_power_profile:
                rated = exposure_kw(c, s.ev)
                if a.house_kw + s.appliance + c.ac_charge_kw + rated > c.grid_connection_kw:
                    headroom = c.grid_connection_kw - (rated - s.ev)
                    if duration is None:
                        m.row({buy: 1, sell: -1}, -inf, headroom * a.hours)
                    else:
                        m.row({buy: 1, sell: -1, duration: -headroom}, -inf, 0)
            for row, power in (
                (
                    {buy: 1, ac_out: 1, sell: -1, ac_in: -1, ev: -1, unused_ac: -1},
                    a.house_kw + s.appliance - a.pv_ac_kw,
                ),
                ({store: 1, invert: 1, unused_dc: 1}, a.pv_dc_kw),
            ):
                if duration is None:
                    m.equal(row, power * a.hours)
                else:
                    m.equal({**row, duration: -power}, 0)
            m.equal({ac_out: 1, discharge: -c.ac_discharge_efficiency, invert: -c.ac_discharge_efficiency}, 0)
            m.equal({charge: 1, ac_in: -c.ac_charge_efficiency, store: -c.dc_efficiency}, 0)
            # Measured recovery needs a fixed order to establish its charging priority.
            if scope.recovery and not order and not cover:
                m.hi[discharge] = 0.0
            es = m.col(min(o.ess_kwh, c.ess_automatic_kwh), c.ess_capacity_kwh)
            vs = m.col(
                max(goals[a.end], drives[a.end]),
                c.ev_capacity_kwh if cover else min(c.ev_capacity_kwh, max(normal, justified - withdrawn)),
            )
            if i:
                previous = self.pieces[-1]
                m.equal({es: 1, previous.ess_stock: -1, charge: -1, discharge: 1}, 0)
                m.equal({vs: 1, previous.ev_stock: -1, ev: -c.ev_efficiency}, -drives[a.start])
            else:
                m.equal({es: 1, charge: -1, discharge: 1}, o.ess_kwh)
                m.equal({vs: 1, ev: -c.ev_efficiency}, 0.0 if scope.unknown else o.ev_kwh)
            withdrawn += drives[a.end]
            groups[s.quarter].append(buy)
            passive[s.quarter] += a.hours * max(
                0.0, a.house_kw - a.pv_ac_kw - min(c.ac_discharge_kw, a.pv_dc_kw * c.ac_discharge_efficiency)
            )
            self.pieces.append(Piece(s, tuple(ids), rates, duration, vs, es))
            if guide is not None and s.ev is None and s.available:
                self._shape(i, guide)
            if self.restoration:
                self.restoration.add(m, self.pieces[-1])
        if objective == "peak" and not cover and order and order.windows:
            # Close the required-only seed domain before duration selection.
            # Never narrow the unconditional covering relaxation.
            from .authority import required_limit

            m.row({part.columns[0]: c.ev_efficiency for part in self.pieces}, 0.0, required_limit(req))
        m.cost[vs] = 0.0 if scope.unknown or terminal else -p.ev_value_eur_kwh
        m.cost[es] = -p.ess_value_eur_kwh
        m.offset = (
            0.0 if scope.unknown else (o.ev_kwh + (0.0 if terminal else drives[req.end])) * p.ev_value_eur_kwh
        ) + o.ess_kwh * p.ess_value_eur_kwh
        self.caps: dict[datetime, float] = {}
        self.existing: dict[datetime, float] = {}
        if objective != "financial":
            m.cost = [0.0] * len(m.cost)
            m.offset = 0.0
        if self.balanced:
            for part in self.pieces:
                m.cost[part.columns[0]] -= ALLOCATION * c.ev_efficiency
        uplift = m.col(hi=c.grid_connection_kw, cost=1.0) if objective == "peak" else None
        peak: dict[str, int] = {}
        # Zero retained headroom leaves the original service and recovery domain intact.
        margins = req.headroom() if objective == "financial" else {}
        self.credits: list[int] = []
        self.retained: int | None = None
        for q, cols in groups.items():
            month = q.astimezone(zone).strftime("%Y-%m")
            base = baseline(req, month)
            spent = o.quarter_import_kwh if q == prefix else 0.0
            existing = min(
                c.grid_connection_kw / 4, max(base / 4, spent + passive[q], self.existing_caps.get(q, 0.0))
            )
            self.existing[q] = existing
            self.caps[q] = (
                min(c.grid_connection_kw / 4, limits[q])
                if limits is not None
                else (c.grid_connection_kw / 4 if cover else existing)
            )
            terms = dict.fromkeys(cols, -1.0)
            if margins.get(q, 0.) > 0:
                credit = m.col(hi=margins[q])
                self.credits.append(credit)
                terms[credit] = -1.
            m.row(terms, spent - self.caps[q])
            if uplift is not None:
                reference = max(existing, p.automatic_peak_kw / 4) if automatic else existing
                m.row({**dict.fromkeys(cols, -4.0), uplift: 1.0}, 4 * (spent - reference))
            elif objective == "excess":
                excess = m.col(hi=c.grid_connection_kw / 4, cost=1.0)
                m.row({**dict.fromkeys(cols, -1.0), excess: 1.0}, spent - existing)
            else:
                if month not in peak:
                    peak[month] = m.col(cost=p.capacity_eur_kw_month)
                m.row({**dict.fromkeys(cols, -4.0), peak[month]: 1}, 4 * spent - base)
                if self.balanced:
                    for knee, weight in KNEES:
                        price = PRESSURE * weight
                        over = m.col(cost=price)
                        prefix_cost = spent - knee * self.caps[q]
                        m.row({**dict.fromkeys(cols, -1.0), over: 1.0}, prefix_cost)
                        m.offset -= price * max(0.0, prefix_cost)
        if self.credits:
            self.retained = m.col(hi=sum(m.hi[i] for i in self.credits))
            m.equal({**dict.fromkeys(self.credits, 1.), self.retained: -1.}, 0.)
        if order:
            constrain(self, physical)
        if self.restoration:
            self.restoration.finish(m)
        if self.existing_caps and limits is None and not cover:
            self.limits = self.caps
        self._session: Session | None = None
        self.priority: dict[int, tuple[float, float]] = {}

    @property
    def session(self) -> Session:
        if self._session is None:
            self._session = Session(self.matrix)
        return self._session

    @session.setter
    def session(self, value: Session) -> None:
        self._session = value

    def _shape(self, i: int, guide: tuple[float, ...]) -> None:
        """Provisional LP1 soft phase bands and adjacent power variation, never permission."""
        c, m = self.req.caps, self.matrix
        now = self.pieces[i]
        h = now.span.interval.hours
        ev = now.columns[0]
        if guide[i] <= 1e-9:
            m.cost[ev] += 0.01
            return

        def band(power: float) -> tuple[float, float]:
            return min(
                (
                    (expected_kw(c, k, c.minimum_current_a), expected_kw(c, k, c.maximum_current_a))
                    for k in c.phases
                ),
                key=lambda b: max(0.0, b[0] - power, power - b[1]),
            )

        low, high = band(guide[i])
        m.row({ev: 1, m.col(cost=0.01): 1}, low * h)
        m.row({ev: -1, m.col(cost=0.01): 1}, -high * h)
        if i and guide[i - 1] > 1e-9 and band(guide[i - 1]) == (low, high):
            prev = self.pieces[i - 1]
            current, prior = now.span.interval, prev.span.interval
            if (
                current.start in self.contacts
                or prev.span.ev is not None
                or (current.house_kw, current.pv_ac_kw, current.pv_dc_kw)
                != (prior.house_kw, prior.pv_ac_kw, prior.pv_dc_kw)
            ):
                return
            if (prev.span.purchase, prev.span.sale, prev.span.appliance) != (
                now.span.purchase,
                now.span.sale,
                now.span.appliance,
            ):
                return
            delta = m.col(cost=0.001 * min(h, prev.span.interval.hours))
            for sign in (-1, 1):
                m.row({delta: 1, ev: sign / h, prev.columns[0]: -sign / prev.span.interval.hours}, 0)

    def directions(self, seed: Solution, reverse: bool = False) -> dict[int, tuple[float, float]]:
        result = {}
        for part in self.pieces:
            for a, b in PAIRS:
                left, right = part.columns[a], part.columns[b]
                x, y = seed.values[left], seed.values[right]
                if (x >= y) ^ (reverse and min(x, y) > 0):
                    result[right] = (0.0, 0.0)
                else:
                    result[left] = (0.0, 0.0)
        return result

    def allocate(self, deadline: float, bounds: dict[int, tuple[float, float]]) -> Solution:
        if not self.below_reserve:
            return self._dispatch(deadline, bounds)

        minimum = self.req.caps.ess_automatic_kwh
        discharge = FLOWS.index("discharge")
        if self.order and not bounds:
            # The first solve proposes directions only. Avoid selecting flows
            # that trade entirely inside the reserve.
            seed = self._dispatch(deadline, bounds)
            if any(seed.values[p.ess_stock] > minimum + 1e-9 for p in self.pieces):
                return seed
            if not any(seed.values[p.columns[discharge]] > 0 for p in self.pieces):
                return seed

        def attempt(trial: dict[int, tuple[float, float]]) -> Solution | None:
            try:
                return self._dispatch(deadline, trial)
            except Miss as error:
                if "Infeasible" not in str(error):
                    raise
                return None

        def rank(solution: Solution) -> tuple[float, float]:
            retained = solution.values[self.retained] if self.retained is not None else 0.
            return -round(retained, 9), solution.objective

        # With directions selected, charge and discharge cannot coincide.
        # A positive withdrawal ending at the floor must have started above it.
        enabled = [p for p in self.pieces if p.columns[discharge] not in bounds]
        if not enabled:
            return self._dispatch(deadline, bounds)

        def floor(part: Piece) -> tuple[float, float]:
            return max(minimum, self.matrix.lo[part.ess_stock]), self.matrix.hi[part.ess_stock]

        ready = attempt(bounds | {p.ess_stock: floor(p) for p in enabled}) if bounds else None
        best = attempt(bounds | {p.columns[discharge]: (0., 0.) for p in enabled})
        if ready:
            return ready if not best or rank(ready) < rank(best) else best
        if not self.order:
            # Only guide the search. If the load needs battery support, leave
            # its timing open until we have a physical order to check.
            return best or self._dispatch(deadline, bounds)

        # An early withdrawal may be impossible even though a later one is
        # essential. Any withdrawal leaves the reserve intact thereafter.
        pending = [(0, len(enabled) - 1)]
        while pending:
            first, last = pending.pop()
            trial = bounds.copy()
            for part in enabled[:first]:
                trial[part.columns[discharge]] = (0., 0.)
            for part in enabled[last:]:
                trial[part.ess_stock] = floor(part)
            candidate = attempt(trial)
            if candidate is None or (best and rank(best) <= rank(candidate)):
                continue
            x = candidate.values
            violations = [
                i for i, part in enumerate(enabled[first:last], first)
                if x[part.columns[discharge]] > 0 and x[part.ess_stock] < minimum - 1e-9
            ]
            if not violations:
                best = candidate
                continue
            # Either reach the reserve by this withdrawal or defer all
            # withdrawals past it. Neither restriction leaks into the other.
            split = violations[len(violations) // 2]
            pending.extend(((split + 1, last), (first, split)))
        if best is None:
            raise Miss("Infeasible discharge from reserve")
        return best

    def _dispatch(self, deadline: float, bounds: dict[int, tuple[float, float]]) -> Solution:
        """Preserve as much forecast headroom as feasible inside this higher-priority domain."""
        column = self.retained
        if column is None:
            return self.session.solve(deadline, bounds)
        full = self.matrix.hi[column]
        try:
            fixed = {i: (self.matrix.hi[i], self.matrix.hi[i]) for i in self.credits}
            return self.session.solve(deadline, bounds | fixed)
        except Miss as error:
            if "Infeasible" not in str(error):
                raise
        retained = min(full, max(0., self.session.maximize(column, deadline, bounds)))
        return self.session.solve(deadline, bounds | {column: (retained, full)})

    def guidance(self, deadline: float) -> tuple[float, ...]:
        x = self.allocate(deadline, {}).values
        return tuple(max(0.0, x[p.columns[0]] / p.span.interval.hours) for p in self.pieces)
