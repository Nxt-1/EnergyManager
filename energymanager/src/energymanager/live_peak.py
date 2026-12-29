"""Measured quarter energy and conservative response-aware import projection."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from math import ceil, isfinite
from typing import Any
from zoneinfo import ZoneInfo

from .appliance_plan import CycleCurve
from .domain import Capabilities, Observation, Policy, instant
from .ev_power import exposure_kw
from .ev_timing import CURRENT_STEP_SECONDS, ROUTINE_OFF_SECONDS, routine_off_remaining


def start_fits(plan: dict[str, Any], grants: list[dict[str, Any]], at: datetime,
               observation: Observation, policy: Policy, connection_kw: float, *,
               outstanding_ev_kw: float = 0., next_prefix_kwh: float = 0.) -> bool:
    """Check remaining joint imports through the complete noninterruptible tail."""
    task = plan["appliance"]
    start = instant(task["planned_start"])
    if at < start:
        return False
    if (task.get("deadline") and not task.get("asap")
            and at + timedelta(seconds=task["mean_duration_seconds"]) > instant(task["deadline"])):
        return False
    tail = instant(task["accounting_end"]) + (at - start)
    # A late send can move demand across source, grant or quarter edges.
    # Do not credit any hoped-for savings from the displaced earlier load.
    curve = None
    if at > start:
        if not task.get("points") or not task.get("deadline"):
            return False
        curve = CycleCurve(task["points"])
    # Follow the shifted profile once, even when the plan has thousands of short intervals.
    edges = (at + timedelta(seconds=t) for t in curve.times) if curve else iter(())
    edge = next(edges, None)
    zone = ZoneInfo(policy.timezone)
    q = at.replace(minute=at.minute // 15 * 15, second=0, microsecond=0)
    first = q
    prefix = observation.quarter_import_kwh
    if (observation.at < first or observation.at > at or tail <= at
            or not all(isfinite(x) and x >= 0 for x in (prefix, observation.monthly_peak_kw))):
        return False
    flows = plan["flows"]
    response = at + timedelta(seconds=policy.measurement_max_age_seconds + policy.control_period_seconds)
    rows = iter(zip(plan["intervals"], flows["import_kw"], flows.get("ev_kw", [0.] * len(plan["intervals"])), strict=True))
    row = next(rows, None)
    # Never replace an unmetered gap with expected plan imports.
    prefix += connection_kw * (at - observation.at).total_seconds() / 3600
    cursor = at
    while q < tail:
        end = q + timedelta(minutes=15)
        baseline = policy.billing_floor_kw
        if q.astimezone(zone).strftime("%Y-%m") == at.astimezone(zone).strftime("%Y-%m"):
            baseline = max(baseline, observation.monthly_peak_kw)
        while cursor < end:
            while row and instant(row[0]["end"]) <= cursor:
                row = next(rows, None)
            if not row or instant(row[0]["start"]) > cursor:
                return False
            until = min(end, instant(row[0]["end"]))
            expiries = [instant(g["expiry"]) for g in grants if cursor < instant(g["expiry"]) < until]
            if expiries:
                until = min(expiries)
            cap = max([baseline / 4] + [value for g in grants if cursor < instant(g["expiry"])
                                       for opening, value in g["caps"] if instant(opening) == q])
            extra = 0.
            if curve is not None:
                while edge is not None and edge <= cursor:
                    edge = next(edges, None)
                if edge is not None:
                    until = min(until, edge)
                extra = max(0., curve.mean_kw(at, cursor, until, task["idle_w"]) - row[0]["dishwasher_kw"])
            if cursor < response and outstanding_ev_kw > row[2]:
                until = min(until, response)
                extra += outstanding_ev_kw - row[2]
            if row[1] + extra > connection_kw + 1e-9:
                return False
            energy = (row[1] + extra) * (until - cursor).total_seconds() / 3600
            if energy > 0 and prefix + energy > cap + 1e-9:
                return False
            prefix += energy
            cursor = until
        q, prefix = end, next_prefix_kwh if q == first else 0.
    return True


@dataclass(frozen=True)
class PeakProjection:
    ev_kw: float
    import_kw: float
    threatened: bool
    unavoidable_kwh: float
    prefix_kwh: float


@dataclass(frozen=True)
class DirectPeak:
    import_kw: float
    prefix_kwh: float
    monthly_peak_kw: float
    ess_kw: float
    ess_kwh: float
    pv_dc_kw: float
    response_confirmed: bool
    available_victron_units: int = 1
    measured_ess_kw: float | None = None
    prefix_at: datetime | None = None
    ev_meter_ready: bool = False
    ev_at_meter_kw: float | None = None
    solar_surplus_kw: float | None = None
    unassisted_import_kw: float | None = None
    retained_supply_kw: float = 0.
    net_demand_at_meter_kw: float | None = None
    next_prefix_kwh: float = 0.

    @property
    def ev_support_confirmed(self) -> bool:
        return self.response_confirmed or self.ev_meter_ready

    @property
    def can_increase_ev(self) -> bool:
        """A usable import baseline still requires the separate per-amp exposure check."""
        return self.ev_support_confirmed or self.unassisted_import_kw is not None

    @property
    def ev_meter_wait(self) -> str:
        if self.prefix_at is None:
            return "Waiting for a valid P1 quarter-hour reading"
        return "Waiting for P1 confirmation of available grid capacity"

    def ev_support(self, observation: Observation) -> float:
        latest = self.measured_ess_kw if self.measured_ess_kw is not None else observation.ess_power_kw
        verified = self.ess_kw if self.ev_support_confirmed else self.retained_supply_kw
        return max(0., min(verified, latest, observation.ess_power_kw))

    def non_ev_import(self, observation: Observation, charger: dict[str, Any] | None = None) -> float:
        """Bound grid demand before adding the proposed EV load to the last P1 reading."""
        measured = max(0., observation.ev_power_kw)
        included = measured if self.ev_at_meter_kw is None else min(measured, self.ev_at_meter_kw)
        latest = self.measured_ess_kw if self.measured_ess_kw is not None else observation.ess_power_kw
        # A submitted START already exposes us to EV demand. Keep counting that
        # demand, without adding the outstanding inverter request to P1 again.
        pending = ((charger or {}).get("pending") or {}).get("force", {}).get("value")
        issued = self.prefix_at is not None and (pending if pending is not None else (charger or {}).get("force")) == 2
        if self.unassisted_import_kw is not None and not issued:
            base = max(self.import_kw, self.unassisted_import_kw - self.ev_support(observation))
            return base - included + max(0., min(0., self.ess_kw) - latest)
        # Reduced supply or increased charging consumes room immediately. Never pre-credit the reverse.
        return self.import_kw - included + max(0., self.ess_kw - latest)


class LivePeak:
    def __init__(self, capabilities: Capabilities, policy: Policy) -> None:
        self.c, self.p = capabilities, policy
        self.quarter: datetime | None = None
        self.at: datetime | None = None
        self.import_kw = 0.0
        self.prefix_kwh = 0.0
        self.target_kw = 0.0
        self.overload_since: datetime | None = None

    def update_prefix(self, at: datetime, quarter: datetime, import_kw: float, meter_kwh: float) -> float:
        if quarter != self.quarter:
            self.prefix_kwh = 0.0
            self.quarter = quarter
            self.target_kw = 0.0
            self.overload_since = None
        if self.at is not None and self.at >= quarter:
            elapsed = max(0.0, (at - max(self.at, quarter)).total_seconds()) / 3600
            # A newer low meter prefix cannot erase conservative import already accounted for.
            self.prefix_kwh += self.import_kw * elapsed
        self.prefix_kwh = max(self.prefix_kwh, meter_kwh)
        self.at, self.import_kw = at, import_kw
        return self.prefix_kwh

    def protected_prefix(self, plan: dict[str, Any] | None, at: datetime, sample: datetime | None) -> float:
        # Keep uncertainty out of the measured/integrated ledger. Release
        # only this reserve when a valid total covers the adoption instant.
        bound = (plan or {}).get("handover_bound")
        if bound and self.quarter:
            adoption = instant(bound["at"])
            if self.quarter <= instant(bound["observed"]) <= adoption <= at and (sample is None or sample < adoption):
                elapsed = (at - adoption).total_seconds() / 3600
                return max(self.prefix_kwh, float(bound["prefix_upper_kwh"]) + self.c.grid_connection_kw * elapsed)
        return self.prefix_kwh

    def reserve(
        self, at: datetime, plan: dict[str, Any] | None, position: int | None, limit_kw: float, baseline_kw: float,
        direct: DirectPeak, ordinary_kw: float, measured_ev_kw: float, target_ev_kw: float, physical_kw: float,
    ) -> tuple[float | None, float]:
        """Project response from direct P1 energy and measured power, counting reserve only when needed."""
        quarter = at.replace(minute=at.minute // 15 * 15, second=0, microsecond=0)
        end = quarter + timedelta(minutes=15)
        self.update_prefix(at, quarter, direct.import_kw, direct.prefix_kwh)
        seconds = (end - at).total_seconds()
        wanted = baseline_kw
        if plan and position is not None and limit_kw > baseline_kw:
            intervals, flows = plan["intervals"], plan["flows"]
            planned_kwh = plan.get("initial_quarter_kwh", 0.) if instant(intervals[0]["start"]) >= quarter else 0.
            first = position
            while first and instant(intervals[first - 1]["end"]) > quarter:
                first -= 1
            for index in range(first, len(intervals)):
                interval = intervals[index]
                left, right = max(quarter, instant(interval["start"])), min(end, instant(interval["end"]))
                if left >= end:
                    break
                if right > left:
                    power_kw=flows["import_kw"][index]
                    planned_kwh += power_kw * (right - left).total_seconds() / 3600
            wanted = max(baseline_kw, min(limit_kw, planned_kwh * 4))
        demand_kw = direct.net_demand_at_meter_kw
        if demand_kw is None:
            # Direct P1 protection must still work without an export reading.
            demand_kw = direct.import_kw + direct.ess_kw
        import_without_override = max(0., demand_kw - max(ordinary_kw, 0.))
        prefix = self.protected_prefix(plan, at, direct.prefix_at)
        projected = prefix + import_without_override * seconds / 3600
        if not self.target_kw or wanted <= self.target_kw or projected <= self.target_kw * .25 + 1e-7:
            self.target_kw = wanted
        budget = max(0., self.target_kw * .25 - prefix)
        excess = import_without_override * seconds / 3600 - budget
        if excess <= 1e-7:
            self.overload_since = None
            return None, self.target_kw

        if self.overload_since is None:
            self.overload_since = at
        cycle = max(1., self.p.control_period_seconds)
        response = min(seconds, self.p.measurement_max_age_seconds)
        ev_reduction = max(0., measured_ev_kw - target_ev_kw)
        recoverable_by_ev = min(import_without_override, ev_reduction) * max(0., seconds - response) / 3600
        residual = max(0., excess - recoverable_by_ev)
        if residual <= 1e-7:
            return (0. if ordinary_kw < 0. else None), self.target_kw

        available_stock = max(0., direct.ess_kwh - self.c.ess_lower_kwh) * self.c.ac_discharge_efficiency
        estimated_kw = min(physical_kw, 2. * direct.available_victron_units)
        incremental_kw = max(0., estimated_kw - max(ordinary_kw, 0.))
        after_next_cycle = min(available_stock, incremental_kw * max(0., seconds - response - cycle) / 3600)
        sustained = (at - self.overload_since).total_seconds() >= self.p.sustained_deviation_seconds
        already_responding = direct.ess_kw > max(ordinary_kw, 0.) + .03
        if budget > 1e-7 and not sustained and not already_responding and residual < after_next_cycle:
            return (0. if ordinary_kw < 0. else None), self.target_kw

        # Stop charging first, and cover only the residual requirement after delayed EV response.
        additional_kw = residual * 3600 / max(cycle, seconds - response)
        if ev_reduction and import_without_override * response / 3600 > budget:
            additional_kw = max(additional_kw, import_without_override - budget * 3600 / max(cycle, response))
        return min(physical_kw, max(0., ordinary_kw) + additional_kw), self.target_kw

    def exposure_blocker(
        self, o: Observation, at: datetime, plan: dict[str, Any], position: int, power: float,
        remaining_kwh: float, deadline: datetime, grants: list[dict[str, Any]],
        direct: DirectPeak | None, charger: dict[str, Any] | None = None,
        *, unmetered_kwh: float = 0.,
    ) -> str | None:
        """Explain the first failed immediate-draw check. Never book it as service."""
        state = charger or {}
        pending = state.get("pending") or {}
        force = pending.get("force")
        if force and force["value"] == 1:
            return "Waiting for the charger to confirm stop"
        issued = bool(force or state.get("force") == 2 or (not charger and o.ev_power_kw >= .1))
        hold = routine_off_remaining(at, state) if issued else ROUTINE_OFF_SECONDS
        off = at + timedelta(seconds=hold)
        if off > deadline:
            return "Too little confirmed charging time for a restart"
        rows, flows = plan["intervals"], plan["flows"]
        phase = 3 if flows["three"][position] else 1
        step = o.ev_phases * self.c.voltage / 1000
        if direct and not direct.can_increase_ev:
            # Compare settings during a P1 wait. Draw can fall to zero at an unchanged limit.
            limit = state.get("issued_current_a")
            if limit is None:
                limit = state.get("current_a")
            if (direct.prefix_at is None or not issued or not limit or not o.ev_phase_known
                    or phase != o.ev_phases or state.get("acknowledged_phase", o.ev_phases) != phase
                    or "phase" in pending or state.get("selector_transitioning") or power > step * limit + 1e-9):
                return direct.ev_meter_wait
        response = self.p.measurement_max_age_seconds + self.p.control_period_seconds
        outstanding = max(o.ev_power_kw, power)
        if issued:
            outstanding = max(outstanding, step * (state.get("current_a") or 0),
                              step * (state.get("issued_current_a") or 0))
        ramp = max(0., (outstanding - power) / step - 1) * CURRENT_STEP_SECONDS
        end = off + timedelta(seconds=max(response, ramp))
        required = outstanding * (end - at).total_seconds() * self.c.ev_efficiency / 3600
        if required > remaining_kwh:
            if required <= remaining_kwh + unmetered_kwh:
                return "Waiting for the EV energy meter to confirm how much charge remains"
            return "Remaining charge allowance is too small to cover a start and stop"
        zone = ZoneInfo(self.p.timezone)
        quarter = at.replace(minute=at.minute // 15 * 15, second=0, microsecond=0)
        cursor = at
        prefix = self.protected_prefix(plan, at, direct.prefix_at if direct else o.at)
        if direct:
            prefix = max(prefix, direct.prefix_kwh)
        if self.at and self.at < at:
            prefix += (at - self.at).total_seconds() * self.c.grid_connection_kw / 3600
        support = 0.
        if direct:
            support = min(direct.ev_support(o), self.c.ac_discharge_kw,
                          self.c.battery_discharge_kw * self.c.ac_discharge_efficiency)
        stock = max(0., min(o.ess_kwh, direct.ess_kwh if direct else o.ess_kwh)
                    - self.c.ess_lower_kwh) * self.c.ac_discharge_efficiency
        covered_seconds = 900 * ceil((end - quarter).total_seconds() / 900) - (at - quarter).total_seconds()
        support = min(support, stock * 3600 / covered_seconds)
        meter_base = direct.non_ev_import(o, charger) if direct else None
        while quarter < end:
            boundary = quarter + timedelta(minutes=15)
            baseline = self.p.billing_floor_kw
            if quarter.astimezone(zone).strftime("%Y-%m") == at.astimezone(zone).strftime("%Y-%m"):
                baseline = max(baseline, direct.monthly_peak_kw if direct else o.monthly_peak_kw)
            while cursor < boundary:
                while position < len(rows) and instant(rows[position]["end"]) <= cursor:
                    position += 1
                if position == len(rows) or instant(rows[position]["start"]) > cursor:
                    return "Schedule does not cover the full quarter-hour peak check"
                row = rows[position]
                if cursor < off:
                    authority = (flows["amps_one"][position] + 3 * flows["amps_three"][position]) * self.c.voltage / 1000
                    if (not row.get("available", True) or not row.get("ev_state_known", True)
                            or not flows["three" if phase == 3 else "one"][position]
                            or authority + 1e-9 < power):
                        return "Scheduled phase or current ends too soon for a restart"
                until = min(boundary, instant(row["end"]))
                until = min([until, *(t for t in (off, end) if t > cursor),
                             *(instant(g["expiry"]) for g in grants if instant(g["expiry"]) > cursor)])
                hours = (until - cursor).total_seconds() / 3600
                cap = max([baseline / 4, *(value for g in grants if cursor < instant(g["expiry"])
                                           for q, value in g["caps"] if instant(q) == quarter)])
                net = max(o.house_kw - o.pv_ac_kw,
                          row["house_kw"] - min(o.pv_ac_kw, row["pv_ac_kw"]))
                net += max(0., flows["grid_store"][position])
                # Use the higher of the metered and projected baselines. Only the latter
                # can be reduced by confirmed support, already included in P1.
                base = net - support
                if meter_base is not None:
                    base = max(base, meter_base)
                demand = max(0., base + (outstanding if cursor < end else 0.))
                if demand > self.c.grid_connection_kw + 1e-9:
                    return "Charging would exceed the grid connection limit"
                if demand and prefix + demand * hours > cap + 1e-9:
                    if quarter > at:
                        return "Charging would exceed the next quarter-hour peak limit"
                    return "Charging would exceed this quarter’s peak limit"
                prefix += demand * hours
                cursor = until
            quarter, prefix = boundary, direct.next_prefix_kwh if direct and quarter <= at else 0.
        return None

    def project(self, o: Observation, at: datetime, plan: dict[str, Any] | None,
                position: int | None, limit: float, requested_ev: float,
                ev_controllable: bool = True, direct: DirectPeak | None = None,
                charger: dict[str, Any] | None = None) -> PeakProjection:
        if not ev_controllable:
            # External charging is demand throughout the projection, not curtailment capacity.
            o = replace(o, house_kw=o.house_kw + o.ev_power_kw, ev_power_kw=0)
            requested_ev = 0
        quarter = at.replace(minute=at.minute // 15 * 15, second=0, microsecond=0)
        end = quarter + timedelta(minutes=15)
        measured_import = (direct.import_kw if direct else
                           max(0.0, o.house_kw + o.ev_power_kw - o.pv_ac_kw - o.ess_power_kw))
        meter_kwh = direct.prefix_kwh if direct else 0.0
        if direct is None and o.at >= quarter:
            # Reject a previous-quarter carryover that cannot physically belong to this quarter.
            maximum = self.c.grid_connection_kw * max(0.0, (at - quarter).total_seconds()) / 3600
            if o.quarter_import_kwh <= maximum + 1e-5:
                meter_kwh = o.quarter_import_kwh
        self.update_prefix(at, quarter, measured_import, meter_kwh)
        prefix = self.protected_prefix(plan, at, direct.prefix_at if direct else o.at)
        hours = max(1e-9, (end - at).total_seconds() / 3600)
        budget = limit * .25 - prefix
        # This is a conservative allowance from the existing read watchdog, not a
        # claim about installed charger latency. Actual unconfirmed power is retained.
        delay_h = min(hours, (self.p.measurement_max_age_seconds + self.p.control_period_seconds) / 3600)
        confirmed_discharge = min(
            max(0.0, o.ess_power_kw), self.c.ac_discharge_kw,
            max(0.0, o.ess_kwh - (self.c.ess_lower_kwh if direct else self.c.ess_automatic_kwh)) * self.c.ac_discharge_efficiency / hours,
        )
        if direct:
            confirmed_discharge = min(confirmed_discharge, direct.ev_support(o))
        shape: list[tuple[float, float, float]] = []
        household_energy = 0.0
        if plan is not None and position is not None:
            for t in range(position, len(plan["intervals"])):
                interval = plan["intervals"][t]
                left, right = max(at, instant(interval["start"])), min(end, instant(interval["end"]))
                if left >= end:
                    break
                if right <= left:
                    continue
                net = max(o.house_kw - o.pv_ac_kw,
                          interval["house_kw"] - min(interval["pv_ac_kw"], o.pv_ac_kw))
                household_energy += (right - left).total_seconds() / 3600 * max(0.0, net)
                f = plan["flows"]
                net += max(0.0, f["grid_store"][t])
                ev = exposure_kw(self.c, f["ev_kw"][t]) if ev_controllable else 0.
                shape.append(((right - left).total_seconds() / 3600, net, max(0.0, ev)))
        covered = sum(row[0] for row in shape)
        if covered < hours - 1e-9:
            household_energy += (hours - covered) * max(0.0, o.house_kw - o.pv_ac_kw)
            shape.append((hours - covered, o.house_kw - o.pv_ac_kw, 0.0))

        meter_base = direct.non_ev_import(o, charger) if direct and requested_ev > 0 and ev_controllable else None

        def imports(scale: float) -> float:
            # An issued reduction does not reduce observed import until its response arrives.
            # A live reduction remains above its final target through acknowledged 1 A steps.
            target = requested_ev * scale
            step_kw = o.ev_phases * self.c.voltage / 1000
            ramp_seconds = max(0., (o.ev_power_kw - target) / step_kw - 1) * 5 if target > .1 else 0.
            outstanding = max(delay_h, ramp_seconds / 3600)
            projected = 0.
            for duration, net, ev in shape:
                exposed = min(duration, outstanding)
                base = net - confirmed_discharge
                if meter_base is not None:
                    base = max(base, meter_base)
                projected += exposed * max(0., base + max(o.ev_power_kw, ev * scale))
                projected += (duration - exposed) * max(0., base + ev * scale)
                outstanding -= exposed
            return projected

        low, high = 0.0, 1.0
        if imports(1.0) > budget + 1e-9:
            for _ in range(35):
                middle = (low + high) / 2
                if imports(middle) <= budget:
                    low = middle
                else:
                    high = middle
        else:
            low = 1.0
        ev_limit = max(0.0, requested_ev * low)
        grid_charge = (max(0.0, plan["flows"]["grid_store"][position])
                       if plan is not None and position is not None else 0.0)
        house_limit = min(max(0.0, o.house_kw - o.pv_ac_kw + grid_charge - confirmed_discharge),
                          max(0.0, budget / hours))
        import_limit = min(self.c.grid_connection_kw, house_limit + ev_limit)
        # Attribute only demand that remains beyond physical EV/ESS mitigation.
        direct_dc = min(self.c.ac_discharge_kw, o.pv_dc_kw * self.c.ac_discharge_efficiency)
        physical_support = min(self.c.ac_discharge_kw * hours,
                               (self.c.battery_discharge_kw * self.c.ac_discharge_efficiency + direct_dc) * hours,
                               max(0.0, o.ess_kwh - (self.c.ess_lower_kwh if direct else self.c.ess_automatic_kwh)) * self.c.ac_discharge_efficiency
                               + direct_dc * hours)
        unavoidable = max(0.0, prefix + household_energy - physical_support - limit * .25)
        return PeakProjection(ev_limit, import_limit, ev_limit < requested_ev - 1e-7 or imports(0.0) > budget + 1e-9,
                              unavoidable, prefix)
