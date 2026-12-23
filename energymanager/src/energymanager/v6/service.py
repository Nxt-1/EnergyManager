"""Evidence for the service domain of one request. No authority to change a cap."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite

from ..domain import instant
from ..ev_timing import routine_off_remaining
from .linear import Miss
from .replay import Command, Replay
from .request import Request


@dataclass(frozen=True, slots=True)
class Reference:
    identity: str
    goal: str
    revision: int
    end: datetime
    allowance: float
    ceiling: float
    dose: float
    usable: bool


def reference(req: Request) -> Reference | None:
    context = json.loads(req.context_bytes)
    raw = context.get("manual")
    if raw is None:
        return None
    c, o = req.caps, req.observation
    try:
        g = next(g for g in req.goals if g.id == raw["goal"])
        start, target, earned = raw["reference_kwh"], raw["target_kwh"], raw["delivered_kwh"]
        counter = context["counter"]
        if not all(type(x) in (float, int) and isfinite(x) and x >= 0 for x in (start, target, earned)):
            raise ValueError("Invalid reference quantities")
        valid = (
            raw["enabled"] is True
            and raw["confirmed"] is True
            and o.connected
            and o.ev_state_known
            and counter["available"] is True
            and raw["counter_source"] == counter["source"]
            and raw["segment"] == counter["segment"]
            and bool(raw["segment"])
            and bool(raw["counter_source"])
            and raw["capacity_kwh"] == c.ev_capacity_kwh
            and raw["efficiency"] == c.ev_efficiency
            and g.revision == raw["revision"]
            and g.deadline == instant(raw["deadline"])
            and req.start < g.deadline <= req.end
            and target == g.target(c, req.policy)
            and start <= c.ev_capacity_kwh
            and bool(raw["identity"])
            and counter["battery_kwh"] == earned
        )
        limit = max(start, target)
        remaining = max(0.0, min(target - start - earned, limit - o.ev_kwh)) if valid else 0.0
        dose = (
            c.minimum_current_a
            * min(c.phases)
            * c.voltage
            * c.ev_efficiency
            * req.policy.control_period_seconds
            / 3600000
        )
        return Reference(raw["identity"], g.id, g.revision, g.deadline, remaining, limit, dose, valid)
    except (StopIteration, KeyError, ValueError, TypeError, AttributeError):
        # A stale/missing reference cannot authorize any new EV work.
        # Leave the household planning path available.
        return Reference("", "", 0, req.start, 0.0, 0.0, 0.0, False)


@dataclass(frozen=True, slots=True)
class Scope:
    partial: bool = False
    manual: Reference | None = None
    advisory: bool = False
    recovery: datetime | None = None
    unknown: bool = False
    terminal_unknown: datetime | None = None
    household: bool = False

    @classmethod
    def capture(cls, req: Request, partial: bool = False) -> Scope:
        ctx = json.loads(req.context_bytes)
        record = ctx["recovery"]
        cutoff = None
        if record:
            cutoff = instant(record["solar_wait_until"])
            if (
                instant(record["used_at"]) > req.start
                or abs(req.caps.ess_automatic_kwh - req.observation.ess_kwh - record["measured_deficit_kwh"])
                > 1e-9
                or record["measured_deficit_kwh"] <= 0
            ):
                raise Miss("Invalid measured recovery")
        external = min(
            (
                g.deadline
                for g in req.goals
                if g.kind == "trip"
                and req.start < g.deadline <= req.end
                and g.withdrawal(req.policy)
                + req.policy.arrival_reserve_km * req.policy.consumption_kwh_per_100km / 100
                > req.caps.ev_capacity_kwh
            ),
            default=None,
        )
        return cls(partial, reference(req), False, cutoff, not req.observation.ev_state_known, external)


@dataclass(frozen=True, slots=True)
class Delivery:
    identity: str
    at: datetime
    target: float
    stock: float | None
    shortfall: float | None
    status: str
    credited: float
    revision: int


@dataclass(frozen=True, slots=True)
class Justification:
    at: datetime
    goal: str
    deadline: datetime
    prior_drives: float
    cumulative: float
    residual: float


def outcomes(req: Request, trace: Replay, scope: Scope) -> tuple[Delivery, ...]:
    manual = scope.manual
    delivered = prior = 0.0
    limits: dict[datetime, float] = {}
    goals = []
    previous = 0.0
    revisions = {g.id: g.revision for g in req.goals}
    for checkpoint in trace.checkpoints:
        limits[checkpoint.at] = max(limits.get(checkpoint.at, 0.0), checkpoint.target)
    by_time = {s.end: s for s in trace.segments}
    for t, target in sorted(limits.items()):
        group = [g for g in trace.checkpoints if g.at == t]
        stock = by_time[t].ev_end_before_drive
        cumulative = max(previous, target + prior - req.observation.ev_kwh)
        if stock is not None:
            delivered = stock + prior - req.observation.ev_kwh
        # Apply the positive part before saturation. Expired work can
        # never create a negative upper bound on the next tranche.
        credit = min(cumulative - previous, max(0.0, delivered - previous)) if stock is not None else 0.0
        for g in group:
            gap = None if stock is None else max(0.0, g.target - stock)
            status = "unknown" if gap is None else "met" if gap <= 1e-9 else "shortfall"
            if status == "shortfall" and manual and (not scope.advisory or g.identity == manual.goal):
                if scope.household:
                    status = "unresolved"
                elif (
                    not manual.usable
                    or g.at > manual.end
                    or (g.identity == manual.goal and gap is not None and gap > manual.dose)
                ):
                    status = "reference_required"
                elif g.identity == manual.goal and gap is not None and gap <= manual.dose:
                    status = "dose_guard"
            # One chronological credit, even for coincident equal targets.
            # It never ranks competing service.
            goals.append(
                Delivery(
                    g.identity,
                    t,
                    g.target,
                    stock,
                    gap,
                    status,
                    credit if g.target == target else 0.0,
                    revisions[g.identity],
                )
            )
            if g.target == target:
                credit = 0.0
        previous = cumulative
        prior += sum(g.withdrawal for g in group)
    return tuple(goals)


def manual_check(req: Request, trace: Replay, scope: Scope) -> float:
    manual = scope.manual
    delivered = 0.0
    for seg in trace.segments:
        if not seg.ev_kw:
            continue
        delivered += seg.ev_kw * (seg.end - seg.start).total_seconds() * req.caps.ev_efficiency / 3600
        if (
            manual
            and not scope.advisory
            and (
                not manual.usable
                or seg.end > manual.end
                or delivered > manual.allowance + 1e-9
                or seg.ev_end_before_drive is None
                or seg.ev_end_before_drive > manual.ceiling + 1e-9
            )
        ):
            raise Miss("Manual scope exceeded")
    if (
        manual
        and not scope.household
        and not scope.advisory
        and manual.usable
        and manual.allowance - delivered > manual.dose + 1e-9
    ):
        raise Miss("Unverified manual completion")
    return delivered


@dataclass(frozen=True, slots=True)
class Proof:
    kind: str
    requirement: str
    at: datetime
    upper: float
    required: float
    request: str


def supply_proof(req: Request) -> Proof | None:
    """Optimistic pointwise upper bound. Even ignore all appliance loads,
    quarter limits, charger latency, absence and ESS stock depletion."""
    from .chronology import Sources

    c = req.caps
    src = Sources(req)
    start = req.start
    points = sorted(
        {
            start,
            req.end,
            *(p.start for s in req.series for p in s.periods if start < p.start < req.end),
            *(g.deadline for g in req.goals if start < g.deadline <= req.end),
        }
    )
    stock = req.observation.ev_kwh
    for t, end in zip(points, points[1:]):
        supply = c.grid_connection_kw + src.at("pv_ac", t) + c.ac_discharge_kw - src.at("house", t)
        power = min(max(c.phases) * c.maximum_current_a * c.voltage / 1000, max(0.0, supply))
        stock = min(c.ev_capacity_kwh, stock + (end - t).total_seconds() * power * c.ev_efficiency / 3600)
        group = [g for g in req.goals if g.deadline == end]
        for g in group:
            if stock < g.target(c, req.policy) - 1e-9:
                return Proof("connection_and_supply", g.id, end, stock, g.target(c, req.policy), req.digest)
        if any(
            g.kind == "trip"
            and g.withdrawal(req.policy)
            + req.policy.arrival_reserve_km * req.policy.consumption_kwh_per_100km / 100
            > c.ev_capacity_kwh
            for g in group
        ):
            return None
        stock -= sum(g.withdrawal(req.policy) for g in group)
        if stock < 0:
            return None
    return None


def entry(req: Request) -> tuple[datetime, tuple[int, int]]:
    execution = json.loads(req.execution_bytes)
    until = instant(execution["commitment_until"])
    release = max(req.hold, until)
    hold = routine_off_remaining(req.start, execution["charger"])
    if hold:
        release = max(release, req.start + timedelta(seconds=hold))
    if hold or req.start < until or req.observation.ev_power_kw > 0:
        return release, (
            execution["initial_phase"],
            execution["charger"].get("current_a") or req.caps.minimum_current_a,
        )
    return release, (0, 0)


def idle_commands(req: Request) -> tuple[Command, ...]:
    release, opening = entry(req)
    idle = {req.start: opening}
    if release < req.end:
        idle[release] = (0, 0)
    if release > req.start and opening == (0, 0):
        idle = {req.start: opening}
    return tuple(Command(f"request_{i}", t, *pair) for i, (t, pair) in enumerate(idle.items()))
