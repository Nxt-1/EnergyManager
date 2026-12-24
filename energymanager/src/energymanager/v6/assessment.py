"""Independent concurrent service and bill checks on top of package 1 physical replay."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .chronology import Sources
from .linear import Miss
from .preferences import Metrics, Score, metrics, pressure, score
from .recovery import Priority, verify_priority
from .replay import Candidate, replay
from .request import Request, quarter
from .service import Delivery, Justification, Scope, manual_check, outcomes
from .startup import check_starts


@dataclass(frozen=True, slots=True)
class Bill:
    purchase: float
    income: float
    capacity: float
    ev_value: float
    ess_value: float

    @property
    def cash(self) -> float:
        return self.purchase - self.income + self.capacity

    @property
    def score(self) -> float:
        return self.cash + self.ev_value + self.ess_value


@dataclass(frozen=True, slots=True)
class Run:
    identity: str
    start: datetime
    mean_finish: datetime
    tail: datetime
    deadline: datetime
    running: bool


@dataclass(frozen=True, slots=True)
class Assessment:
    bill: Bill
    imports: tuple[tuple[datetime, float], ...]
    ev: float | None
    ess: float
    goals: tuple[Delivery, ...]
    charged: float
    above: tuple[Justification, ...]
    priority: Priority | None
    runs: tuple[Run, ...]
    preferences: Metrics


def rating(req: Request, audit: Assessment, limits: dict[datetime, float]) -> Score:
    weighted = pressure(dict(audit.imports), limits, req.observation.quarter_import_kwh)
    return score(audit.bill.score, audit.preferences, audit.charged, weighted)


def retained_headroom(req: Request, audit: Assessment, limits: dict[datetime, float]) -> float:
    margins = req.headroom()
    return sum(min(margins[q], max(0., limits[q] - amount)) for q, amount in audit.imports if q in margins)


def allocation_rank(req: Request, audit: Assessment, limits: dict[datetime, float]) -> tuple[float, float]:
    return -round(retained_headroom(req, audit, limits), 9), rating(req, audit, limits).total


def normal_ev_threshold(req: Request) -> float:
    """EV stock in kWh above which a charging increment needs justification."""
    return req.caps.ev_capacity_kwh * req.policy.normal_soc_percent / 100 + 1e-9


def assess(
    req: Request,
    candidate: Candidate,
    scope: Scope | None = None,
    bound: Priority | None = None,
    *,
    limits: dict[datetime, float] | None = None,
) -> Assessment:
    scope = scope or Scope.capture(req)
    if replace(scope, advisory=False, household=False) != Scope.capture(req, scope.partial):
        raise Miss("Stale service scope")
    if scope.household:
        from .service import idle_commands

        if not scope.manual or scope.advisory or candidate.commands != idle_commands(req):
            raise Miss("New EV instruction in household fallback")
    result = replay(req, req, candidate)
    o, c, p = req.observation, req.caps, req.policy
    goals = outcomes(req, result, scope)
    if not scope.partial and any(g.status == "shortfall" for g in goals):
        raise Miss("Incomplete service")
    terminal = scope.terminal_unknown
    if scope.partial or scope.manual:
        for seg in result.segments:
            if (
                seg.ev_end_before_drive is not None
                and sum(g.withdrawal for g in result.checkpoints if g.at == seg.end) > seg.ev_end_before_drive
            ):
                terminal = min(terminal or seg.end, seg.end)
                break
    if result.ev_end is None and not (scope.unknown or terminal):
        raise Miss("Unknown service")
    charged = manual_check(req, result, scope)
    if scope.recovery and (bound is None or bound.cutoff != scope.recovery):
        raise Miss("Missing recovery proof")
    priority = verify_priority(req, candidate, result, bound) if bound else None
    above = []
    cumulative = 0.0
    zone = ZoneInfo(p.timezone)
    opening = req.start.astimezone(zone).strftime("%Y-%m")
    background: dict[datetime, float] = defaultdict(float)
    background[quarter(req.start, zone)] = o.quarter_import_kwh
    purchase = income = 0.0
    src = Sources(req)
    withdrawals: dict[datetime, float] = defaultdict(float)
    for check in result.checkpoints:
        withdrawals[check.at] += check.withdrawal
    normal = normal_ev_threshold(req)
    for s in result.segments:
        row = candidate.dispatch[s.dispatch_index]
        t = s.start
        h = (s.end - t).total_seconds() / 3600
        purchase += h * row.import_kw * src.at("purchase", t)
        income += h * row.export_kw * src.at("sale", t)
        usable = min(c.ac_discharge_kw, c.ac_discharge_efficiency * src.at("pv_dc", t))
        background[quarter(t, zone)] += h * max(0.0, src.at("house", t) - src.at("pv_ac", t) - usable)
        if s.ev_end_before_drive is None:
            if (scope.unknown or terminal and t >= terminal) and not s.ev_kw:
                continue
            raise Miss("Unknown EV stock")
        cumulative += h * s.ev_kw * c.ev_efficiency
        if s.ev_kw and s.ev_end_before_drive > normal:
            # Justification must still be live when the increment is delivered.
            for goal in result.checkpoints:
                prior = sum(w for at, w in withdrawals.items() if at < goal.at)
                residual = goal.target + prior - o.ev_kwh - cumulative
                if goal.at >= s.end and (not terminal or goal.at <= terminal) and residual >= -1e-9:
                    above.append(
                        Justification(s.end, goal.identity, goal.at, prior, cumulative, max(0.0, residual))
                    )
                    break
            else:
                raise Miss("Unjustified above-normal increment")
        stock = s.ev_end_before_drive - withdrawals.get(s.end, 0.0)
        if stock < -1e-9 and s.end != terminal:
            raise Miss("Invalid post-trip stock")

    def base(month: str) -> float:
        return max(p.billing_floor_kw, o.monthly_peak_kw if month == opening else 0.0)

    caps = {}
    for q, energy in result.imports_kwh:
        allowed = (
            max(background[q], base(q.astimezone(zone).strftime("%Y-%m")) / 4)
            if limits is None
            else limits[q]
        )
        caps[q] = min(c.grid_connection_kw / 4, allowed)
        if energy > caps[q] + 1e-9:
            raise Miss("Quarter authority exceeded")
    check_starts(req, candidate, result, scope, caps)
    capacity = sum(max(0.0, kw - base(month)) * p.capacity_eur_kw_month for month, kw in result.monthly_kw)
    bill = Bill(
        purchase,
        income,
        capacity,
        (o.ev_kwh - (result.ev_end or 0.0)) * p.ev_value_eur_kwh if not scope.unknown else 0.0,
        (o.ess_kwh - result.ess_end) * p.ess_value_eur_kwh,
    )
    starts = dict(candidate.starts)
    runs = tuple(
        Run(
            a.identity,
            starts[a.identity],
            starts[a.identity] + timedelta(seconds=a.mean_seconds),
            starts[a.identity] + timedelta(seconds=a.points[-1][0]),
            a.deadline,
            a.actual_start is not None,
        )
        for a in req.appliances
    )
    return Assessment(
        bill,
        result.imports_kwh,
        result.ev_end,
        result.ess_end,
        goals,
        charged,
        tuple(above),
        priority,
        runs,
        metrics(req, candidate, result),
    )
