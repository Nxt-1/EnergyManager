"""Calibrated score for the replacement joint planner.

The current coefficients integrate stock and required credit on the interval
endpoints. A protocol-path formulation can replace those coefficients with
integrals on its finer event grid without changing the preference weights.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from .domain import instant
from .execution import transition_trace
from .required_work import required_envelope
from .validation import accounting

if TYPE_CHECKING:
    from .optimization import JointModel


INTERRUPTION_EUR = .05
MAX_READINESS_EUR = .001
OPTIONAL_CARE_EUR_PER_DAY = .25
REQUIRED_CARE_RATIO = .5
CARE_KNEE_WEIGHT = 3.
COST_SCALE = 1000.
TOL = 1e-8


@dataclass(frozen=True)
class RequiredTranche:
    checkpoint: int
    previous_kwh: float
    cumulative_kwh: float
    released_at: datetime
    deadline: datetime

    @property
    def window_hours(self) -> float:
        return (self.deadline - self.released_at).total_seconds() / 3600


class JointScore:
    """Add preference rows to one physical model and rescore its returned trajectories."""

    def __init__(self, model: JointModel) -> None:
        self.snapshot = model.snapshot
        reference = (self.snapshot.execution or {}).get("required_work_reference") or {}
        self.released_at = instant(reference.get("released_at", self.snapshot.intervals[0].start))
        self.entered_stock = float(reference.get("initial_ev_kwh", self.snapshot.observation.ev_kwh))
        self.entered_credit = float(reference.get("earned_kwh", 0.))
        self.readiness_offset_eur = 0.
        execution = self.snapshot.execution or {}
        pending_phase = bool((execution.get("charger") or {}).get("phase_committed"))
        ready = instant(execution.get("ready_at", self.snapshot.intervals[0].start))
        self.confirmed_phase_work = [pending_phase and interval.start < ready for interval in self.snapshot.intervals]
        self.initial_active = self.snapshot.intervals[0].available and (
            self.snapshot.observation.ev_power_kw > .1 or pending_phase)
        self.initial_seen = self.initial_active or self.entered_credit > TOL
        self.tranches = self.required_tranches(reference.get("tranches"))
        origins = reference.get("origins")
        self.normalization_kwh = (origins[-1]["through_kwh"] if origins else
                                  self.tranches[-1].cumulative_kwh if self.tranches else 0.)
        self.care_caps = self.required_care_caps()
        self.objective = defaultdict(float, model.economic)
        self.add_interruptions(model)
        self.add_readiness(model)
        self.add_care(model)
        self.coefficients = {column: coefficient * COST_SCALE for column, coefficient in self.objective.items()}

    def required_tranches(self, windows: list[dict] | None) -> list[RequiredTranche]:
        s = self.snapshot
        if windows is not None:
            tranches = []
            for window in windows:
                deadline = instant(window["reference_deadline"])
                end = min(deadline, instant(window["deadline"]))
                checkpoint = s.checkpoint_index(end)
                if checkpoint:
                    tranches.append(RequiredTranche(checkpoint, window["from_kwh"], window["through_kwh"],
                                                     instant(window["released_at"]), deadline))
            return tranches
        tranches = []
        previous = 0.
        for deadline, need in required_envelope(s, self.entered_stock):
            tranches.append(RequiredTranche(s.checkpoint_index(deadline), previous, need, self.released_at, deadline))
            previous = need
        return tranches

    def required_care_caps(self) -> list[float]:
        s = self.snapshot
        future: dict[int, float] = defaultdict(float)
        for goal in s.goals:
            if s.intervals[0].start < goal.deadline <= s.intervals[-1].end:
                k = s.checkpoint_index(goal.deadline)
                if s.ev_known_at(k):
                    future[k] = max(future[k], goal.target(s.capabilities, s.policy))
        caps = [0.] * len(s.intervals)
        target = 0.
        for t in range(len(s.intervals) - 1, -1, -1):
            if s.intervals[t].withdrawal_kwh or not s.ev_known_at(t):
                target = 0.
            target = max(target, future[t + 1])
            caps[t] = target if s.ev_known_at(t) else 0.
        return caps

    def add_interruptions(self, model: JointModel) -> None:
        s, m = self.snapshot, model.linear
        n = len(s.intervals)
        active = [[(m.variables[name][t], 1.) for name in ("one", "three")] for t in range(n)]
        seen = m.variable("score_seen_work", n + 1, 1.)
        resumed = m.variable("score_interruption", n, 1.)
        m.equality([(seen[0], 1.)], float(self.initial_seen))
        for t, interval in enumerate(s.intervals):
            if not interval.available or not s.ev_known_at(t):
                m.equality([(seen[t + 1], 1.)])
                m.equality([(resumed[t], 1.)])
                continue
            now = active[t]
            previous = [(column, -coefficient) for column, coefficient in active[t - 1]] if t else []
            occupied = float(self.confirmed_phase_work[t])
            previous_occupied = float(self.confirmed_phase_work[t - 1] if t else self.initial_active)
            m.row([(seen[t + 1], 1.), (seen[t], -1.)], lower=0.)
            m.row([(seen[t + 1], -1.), *now], upper=-occupied)
            m.row([(seen[t + 1], -1.), (seen[t], 1.), *now], lower=-occupied)
            m.row([(resumed[t], -1.), (seen[t], 1.), *now, *previous],
                  upper=1. + previous_occupied - occupied)
            self.objective[resumed[t]] += INTERRUPTION_EUR

    def add_readiness(self, model: JointModel) -> None:
        if not self.tranches:
            return
        s, m = self.snapshot, model.linear
        total = self.normalization_kwh
        big = s.capabilities.ev_capacity_kwh + self.entered_credit + sum(i.withdrawal_kwh for i in s.intervals)
        start = s.intervals[0].start
        powers = m.variables["grid_cumulative"], m.variables["non_grid_cumulative"]
        for tranche in self.tranches:
            deadline = s.intervals[tranche.checkpoint - 1].end
            window_h = tranche.window_hours
            remaining_h = (deadline - start).total_seconds() / 3600
            already_credited = min(tranche.cumulative_kwh, self.entered_credit) - min(
                tranche.previous_kwh, self.entered_credit)
            self.readiness_offset_eur += MAX_READINESS_EUR * already_credited * remaining_h / (total * window_h)
            for cap, sign in ((tranche.cumulative_kwh, -1.), (tranche.previous_kwh, 1.)):
                if cap <= TOL:
                    continue
                scope = (tranche, cap, sign)
                credits = m.variable("score_credit", tranche.checkpoint + 1, cap, scope=scope)
                saturated = m.variable("score_credit_saturation", len(credits), 1., integer=True, scope=scope)
                for k, (credit, at_cap) in enumerate(zip(credits, saturated)):
                    charged = [(flow[k], -1.) for flow in powers]
                    m.row([(credit, 1.), *charged], upper=self.entered_credit)
                    m.row([(credit, 1.), (at_cap, big), *charged], lower=self.entered_credit)
                    m.row([(credit, 1.), (at_cap, -cap)], lower=0.)
                    left_h = s.intervals[k - 1].hours if k else 0.
                    right_h = s.intervals[k].hours if k < tranche.checkpoint else 0.
                    self.objective[credit] += sign * MAX_READINESS_EUR * (left_h + right_h) / (2 * total * window_h)
                # Appended columns participate in the solver but are not dispatch flows.
                m.variables.pop("score_credit")
                m.variables.pop("score_credit_saturation")

    def care_value(self, energy: float, required: float) -> float:
        capacity = self.snapshot.capabilities.ev_capacity_kwh

        def curve(stock: float) -> float:
            soc = stock / capacity
            return (max(0., soc - .8) + CARE_KNEE_WEIGHT * max(0., soc - .95)) / (.2 + .05 * CARE_KNEE_WEIGHT)

        return OPTIONAL_CARE_EUR_PER_DAY * (
            curve(energy) - (1. - REQUIRED_CARE_RATIO) * curve(min(energy, required))
        )

    def add_care(self, model: JointModel) -> None:
        s, m = self.snapshot, model.linear
        energy = m.variables["ev_energy"]
        capacity = s.capabilities.ev_capacity_kwh
        for t, interval in enumerate(s.intervals):
            if not s.ev_known_at(t) or not interval.ev_state_known:
                continue
            required = min(capacity, self.care_caps[t])
            cuts = sorted({0., .8 * capacity, .95 * capacity, capacity, required})
            for endpoint, withdrawal in ((t, 0.), (t + 1, interval.withdrawal_kwh)):
                stock = energy[endpoint]
                care = m.variable("score_care", 1, OPTIONAL_CARE_EUR_PER_DAY, scope=(t, endpoint))[0]
                for low, high in zip(cuts, cuts[1:]):
                    minimum = self.care_value(low, required)
                    slope = (self.care_value(high, required) - minimum) / (high - low)
                    m.row([(care, 1.), (stock, -slope)], lower=minimum + slope * (withdrawal - low))
                self.objective[care] += interval.hours / 48
                m.variables.pop("score_care")

    def evaluate(self, flows: dict[str, list[float]]) -> dict[str, float]:
        """Recompute costs and preferences from delivery and stock, outside the solver."""
        s = self.snapshot
        seen, previous = self.initial_seen, self.initial_active
        interruptions = 0
        charged = [self.entered_credit]
        care = 0.
        for t, interval in enumerate(s.intervals):
            if interval.available and s.ev_known_at(t):
                active = self.confirmed_phase_work[t] or flows["one"][t] + flows["three"][t] > .5
                interruptions += int(active and seen and not previous)
                seen, previous = seen or active, active
            else:
                seen = previous = False
            charged.append(charged[-1] + sum(flows[name][t] for name in ("grid_ev", "pv_ev", "solar_dis_ev", "grid_dis_ev") if name in flows)
                           * interval.hours * s.capabilities.ev_efficiency)
            if s.ev_known_at(t) and interval.ev_state_known:
                care += interval.hours / 48 * (
                    self.care_value(flows["ev_energy"][t], self.care_caps[t])
                    + self.care_value(flows["ev_energy"][t + 1] + interval.withdrawal_kwh, self.care_caps[t])
                )
        readiness = 0.
        if self.tranches:
            total = self.normalization_kwh
            for tranche in self.tranches:
                window_h = tranche.window_hours
                cap = tranche.cumulative_kwh - tranche.previous_kwh
                prior = min(cap, max(0., self.entered_credit - tranche.previous_kwh))
                credits = [min(cap, max(0., kwh - tranche.previous_kwh)) - prior
                           for kwh in charged[:tranche.checkpoint + 1]]
                readiness += sum(s.intervals[t].hours * (credits[t] + credits[t + 1]) / 2
                                 for t in range(tranche.checkpoint)) / (total * window_h)
        finance = accounting(s, flows)["comparison_eur"]
        return {"financial_eur": finance, "interruptions": float(interruptions),
                "interruption_eur": interruptions * INTERRUPTION_EUR, "required_readiness": readiness,
                "readiness_reward_eur": readiness * MAX_READINESS_EUR, "battery_care_eur": care,
                "objective_eur": finance + interruptions * INTERRUPTION_EUR - readiness * MAX_READINESS_EUR + care}

    def audit_timing(self, flows: dict[str, list[float]], *, full_intervals: bool = False) -> dict[str, float]:
        """Integrate credit and piecewise-linear care on the checked power trace."""
        s, c = self.snapshot, self.snapshot.capabilities
        trace = (
            transition_trace(s, flows["amps_one"], flows["amps_three"], None if full_intervals else flows["ev_energy"])
            if s.execution is not None
            else [[(interval.start, interval.end, sum(
                flows[name][t] for name in ("grid_ev", "pv_ev", "solar_dis_ev", "grid_dis_ev") if name in flows
            ))] for t, interval in enumerate(s.intervals)]
        )
        horizon_start = s.intervals[0].start
        checkpoints = [(s.intervals[tranche.checkpoint - 1].end - horizon_start).total_seconds() / 3600
                       for tranche in self.tranches]
        work_total = self.normalization_kwh
        care = readiness = 0.
        charged = self.entered_credit
        for t, segments in enumerate(trace):
            stock = flows["ev_energy"][t]
            required = self.care_caps[t]
            known = s.ev_known_at(t) and s.intervals[t].ev_state_known
            care_cuts = sorted({.8 * c.ev_capacity_kwh, .95 * c.ev_capacity_kwh, required})
            for left, right, power in segments:
                hours = (right - left).total_seconds() / 3600
                rate = power * c.ev_efficiency
                change = hours * rate
                if rate > TOL and work_total:
                    start_h = (left - horizon_start).total_seconds() / 3600
                    for tranche, window_h in zip(self.tranches, checkpoints):
                        if start_h >= window_h or tranche.cumulative_kwh <= charged:
                            continue
                        begin = max(0., (tranche.previous_kwh - charged) / rate)
                        end = min(hours, window_h - start_h, (tranche.cumulative_kwh - charged) / rate)
                        if end > begin:
                            lead_h = window_h - start_h - (begin + end) / 2
                            # The modeled interval integral accrues only through
                            # the earlier of the original and current deadline.
                            readiness += rate * (end - begin) * lead_h / (work_total * tranche.window_hours)
                if known:
                    if rate > TOL:
                        points = [stock, *(cut for cut in care_cuts if stock < cut < stock + change), stock + change]
                        for begin_stock, end_stock in zip(points, points[1:]):
                            average = (self.care_value(begin_stock, required) + self.care_value(end_stock, required)) / 2
                            care += average * (end_stock - begin_stock) / (24 * rate)
                    else:
                        care += self.care_value(stock, required) * hours / 24
                stock += change
                charged += change
        return {"event_readiness_reward_eur": readiness * MAX_READINESS_EUR, "event_battery_care_eur": care}
