"""Fast independent control, quarter-hour headroom and guarded actuator translation."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from collections.abc import Callable
import asyncio

from .domain import Capabilities, Observation, Policy, instant
from .live_peak import DirectPeak, LivePeak
from .v6.handover import possible_ev
from .ev_timing import CURRENT_STEP_SECONDS, RESTART_SETTLE_SECONDS
from .goe import GoEReadings, GoEControl
from .execution import requested_mode
from .ess_delivery import EssDelivery
from .ess_reserve import EssReserve
from .ess_surplus import surplus_charge_kw


def required_ev_open(plan:dict[str,Any],o:Observation,at:datetime)->bool:
    """The measured manual remainder or an unfulfilled cumulative service target."""
    m=(o.ev_progress or {}).get("manual") or {}
    if m.get("enabled"):
        return (m.get("status")=="active" and at<instant(m["goal"]["deadline"])
                and m["delivered_kwh"]<m["quantity_kwh"] and o.ev_kwh<m["limit_kwh"])
    return any(
        instant(g["deadline"])>at and g.get("target_kwh") is not None
        and g.get("status") not in ("unknown","reference_required","progress_unavailable")
        and o.ev_kwh < g["target_kwh"] + sum(
            i["withdrawal_kwh"] for i in plan["intervals"]
            if i["withdrawal_kwh"]>0 and at<=instant(i["start"])<instant(g["deadline"])
        )-1e-9 for g in plan["goals"]
    )


def ess_target_w(power_kw: float) -> int:
    """Truncate to 10 W without losing a step when converting a held target back to watts."""
    return math.trunc(round(power_kw * 1000, 9) / 10) * 10


@dataclass(frozen=True)
class Command:
    generation: int
    plan_id: str | None
    at: datetime
    ev_kw: float
    ess_kw: float  # Positive supplies AC, negative charges from AC.
    phases: int
    current_a: int
    peak_limit_kw: float
    reason: str
    replan: bool = False
    prepare_phase: bool = False
    valid_until: datetime | None = None
    target_kwh: float | None = None
    required_stop: bool = False


class FastControl:
    def __init__(self, capabilities: Capabilities, policy: Policy, task: dict[str, Any] | None = None) -> None:
        self.c = capabilities
        self.ev_enabled = True
        self.p = policy
        self.deviation_since: datetime | None = None
        self.last_ev_kw = 0.0
        self.last_tick: datetime | None = None
        self.last_meter_at: datetime | None = None
        self.estimated_quarter_kwh = 0.0
        self.last_import_kw = 0.0
        self.peak = LivePeak(capabilities, policy)
        self.ess_delivery = EssDelivery(capabilities)
        self.ess_export_delivery = EssDelivery(capabilities)
        self.ess_reserve = EssReserve()
        self.ev_task = task if task and isinstance(task.get("execution_key"),str) else None
        self.peak_evidence: dict[str, Any] = {}
        self.discharge_increase_due: datetime | None = None

    def covered(
        self, o: Observation, at: datetime, plan: dict[str, Any], position: int, power: float,
        grants: list[dict[str, Any]], direct: DirectPeak | None, charger: dict[str, Any] | None = None,
    ) -> bool:
        return self.ev_blocker(o, at, plan, position, power, grants, direct, charger) is None

    def ev_blocker(
        self, o: Observation, at: datetime, plan: dict[str, Any], position: int, power: float,
        grants: list[dict[str, Any]], direct: DirectPeak | None, charger: dict[str, Any] | None = None,
    ) -> str | None:
        task = self.ev_task
        if not task or task["execution_key"] != plan.get("execution_id"):
            return "Waiting for the current schedule’s EV target"
        deadline = min(instant(task["scheduled_end"]), instant(task["deadline"]))
        if plan.get("forecast_at"):
            expires = instant(plan["forecast_at"]) + timedelta(seconds=self.p.forecast_max_age_seconds)
            if not required_ev_open(plan, o, at):
                deadline = min(deadline, expires)
            grants = [dict(g, expiry=min(instant(g["expiry"]), expires)) for g in grants]
        remaining = self.c.ev_capacity_kwh - o.ev_kwh
        if o.ev_power_kw < .1 and not (charger and (charger.get("force") == 2
                or (charger.get("pending") or {}).get("force", {}).get("value") == 2)):
            remaining = min(remaining, task["target"] - o.ev_kwh)
        progress = o.ev_progress or {}
        if progress.get("valid_until"):
            deadline = min(deadline, instant(progress["valid_until"]))
        manual = progress.get("manual") or {}
        if manual.get("enabled"):
            deadline = min(deadline, instant(manual["goal"]["deadline"]))
            remaining = min(remaining, manual["quantity_kwh"] - manual["delivered_kwh"],
                            manual["limit_kwh"] - o.ev_kwh)
        unmetered = possible_ev(self.c, o, at)
        return self.peak.exposure_blocker(o, at, plan, position, power, remaining - unmetered,
                                          deadline, grants, direct, charger, unmetered_kwh=unmetered)

    def ordinary_discharge(
        self, at: datetime, requested: float, acknowledged: float | None, direct: DirectPeak | None,
        ev_kw: float, measured_ev_kw: float, protected_kw: float, urgent: bool,
    ) -> float:
        """Coalesce brief increases only when the present load already fits without them."""
        due = self.discharge_increase_due
        self.discharge_increase_due = None
        if (urgent or direct is None or direct.prefix_at is None or acknowledged is None
                or acknowledged < 0 or ess_target_w(requested) <= ess_target_w(acknowledged)):
            return requested

        included = measured_ev_kw if direct.ev_at_meter_kw is None else min(measured_ev_kw, direct.ev_at_meter_kw)
        demand = direct.import_kw + max(0., ev_kw - max(0., included))
        # Count support already scheduled to fall. Never count an increase as delivered.
        demand += max(0., direct.ess_kw - acknowledged)
        seconds = 900 - at.minute % 15 * 60 - at.second - at.microsecond / 1e6
        remaining = protected_kw * .25 - self.estimated_quarter_kwh
        if demand >= self.c.grid_connection_kw or demand * seconds >= remaining * 3600:
            return requested
        if due is None:
            due = at + timedelta(seconds=3)
        if at >= due:
            return requested
        self.discharge_increase_due = due
        return acknowledged

    def tick(
        self,
        observation: Observation,
        at: datetime,
        plan: dict[str, Any] | None,
        generation: int,
        ev_valid: bool = True,
        ess_valid: bool = True,
        conditional_valid: bool = True,
        *,
        direct: DirectPeak | None = None,
        require_direct: bool = False,
        charger: dict[str, Any] | None = None,
        ess_setpoint_kw: float | None = None,
    ) -> Command:
        c, p, o = self.c, self.p, observation
        ev_valid = ev_valid and self.ev_enabled
        if plan and plan.get("format") != 6:
            plan=None
        progress_usable = o.ev_progress is None or (bool(o.ev_progress.get("usable"))
            and o.ev_progress.get("valid_until") is not None and at <= instant(o.ev_progress["valid_until"]))
        baseline = max(direct.monthly_peak_kw if direct else o.monthly_peak_kw, p.billing_floor_kw)
        limit = baseline
        grant_end: datetime | None = None
        grants = []
        fresh = -5 <= (at - o.at).total_seconds() <= p.measurement_max_age_seconds and o.quality not in (
            "unknown",
            "stale",
            "settling",
        )
        measured_ess_kw = None
        if direct:
            measured_ess_kw = direct.measured_ess_kw if direct.measured_ess_kw is not None else direct.ess_kw
        elif fresh and not require_direct:
            measured_ess_kw = o.ess_power_kw
        self.ess_delivery.observe(at, measured_ess_kw, p.measurement_max_age_seconds)
        if direct:
            self.ess_reserve.observe(at, direct.ess_kwh, c)
        elif fresh and o.quality == "measured":
            self.ess_reserve.observe(at, o.ess_kwh, c)
        measured_export_kw = None
        if fresh and measured_ess_kw is not None:
            residual = max(0., o.house_kw + max(0., o.ev_power_kw) - o.pv_ac_kw)
            # Only converter output beyond local demand can count toward export.
            measured_export_kw = max(0., measured_ess_kw - residual - o.pv_dc_kw * c.ac_discharge_efficiency)
        self.ess_export_delivery.observe(at, measured_export_kw, p.measurement_max_age_seconds)
        if require_direct and (direct is None or not fresh):
            self.discharge_increase_due = None
            self.last_ev_kw = 0.0
            if direct is None:
                self.peak = LivePeak(c, p)
                self.peak_evidence = {"at": at.isoformat(), "unavailable": "Direct peak inputs unavailable"}
                return Command(generation, None, at, 0, 0, o.ev_phases, 0, baseline, "Peak inputs unavailable",
                               required_stop=True)
            baseline = max(direct.monthly_peak_kw, p.billing_floor_kw)
            quarter = at.replace(minute=at.minute // 15 * 15, second=0, microsecond=0)
            prefix = self.peak.update_prefix(at, quarter, direct.import_kw, direct.prefix_kwh)
            dc = min(c.ac_discharge_kw, direct.pv_dc_kw * c.ac_discharge_efficiency)
            support = min(c.ac_discharge_kw, dc + c.battery_discharge_kw * c.ac_discharge_efficiency,
                          dc + max(0, direct.ess_kwh - c.ess_lower_kwh) * c.ac_discharge_efficiency
                          / (max(p.control_period_seconds, 1) / 3600))
            discharge, target = self.peak.reserve(at, None, None, baseline, baseline, direct, 0., 0., 0., support)
            self.peak_evidence = {"at": at.isoformat(), "prefix_kwh": prefix,
                                  "import_kw": direct.import_kw, "protection_target_kw": target,
                                  "ess_peak_override": discharge is not None}
            return Command(generation, None, at, 0, discharge or 0., o.ev_phases, 0, target,
                           "Direct P1 peak protection while household inputs are uncertain", required_stop=True)
        if not fresh:
            self.discharge_increase_due = None
            self.peak_evidence = {"at": at.isoformat(), "unavailable": "Measurements unavailable or stale"}
            return Command(
                generation,
                None,
                at,
                0,
                0,
                o.ev_phases,
                0,
                baseline,
                "Measurements stale; new commands restricted",
                True,
                required_stop=True,
            )
        position = (
            next(
                (t for t, i in enumerate(plan["intervals"]) if instant(i["start"]) <= at < instant(i["end"])),
                None,
            )
            if plan
            else None
        )
        planned_ev = planned_ess = planned_export = export_request = 0.0
        floor = c.ess_automatic_kwh
        phases = o.ev_phases
        dc_reserved = 0.0
        task_complete = False
        task_target: float | None = None
        execution_key = (plan or {}).get("execution_id")
        if self.ev_task and (self.ev_task["execution_key"] != execution_key and progress_usable
                             or at >= instant(self.ev_task["deadline"])):
            self.ev_task = None
        if self.ev_task and o.ev_kwh >= self.ev_task["target"] - 1e-6:
            self.ev_task["completed"] = True
        if plan and position is not None:
            f = plan["flows"]
            if (self.ev_task and self.ev_task.get("completed")
                    and at >= instant(self.ev_task["scheduled_end"]) and f["one"][position]+f["three"][position] > .5):
                start = position
                while start and f["one"][start-1]+f["three"][start-1] > .5:
                    start -= 1
                if instant(plan["intervals"][start]["start"]) >= instant(self.ev_task["scheduled_end"]):
                    self.ev_task = None  # A distinct future task already present in the accepted instructions.
            eligible = required_ev_open(plan, o, at)
            planned_ess=f["ess_kw"][position] if ess_valid else 0.
            planned_export=min(max(0.,planned_ess),f["export_kw"][position])
            if ev_valid:
                planned_ev,phases=requested_mode(plan,position,at,o.ev_phases,c)
            dc_reserved = f["dc_store"][position]
            if self.ev_task and at >= instant(self.ev_task["scheduled_end"]):
                planned_ev = 0.0
            if self.ev_task and self.ev_task.get("completed"):
                planned_ev = 0.0
            if planned_ev > 1e-6:
                task_end = position
                while task_end+1<len(plan["intervals"]) and (
                    f["one"][task_end+1]+f["three"][task_end+1]>.5):
                    task_end += 1
                target = f["ev_energy"][task_end + 1]
                end_at = plan["intervals"][task_end]["end"]
                supporting: list[str] = next((session.get("goal_ids", []) for session in plan.get("sessions", [])
                                   if session.get("resource") == "ev" and instant(session["start"]) <= at
                                   < instant(session["end"])), [])
                deadlines = [g["deadline"] for g in plan["goals"] if g["id"] in supporting]
                if not deadlines:
                    deadlines = [g["deadline"] for g in plan["goals"] if instant(g["deadline"]) >= instant(end_at)]
                    deadlines = [min(deadlines)] if deadlines else []
                expiry = max(deadlines) if deadlines else end_at
                self.ev_task = {"plan_id": plan["id"], "execution_key": execution_key,
                                "target": target, "deadline": expiry, "scheduled_end": end_at,
                                "power": planned_ev, "phases": phases}
            if self.ev_task:
                task_target=self.ev_task["target"]
                task_complete = bool(self.ev_task.get("completed")) or o.ev_kwh >= task_target - 1e-6
                if task_complete:
                    planned_ev = 0.0
                else:
                    finish_kw = max(0.0, task_target - o.ev_kwh) / c.ev_efficiency / max(p.control_period_seconds, 1) * 3600
                    minimum_kw = c.minimum_current_a * phases * c.voltage / 1000
                    # Close a sub-tick residual with one executable current quantum;
                    # do not invent stock or strand it below the minimum current.
                    planned_ev = min(planned_ev, max(minimum_kw, finish_kw))
            forecast_fresh = (
                at - instant(plan.get("forecast_at", at.isoformat()))
            ).total_seconds() <= p.forecast_max_age_seconds
            if (not forecast_fresh or not conditional_valid) and not eligible:
                planned_ev = 0.0
            if generation == plan.get("grant_generation", plan["revision"]) and conditional_valid and forecast_fresh:
                for grant in plan["grants"]:
                    if at>=instant(grant["expiry"]) or ("ev" in grant["members"] and (not eligible or not progress_usable or not ev_valid)):
                        continue
                    grants.append(grant)
                    for opening,energy in grant["caps"]:
                        if instant(opening)<=at<instant(opening)+timedelta(minutes=15):
                            if energy * 4 > limit:
                                limit = energy * 4
                                grant_end = instant(grant["expiry"])
        period_h = max(p.control_period_seconds, 1) / 3600
        direct_dc_ac = min(c.ac_discharge_kw, max(0, o.pv_dc_kw - dc_reserved) * c.ac_discharge_efficiency)
        available_discharge = min(
            c.ac_discharge_kw,
            direct_dc_ac + c.battery_discharge_kw * c.ac_discharge_efficiency,
            direct_dc_ac + max(0.0, o.ess_kwh - floor) * c.ac_discharge_efficiency / period_h,
        )
        emergency_dc = min(c.ac_discharge_kw, o.pv_dc_kw * c.ac_discharge_efficiency)
        physical_discharge = min(
            c.ac_discharge_kw,
            emergency_dc + c.battery_discharge_kw * c.ac_discharge_efficiency,
            emergency_dc + max(0.0, o.ess_kwh - (c.ess_lower_kwh if direct else c.ess_automatic_kwh)) * c.ac_discharge_efficiency / period_h,
        )
        net_house = o.house_kw - o.pv_ac_kw
        if not self.ev_enabled:
            net_house += o.ev_power_kw
        ev = planned_ev if o.connected and ev_valid else 0.0
        if not o.ev_state_known:
            ev = 0.0
        projection = self.peak.project(o, at, plan, position, limit, ev, self.ev_enabled, direct, charger)
        headroom = projection.import_kw
        self.estimated_quarter_kwh = projection.prefix_kwh
        self.peak_evidence = {"at": at.isoformat(), "prefix_kwh": projection.prefix_kwh,
                              "task_target_kwh": task_target, "plan_id": plan["id"] if plan else None,
                              "ess_tracking": ess_valid and position is not None, "ess_peak_override": False,
                              "unavoidable_kwh": projection.unavoidable_kwh,
                              "ev_limit_kw": projection.ev_kw, "import_limit_kw": projection.import_kw}
        desired_ess = net_house + (o.ev_power_kw if self.ev_enabled else 0)
        ess = 0.
        allowance_kwh = 0.
        if plan and position is not None and planned_ess:
            interval = plan["intervals"][position]
            slot_end = instant(interval["end"])
            allowance_kwh = self.ess_delivery.remaining(plan,at)
            window_h = min(period_h, (slot_end - at).total_seconds() / 3600)
            allowance_kw = allowance_kwh / window_h
            if planned_ess > 0:
                if o.ess_kwh > c.ess_automatic_kwh:
                    if planned_export and forecast_fresh and (not require_direct or direct is not None):
                        export_left = self.ess_export_delivery.remaining(plan,at,"export")
                        export_request = min(export_left / max(window_h, (slot_end - at).total_seconds() / 3600),
                                             max(0., c.grid_connection_kw - max(0., -desired_ess)))
                    ess = min(allowance_kw, max(0., desired_ess) + export_request, available_discharge)
            else:
                surplus = max(0., -net_house - max(ev, o.ev_power_kw if self.ev_enabled else 0.))
                if direct and direct.solar_surplus_kw is not None:
                    surplus = min(surplus, max(0., direct.solar_surplus_kw))
                grid_kw = f["grid_store"][position]
                recovery = (plan.get("execution") or {}).get("ess_reserve_recovery")
                if recovery and f["ess_energy"][position] < c.ess_automatic_kwh:
                    # Only the portion above the restoration target retains
                    # an independent economic purpose after measured recovery.
                    actual = direct.ess_kwh if direct else o.ess_kwh
                    target = max(c.ess_automatic_kwh, f["ess_energy"][position+1])
                    remaining = max(0., target - actual)
                    grid_kw = min(grid_kw, remaining / c.ac_charge_efficiency / window_h)
                # Only the grid portion of a mixed allocation can use import headroom.
                room = max(0., headroom - net_house - ev)
                if direct:
                    already_importing = min(direct.import_kw, max(0., -direct.ess_kw))
                    remaining_h = (900 - at.minute % 15 * 60 - at.second - at.microsecond / 1e6) / 3600
                    p1_limit = min(c.grid_connection_kw, max(0., (limit * .25 - projection.prefix_kwh) / remaining_h))
                    extra = min(headroom, p1_limit) - direct.import_kw
                    room = max(0., already_importing + (extra if direct.response_confirmed else min(0., extra)))
                # Keep the planned input available independently. Only the solar
                # exception below may increase its rate, without adding grid power.
                ess = -min(
                    allowance_kw, c.ac_charge_kw, -planned_ess, surplus + min(grid_kw, room),
                    max(0., c.ess_capacity_kwh - o.ess_kwh) / c.ac_charge_efficiency / period_h,
                    max(0., c.battery_charge_kw - min(o.pv_dc_kw, c.dc_charge_kw) * c.dc_efficiency)
                    / c.ac_charge_efficiency,
                )
        self.peak_evidence["ess_allowance_kwh"] = allowance_kwh
        protective_reduction = ev > projection.ev_kw + 1e-6
        ev = min(ev, projection.ev_kw)
        predicted_import = net_house + ev - ess
        emergency = protective_reduction or projection.threatened
        if emergency and not direct:
            # Protective changes bypass smoothing and may stop immediately.
            ev = max(0, ev - max(0, predicted_import - headroom))
            # Use the physical reserve for residual current-quarter risk, including
            # observed EV power that has not yet responded to a reduction.
            external = max(ev, o.ev_power_kw) if self.ev_enabled else 0
            protective_ess = min(max(0, net_house + external - headroom), physical_discharge)
            self.peak_evidence["ess_peak_override"] = protective_ess != ess
            ess = protective_ess
        elif ev > 0 and abs(ev - self.last_ev_kw) > 0.5 and self.last_ev_kw > 0:
            if self.deviation_since is None:
                self.deviation_since = at
            if (at - self.deviation_since).total_seconds() < p.sustained_deviation_seconds:
                ev = min(self.last_ev_kw, ev if direct else max(0, headroom - net_house + ess))
        else:
            self.deviation_since = None
        if direct:
            # Projection and the per-amp exposure check bound actual grid demand.
            # The ESS tracking target includes requested EV power and is not an independent cap.
            if not direct.can_increase_ev:
                ev = min(ev, max(0., o.ev_power_kw))
            self.peak_evidence["import_kw"] = direct.import_kw
        if not o.ev_phase_known or not o.connected or not ev_valid or not o.ev_state_known or not progress_usable:
            ev = 0.0
        minimum = c.minimum_current_a * phases * c.voltage / 1000
        wait_reason = f"Available power is below the {c.minimum_current_a} A minimum in {phases}-phase mode"
        if direct and not direct.can_increase_ev and o.ev_power_kw < minimum:
            wait_reason = direct.ev_meter_wait
        elif projection.ev_kw + 1e-9 < minimum and protective_reduction:
            wait_reason = f"Quarter-hour peak limit leaves less than {c.minimum_current_a} A for charging"
        manual = (o.ev_progress or {}).get("manual") or {}
        manual_allowed = True
        if manual.get("enabled"):
            manual_allowed = manual["status"] == "active" and at < instant(manual["goal"]["deadline"])
            remaining = min(manual["quantity_kwh"] - manual["delivered_kwh"], manual["limit_kwh"] - o.ev_kwh) - possible_ev(c,o,at)
            manual_kw = max(0.0, remaining) / c.ev_efficiency / period_h if manual_allowed else 0.0
            if ev + 1e-9 >= minimum > manual_kw + 1e-9:
                wait_reason = "Remaining manual charge allowance cannot cover the minimum current"
            ev = min(ev, manual_kw)
        amps = min(c.maximum_current_a, math.floor((ev + 1e-9) * 1000 / (c.voltage * phases)))
        if amps < c.minimum_current_a:
            amps = 0
        observed_amps = math.ceil(max(0., o.ev_power_kw) * 1000 / (phases * c.voltage))
        ramp_steps = max(0, observed_amps - amps)
        ramp_battery = sum(max(amps, observed_amps - step) * phases * c.voltage / 1000 * CURRENT_STEP_SECONDS / 3600
                           for step in range(1, ramp_steps)) * c.ev_efficiency
        quantity_limited = task_target is not None and ramp_battery > max(0., task_target - o.ev_kwh)
        if (amps and phases == o.ev_phases and o.ev_power_kw > amps * phases * c.voltage / 1000 + .01
                and (emergency or quantity_limited or manual.get("enabled"))):
            # A live ramp cannot purchase extra peak or quantity permission.
            # Protection requests OFF; ordinary lower setpoints still ramp without stopping.
            amps = 0
            wait_reason = ("Stopping to protect the quarter-hour peak during current reduction" if emergency
                           else "Stopping before the current reduction exceeds the charge allowance")
        uncovered = False
        if amps and plan and position is not None:
            while amps >= c.minimum_current_a:
                blocker = self.ev_blocker(o, at, plan, position, amps * phases * c.voltage / 1000,
                                          grants, direct, charger)
                if blocker is None:
                    break
                wait_reason = blocker
                amps -= 1
            else:
                amps = 0
                uncovered = True
                self.peak_evidence["ev_exposure_uncovered"] = True
        prepare_phase = bool(plan and plan.get("execution") and position is not None
            and f["one"][position] + f["three"][position] > .5 and task_target is not None
            and not task_complete and o.ev_kwh < task_target - 1e-6 and not amps and ev_valid and o.ev_state_known
            and o.ev_phase_known and o.connected and progress_usable and manual_allowed and (forecast_fresh or eligible)
            and (conditional_valid or eligible))
        ev = amps * phases * c.voltage / 1000
        if ess > 0:
            residual_demand = max(0., net_house + (o.ev_power_kw if self.ev_enabled else 0.))
            ess = min(ess, residual_demand + export_request)
        ordinary_ess = ess
        if (plan and position is not None and ess_valid and forecast_fresh and not emergency
                and ess <= 0 and not planned_export):
            solar = surplus_charge_kw(c, p, o, at, plan, position, planned_ev, charger, direct)
            ess = min(ess, -solar)
        target = limit
        if direct:
            peak_ess, target = self.peak.reserve(at, plan, position, limit, baseline, direct, ess,
                                                o.ev_power_kw if ev_valid else 0., ev, physical_discharge)
            if peak_ess is not None:
                ess = peak_ess
                emergency = True
            self.peak_evidence.update(protection_target_kw=target, ess_peak_override=peak_ess is not None)
        if ess < ordinary_ess and not emergency:
            self.peak_evidence["ess_surplus_kw"] = ordinary_ess - ess
        required_stop = not amps and (
            uncovered or emergency or protective_reduction or quantity_limited or task_complete or not ev_valid
            or not progress_usable or not o.connected or not o.ev_state_known or not o.ev_phase_known
            or not manual_allowed or manual.get("enabled", False) or position is None
            or not self.ev_task or at >= instant(self.ev_task["scheduled_end"])
            or at >= instant(self.ev_task["deadline"]) or not conditional_valid or not forecast_fresh
        )
        ess = self.ordinary_discharge(at, ess, ess_setpoint_kw, direct, ev, o.ev_power_kw,
                                      min(target, limit), emergency or required_stop)
        self.last_ev_kw = ev
        self.last_tick = at
        self.last_import_kw = max(0, net_house + ev - ess)
        reason = (
            "EV hands-off; advisory plan only, ESS balancing continues" if not self.ev_enabled else
            "Charger phase information unavailable; EV paused, ESS balancing continues"
            if not o.ev_phase_known
            else "EV paused: charging progress unavailable" if not progress_usable
            else wait_reason if prepare_phase
            else
            "Quarter-hour peak protection"
            if emergency
            else "Active EV task target reached" if task_complete
            else "EV task authority unavailable" if not ev_valid
            else "Accepted schedule and measured balancing"
            if position is not None
            else "ESS idle; no usable plan"
        )
        return Command(
            generation,
            plan["id"] if plan else None,
            at,
            ev,
            ess,
            phases,
            amps,
            limit,
            reason,
            plan is not None and position is None,
            prepare_phase,
            min(o.at + timedelta(seconds=p.measurement_max_age_seconds),
                grant_end or instant(plan["intervals"][position]["end"]),
                instant(plan["intervals"][position]["end"])) if plan and position is not None else
                o.at + timedelta(seconds=p.measurement_max_age_seconds),
            target_kwh=task_target,
            required_stop=required_stop,
        )


class ServiceClient(Protocol):
    async def service(self, domain: str, service: str, data: dict[str, Any]) -> None: ...


class Actuator(Protocol):
    async def apply(self, command: Command, generation: int, observation: Observation) -> None: ...


class FakeActuator:
    def __init__(self) -> None:
        self.commands: list[Command] = []

    async def apply(self, command: Command, generation: int, observation: Observation) -> None:
        if command.generation == generation:
            self.commands.append(command)


class GuardedActuator:
    """go-e stop/confirm/resume sequencing and Victron setpoint sign, verified on fake HA."""

    def __init__(
        self,
        client: ServiceClient,
        entities: dict[str, str],
        capabilities: Capabilities,
        enabled: bool = False,
        generation: Callable[[], int] | None = None,
        on_write: Callable[[dict[str, Any]], None] | None = None,
        charger: GoEReadings | None = None,
        clock: Callable[[], datetime] | None = None,
        ev_guard: Callable[[Command], bool] | None = None,
        start_guard: Callable[[Command], bool] | None = None,
        connection_epoch: Callable[[], int | None] | None = None,
    ) -> None:
        self.client, self.entities, self.c, self.enabled = client, entities, capabilities, enabled
        self.clock, self.ev_guard = clock, ev_guard
        self.start_guard = start_guard
        self.connection_epoch = connection_epoch
        self.active_command: Command | None = None
        self.active_observation: Observation | None = None
        self.command_valid_until: datetime | None = None
        self.ev_enabled = True
        self.ev_epoch = 0
        self.dispatch_ev_epoch = 0
        self.target_epoch = self.dispatch_target_epoch = 0
        self.generation = generation
        self.on_write = on_write
        self.command_generation = 0
        self.command_plan: str | None = None
        self.lock = asyncio.Lock()
        self.ess_lock = asyncio.Lock()
        self.ess_ack: tuple[int, int] | None = None
        self.ess_sent_at: datetime | None = None
        self.ess_requested_kw = 0.
        self.ev_sent_at: datetime | None = None
        self.phase: int | None = None
        self.target_phase: int | None = None
        self.awaiting_phase: int | None = None
        self.stopped_at: datetime | None = None
        self.zero_since: datetime | None = None
        self.switched_at: datetime | None = None
        self.resume_after: datetime | None = None
        self.failures = 0
        self.fault_until: datetime | None = None
        self.last: tuple[int, int, int] | None = None
        self.charging_since: datetime | None = None
        self.delivery_fault = False
        self.delivery_fault_at: datetime | None = None
        self.on_delivery_fault: Callable[[Command, Observation, datetime], None] | None = None
        self.charger = charger
        self.goe_control = GoEControl(self, charger) if charger else None
        self.delivery_reason = "Requested charging but EV power remained below 100 W for 90 seconds"
        self.delivery_reboot_allowed = charger is None  # Legacy synthetic adapter; configured mode always has supervision.

    async def reboot_ev(self, entity: str, permitted: Callable[[], bool], before_press: Callable[[], None]) -> None:
        """Stop first; persist the single attempt before a generation-guarded button press."""
        epoch = self.ev_epoch
        async with self.lock:
            generation = self.generation() if self.generation else self.command_generation
            if not self.enabled or not self.ev_enabled or epoch != self.ev_epoch or not permitted():
                raise StaleDispatch("EV recovery was revoked")
            await self.client.service("select", "select_option", {"entity_id": self.entities["force"], "option": "1"})
            if self.on_write:
                self.on_write({"generation": generation, "domain": "select", "service": "select_option",
                               "entity_id": self.entities["force"], "option": "1", "reason": "EV recovery stop before reboot"})
            if (not self.enabled or not self.ev_enabled or epoch != self.ev_epoch or not permitted()
                    or self.generation and self.generation() != generation):
                raise StaleDispatch("EV recovery was revoked after stop")
            before_press()
            await self.client.service("button", "press", {"entity_id": entity})
            if self.on_write:
                self.on_write({"generation": generation, "domain": "button", "service": "press",
                               "entity_id": entity, "reason": "Single EV delivery recovery reboot"})
            self.last = None

    async def write(self, domain: str, service: str, key: str, value_key: str, value: Any) -> None:
        self.write_dispatched = False
        ordinary_ev = key != "ess_setpoint" and not (key == "force" and str(value) == "1")
        if ordinary_ev and self.clock and self.command_valid_until and self.clock() >= self.command_valid_until:
            raise StaleDispatch("EV target expired")
        if ordinary_ev and self.ev_guard and self.active_command and not self.ev_guard(self.active_command):
            raise StaleDispatch("EV target no longer has usable live authority")
        if key == "force" and str(value) == "2" and self.start_guard:
            if not self.active_command or not self.start_guard(self.active_command):
                raise StaleDispatch("EV start no longer covered")
        if not self.enabled or self.generation and self.generation() != self.command_generation:
            raise StaleDispatch()
        if key != "ess_setpoint" and (not self.ev_enabled or self.dispatch_ev_epoch != self.ev_epoch
                or self.dispatch_target_epoch != self.target_epoch):
            raise StaleDispatch("EV control or target was revoked")
        if (self.active_observation and self.active_observation.ev_power_kw >= .1
                and (key == "current" or key == "force" and str(value) == "1")):
            self.ev_sent_at = self.clock() if self.clock else datetime.now(UTC)
        self.write_dispatched = True
        await self.client.service(domain, service, {"entity_id": self.entities[key], value_key: value})
        if self.on_write:
            self.on_write(
                {
                    "generation": self.command_generation,
                    "plan_id": self.command_plan,
                    "domain": domain,
                    "service": service,
                    "entity_id": self.entities[key],
                    value_key: value,
                }
            )
        if (ordinary_ev and self.ev_guard and self.active_command and not self.ev_guard(self.active_command)
                or ordinary_ev and self.clock and self.command_valid_until and self.clock() >= self.command_valid_until
                or not self.enabled or self.generation and self.generation() != self.command_generation
                or key != "ess_setpoint" and (not self.ev_enabled or self.dispatch_ev_epoch != self.ev_epoch
                    or self.dispatch_target_epoch != self.target_epoch)):
            raise StaleDispatch("Control revoked during device write")

    async def stop(self, generation: int, *, at: datetime | None = None) -> None:
        """Stop EV charging and clear the ESS setpoint after ordinary writes are revoked."""
        epoch = self.ev_epoch
        self.enabled = False
        if self.goe_control:
            self.goe_control.reset()
            self.goe_control.disabled_stop_at = (at or datetime.now(UTC)) if self.ev_enabled else None
        async def clear(lock: asyncio.Lock, domain: str, service: str,
                        key: str, value_key: str, value: str | int) -> None:
            async with lock:
                if key != "ess_setpoint" and (not self.ev_enabled or epoch != self.ev_epoch):
                    return
                control = self.goe_control if key == "force" else None
                if control:
                    sent = self.clock() if self.clock else at or datetime.now(UTC)
                    changes = control.stop_transitions(sent)
                    control.stop_changes = None
                    control.pending["force"] = 1, sent
                    control.start_requested_at = None
                    control.lose_evidence()
                await self.client.service(domain, service, {"entity_id": self.entities[key], value_key: value})
                if control:
                    control.stop_changes = changes
                if self.on_write:
                    self.on_write({"generation": generation, "reason": "Hardware control disabled",
                                   "entity_id": self.entities[key], value_key: value})

        results = await asyncio.gather(
            clear(self.lock, "select", "select_option", "force", "option", "1"),
            clear(self.ess_lock, "number", "set_value", "ess_setpoint", "value", 0),
            return_exceptions=True,
        )
        self.ess_ack = None
        self.last = None
        self.target_phase = self.awaiting_phase = None
        self.stopped_at = self.zero_since = None
        self.resume_after = None
        errors = [str(result) for result in results if isinstance(result, (OSError, RuntimeError, KeyError))]
        if errors:
            raise RuntimeError("Hardware control is off, but a stop command failed: " + "; ".join(errors))
        for result in results:
            if isinstance(result, BaseException):
                raise result

    async def apply(self, command: Command, generation: int, observation: Observation) -> None:
        results = await asyncio.gather(self.apply_ess(command, generation),
                                       self.apply_ev(command, generation, observation),
                                       return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result

    def ess_setpoint_kw(self) -> float | None:
        """Last successful request on this connection, independent of delivered power."""
        epoch = self.connection_epoch() if self.connection_epoch else 0
        if self.enabled and self.ess_ack and self.ess_ack[0] == epoch:
            return -self.ess_ack[1] / 1000
        return None

    async def apply_ess(self, command: Command, generation: int) -> None:
        epoch = self.connection_epoch() if self.connection_epoch else 0
        if epoch is None:
            return
        value = -ess_target_w(command.ess_kw)
        async with self.ess_lock:
            if (not self.enabled or command.generation != generation
                    or self.generation and self.generation() != generation
                    or self.connection_epoch and self.connection_epoch() != epoch):
                return
            if value and command.valid_until is not None:
                now = self.clock() if self.clock else datetime.now(UTC)
                if now >= command.valid_until:
                    return
            entity = self.entities.get("ess_setpoint")
            if not entity:
                raise ValueError("Incomplete ESS actuator mapping")
            if epoch and self.ess_ack == (epoch, value):
                return
            if value < (self.ess_ack[1] if self.ess_ack else 0):
                self.ess_sent_at = self.clock() if self.clock else datetime.now(UTC)
                self.ess_requested_kw = max(0., -value / 1000)
            self.ess_ack = None
            await self.client.service("number", "set_value", {"entity_id": entity, "value": value})
            self.ess_ack = (epoch, value)
            if self.on_write:
                self.on_write({"generation": generation, "plan_id": command.plan_id, "domain": "number",
                               "service": "set_value", "entity_id": entity, "value": value})

    async def apply_ev(self, command: Command, generation: int, observation: Observation) -> None:
        connection = self.connection_epoch() if self.connection_epoch else 0
        if not self.enabled or connection is None:
            return  # Disabled control ticks must not wait behind the final hardware stop.
        self.target_epoch += 1
        epoch = self.target_epoch
        async with self.lock:
            if epoch != self.target_epoch or self.connection_epoch and self.connection_epoch() != connection:
                return
            self.dispatch_target_epoch = epoch
            await self.apply_serial(command, generation, observation)

    async def apply_serial(self, command: Command, generation: int, observation: Observation) -> None:
        if not self.enabled or command.generation != generation:
            return
        self.command_generation, self.command_plan = command.generation, command.plan_id
        self.command_valid_until = command.valid_until
        self.active_command = command
        self.active_observation = observation
        self.dispatch_ev_epoch = self.ev_epoch
        if not self.ev_enabled:
            return
        if not all(self.entities.get(name) for name in ("force", "phase", "current")):
            raise ValueError("Incomplete EV actuator mapping")
        if not observation.ev_phase_known:
            self.phase = None
        elif self.phase is None:
            self.phase = observation.ev_phases
        try:
            if not self.ev_enabled or self.dispatch_ev_epoch != self.ev_epoch:
                return
            if self.fault_until and command.at < self.fault_until and (command.current_a or command.prepare_phase):
                return  # EV backoff must not suspend independent ESS dispatch.
            if self.goe_control:
                await self.goe_control.apply(command, observation)
                return
            if self.awaiting_phase is not None:
                if (observation.ev_phase_known and observation.ev_phases == self.awaiting_phase
                        and self.switched_at is not None and observation.at > self.switched_at):
                    self.phase = self.awaiting_phase
                    self.awaiting_phase = None
                    self.resume_after = command.at + timedelta(seconds=RESTART_SETTLE_SECONDS)
                else:
                    await self.write("select", "select_option", "force", "option", "1")
                    return
            if (observation.ev_phase_known and observation.ev_phase_source == "goe_selector"
                    and observation.ev_phases != self.phase):
                self.phase = observation.ev_phases
                self.last = None
            if (
                command.ev_kw > 0.1
                and observation.connected
                and observation.ev_power_kw < 0.1
                and command.phases == self.phase
                and self.target_phase is None
                and self.resume_after is None and self.last is not None and self.last[0] > 0
            ):
                self.charging_since = self.charging_since or command.at
                if (command.at - self.charging_since).total_seconds() >= 90:
                    self.delivery_fault = True
                    self.delivery_fault_at = self.delivery_fault_at or command.at
            else:
                self.charging_since = None
            if self.delivery_fault:
                try:
                    if self.on_delivery_fault:
                        self.on_delivery_fault(command, observation, self.charging_since or command.at)
                finally:
                    await self.write("select", "select_option", "force", "option", "1")
                return
            if command.phases != self.phase:
                if self.target_phase != command.phases:
                    self.target_phase = command.phases
                    self.stopped_at = self.zero_since = None
                self.last = None
                await self.write("select", "select_option", "force", "option", "1")
                self.stopped_at = self.stopped_at or command.at
                if observation.ev_power_kw < 0.1:
                    self.zero_since = self.zero_since or command.at
                else:
                    self.zero_since = None
                ready = (
                    (command.at - self.stopped_at).total_seconds() >= 10
                    and self.zero_since
                    and (command.at - self.zero_since).total_seconds() >= 3
                )
                if ready:
                    await self.write(
                        "select", "select_option", "phase", "option", "2" if command.phases == 3 else "1"
                    )
                    self.switched_at = command.at
                    self.awaiting_phase = command.phases
                    self.stopped_at = self.zero_since = None
                    self.target_phase = None
                    self.last = None
                return
            self.target_phase = None
            self.stopped_at = self.zero_since = None
            target = (command.current_a, command.phases, 0)
            if target == self.last:
                return
            if command.current_a and observation.connected:
                if self.resume_after is None and observation.ev_power_kw < .1 and (self.last is None or not self.last[0]):
                    await self.write("select", "select_option", "force", "option", "1")
                    self.resume_after = command.at + timedelta(seconds=RESTART_SETTLE_SECONDS)
                if self.resume_after is not None and command.at < self.resume_after:
                    self.charging_since = None
                    return
                await self.write("number", "set_value", "current", "value", command.current_a)
                await self.write("select", "select_option", "force", "option", "2")
                self.resume_after = None
            else:
                await self.write("select", "select_option", "force", "option", "1")
                if self.resume_after is None or observation.ev_power_kw >= .1:
                    self.resume_after = command.at + timedelta(seconds=RESTART_SETTLE_SECONDS)
            self.last, self.failures = target, 0
        except StaleDispatch:
            self.last = None
            return
        except (OSError, RuntimeError):
            self.failures += 1
            if self.failures >= 3:
                self.fault_until = command.at + timedelta(seconds=10)
            raise


class StaleDispatch(RuntimeError):
    """An event revoked a command between asynchronous hardware writes."""
