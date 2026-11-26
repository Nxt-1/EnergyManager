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
from .deadline_execution import DeadlineExecution, required_energy
from .goe import GoEReadings, GoEControl, RESUME_DELAY_SECONDS
from .execution import requested_mode
from .ess_delivery import EssDelivery
from .ess_reserve import EssReserve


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
        self.appliance_peak_limit: float | None = None
        self.peak = LivePeak(capabilities, policy)
        self.ess_delivery = EssDelivery()
        self.ess_export_delivery = EssDelivery()
        self.ess_reserve = EssReserve()
        self.deadline_execution = DeadlineExecution()
        self.ev_task = {**task, "execution_key": tuple(task["execution_key"])} if task else None
        self.peak_evidence: dict[str, Any] = {}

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
    ) -> Command:
        c, p, o = self.c, self.p, observation
        ev_valid = ev_valid and self.ev_enabled
        while plan and plan.get("execution_handover") and at < instant(plan["execution_handover"]["until"]):
            handover = plan["execution_handover"]
            ev_valid = ev_valid and handover["ev_valid"]
            ess_valid = ess_valid and handover["ess_valid"]
            conditional_valid = conditional_valid and handover["conditional_valid"]
            plan = handover["plan"]
        progress_usable = o.ev_progress is None or (bool(o.ev_progress.get("usable"))
            and o.ev_progress.get("valid_until") is not None and at <= instant(o.ev_progress["valid_until"]))
        baseline = max(o.monthly_peak_kw, p.billing_floor_kw)
        limit = baseline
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
        if direct and measured_ess_kw is not None:
            self.ess_reserve.observe(at, direct.ess_kwh, c.ess_automatic_kwh,
                                     max(0., measured_ess_kw - direct.pv_dc_kw * c.ac_discharge_efficiency))
        measured_export_kw = None
        if fresh and measured_ess_kw is not None:
            residual = max(0., o.house_kw + max(0., o.ev_power_kw) - o.pv_ac_kw)
            # Only converter output beyond local demand can count toward export.
            measured_export_kw = max(0., measured_ess_kw - residual - o.pv_dc_kw * c.ac_discharge_efficiency)
        self.ess_export_delivery.observe(at, measured_export_kw, p.measurement_max_age_seconds)
        if require_direct and (direct is None or not fresh):
            self.last_ev_kw = 0.0
            if direct is None:
                self.peak = LivePeak(c, p)
                self.peak_evidence = {"at": at.isoformat(), "unavailable": "Direct peak inputs unavailable"}
                return Command(generation, None, at, 0, 0, o.ev_phases, 0, baseline, "Peak inputs unavailable")
            baseline = max(direct.monthly_peak_kw, p.billing_floor_kw)
            quarter = at.replace(minute=at.minute // 15 * 15, second=0, microsecond=0)
            prefix = self.peak.update_prefix(at, quarter, direct.import_kw, direct.prefix_kwh)
            dc = min(c.ac_discharge_kw, direct.pv_dc_kw * c.ac_discharge_efficiency)
            support = min(c.ac_discharge_kw, dc + c.battery_discharge_kw * c.ac_discharge_efficiency,
                          dc + max(0, direct.ess_kwh - c.ess_lower_kwh) * c.ac_discharge_efficiency
                          / (max(p.control_period_seconds, 1) / 3600))
            discharge, target = self.peak.reserve(at, None, None, baseline, baseline, direct, 0., 0., 0., support)
            self.peak_evidence = {"at": at.isoformat(), "prefix_kwh": prefix,
                                  "import_kw": direct.import_kw, "protection_target_kw": target}
            if discharge:
                self.ess_reserve.requested(at, p.measurement_max_age_seconds)
            return Command(generation, None, at, 0, discharge or 0., o.ev_phases, 0, target,
                           "Direct P1 peak protection while household inputs are uncertain")
        if not fresh:
            self.peak_evidence = {"at": at.isoformat(), "unavailable": "Measurements stale or settling"}
            return Command(
                generation,
                None,
                at,
                0,
                0,
                o.ev_phases,
                0,
                baseline,
                ("Power readings settling; commands paused" if o.quality == "settling"
                 else "Measurements stale; new commands restricted"),
                True,
            )
        plan = self.deadline_execution.select(plan, o, at, ev_valid)
        position = (
            next(
                (t for t, i in enumerate(plan["intervals"]) if instant(i["start"]) <= at < instant(i["end"])),
                None,
            )
            if plan
            else None
        )
        joint = bool(plan and plan.get("planning_model") == "v5_joint")
        planned_ev = planned_ess = planned_export = export_request = 0.0
        floor = c.ess_automatic_kwh
        phases = o.ev_phases
        conditional = False
        dc_reserved = 0.0
        protected_solar = 0.0
        task_complete = False
        task_target: float | None = None
        source_limited = False
        carried_grid = False
        grid_requested = False
        execution_key = ((plan or {}).get("execution_id", (plan or {}).get("id")), self.deadline_execution.active)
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
            eligible = [
                g
                for g in plan["goals"]
                if instant(g["deadline"]) > at
                and o.ev_kwh
                < g["target_kwh"]
                + sum(
                    i["withdrawal_kwh"]
                    for i in plan["intervals"]
                    if i["withdrawal_kwh"] > 0 and at <= instant(i["start"]) < instant(g["deadline"])
                )
                - 0.02
            ]
            ev_sources = ("pv_ev", "grid_ev", "solar_dis_ev", "grid_dis_ev") if joint else (
                "pv_ev", "grid_ev", "solar_dis_ev")
            metered_ev = f["grid_ev"][position] + (f["induced_grid_ev"][position] if joint else 0.)
            planned_export = sum(f[name][position] for name in ("solar_dis_export", "grid_dis_export")) if joint else 0.
            planned_ev = (
                sum(f[name][position] for name in ev_sources)
                if ev_valid
                else 0
            )
            planned_ess = (
                (
                    f["solar_dis_ev"][position]
                    + f["solar_dis_house"][position]
                    + f["grid_dis_house"][position]
                    + (f["grid_dis_ev"][position] + planned_export if joint else 0.)
                    + f["dc_invert"][position] * c.ac_discharge_efficiency
                    - f["pv_store"][position]
                    - f["grid_store"][position]
                )
                if ess_valid
                else 0
            )
            if f["one"][position] + f["three"][position] > 0.5:
                phases = 3 if f["three"][position] > 0.5 else 1
                requested, phases = requested_mode(plan, position, at, o.ev_phases, c)
                if ev_valid:
                    planned_ev = requested if plan.get("execution") else min(planned_ev, requested)
            else:
                upcoming = next(
                    (
                        t
                        for t in range(position + 1, len(plan["intervals"]))
                        if instant(plan["intervals"][t]["start"]) <= at + timedelta(seconds=15)
                        and f["one"][t] + f["three"][t] > 0.5
                    ),
                    None,
                )
                if upcoming is not None:
                    phases = 3 if f["three"][upcoming] > 0.5 else 1
            allocations = plan.get("reservations", [])
            if allocations:
                after = allocations[position + 1]
                protected_solar = after["solar_house_kwh"] if ess_valid else 0
                if ev_valid and (conditional_valid or eligible):
                    protected_solar += after["solar_ev_kwh"]
                floor += protected_solar + (after["grid_house_kwh"] if ess_valid else 0)
            conditional = any(r["kind"] == "joint_capture" for r in plan["reasons"])
            dc_reserved = f["dc_store"][position]
            if self.ev_task and at >= instant(self.ev_task["scheduled_end"]):
                planned_ev = 0.0
            if self.ev_task and self.ev_task.get("completed"):
                planned_ev = 0.0
            if planned_ev > 1e-6:
                task_end = position
                while task_end + 1 < len(plan["intervals"]) and (
                    f["one"][task_end + 1] + f["three"][task_end + 1] > .5
                    if plan.get("execution") else sum(f[name][task_end + 1]
                    for name in ev_sources) > 1e-5):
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
                if self.deadline_execution.active:
                    target = min(target, required_energy(plan["deadline_guard"], at))
                source_slot = position
                if plan.get("execution") and sum(f[name][position] for name in ev_sources) < 1e-6:
                    source_slot = next((t for t in range(position, task_end + 1)
                        if sum(f[name][t] for name in ev_sources) > 1e-6), position)
                grid_requested = (f["grid_ev"][source_slot]
                                  + (f["induced_grid_ev"][source_slot] if joint else 0.)) > 1e-5
                self.ev_task = {"plan_id": plan["id"], "execution_key": execution_key,
                                "target": target, "deadline": expiry, "scheduled_end": end_at,
                                "power": planned_ev, "phases": phases, "grid": grid_requested}
            elif (not joint and self.ev_task and not self.ev_task.get("completed")
                  and plan["intervals"][position]["available"]):
                # Finish this task's remaining quantity after a late physical response.
                # A later goal never raises this saved endpoint; a replacement is reviewed
                # in the frozen planner and resets the task identity above.
                planned_ev = self.ev_task["power"]
                phases = self.ev_task["phases"]
                carried_grid = self.ev_task["grid"]
            if self.ev_task:
                task_target = self.ev_task["target"]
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
            if ev_valid and (metered_ev > 1e-5 or carried_grid or grid_requested):
                limit = max(
                    [baseline, p.automatic_peak_kw]
                    + [
                        g["approved_peak_kw"] or baseline
                        for g in eligible
                        if g["approval_state"] == "granted" and g["approval_revision"] == g["revision"]
                    ]
                )
            if ess_valid and f["grid_store"][position] > 1e-5 and (
                joint or any(r["kind"] == "peak_precharge" for r in plan["reasons"])
            ):
                ess_limit = max(
                    [baseline, p.automatic_peak_kw]
                    + [
                        g["peak_kw"]
                        for g in plan.get("peak_permissions", [])
                        if g["state"] == "granted" and at < instant(g["deadline"]) <= at + timedelta(hours=24)
                    ]
                )
                limit = min(limit, ess_limit) if metered_ev > 1e-5 else ess_limit
        if self.appliance_peak_limit is not None:
            limit = max(limit,self.appliance_peak_limit)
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
        if (
            plan
            and position is not None
            and ev_valid
            and conditional_valid
            and not task_complete
            and o.connected
            and o.ev_state_known
        ):
            # Only explicitly scheduled conditional work can advance, after ESS absorbs the surplus.
            if (
                at - instant(plan.get("forecast_at", at.isoformat()))
            ).total_seconds() <= p.forecast_max_age_seconds:
                charge_room_kw = min(
                    c.ac_charge_kw, max(0, c.ess_capacity_kwh - o.ess_kwh) / c.ac_charge_efficiency / period_h
                )
                residual_pv = max(0, o.pv_ac_kw - o.house_kw - charge_room_kw)
                task = next(
                    (
                        task
                        for task in plan.get("conditional_tasks", [])
                        if at < instant(task["deadline"]) <= at + timedelta(hours=24)
                        and task["target_ev_kwh"] > o.ev_kwh + 0.02
                        and plan["intervals"][position]["available"]
                    ),
                    None,
                )
                phase_preparation = any(
                    instant(plan["intervals"][t]["start"]) <= at + timedelta(seconds=15)
                    and (
                        (f["three"][t] > 0.5 and o.ev_phases != 3) or (f["one"][t] > 0.5 and o.ev_phases != 1)
                    )
                    for t in range(position, min(position + 3, len(plan["intervals"])))
                )
                worthwhile = task and (
                    self.last_ev_kw > 0
                    or (instant(task["deadline"]) - at).total_seconds() >= 300
                    and task["quantity_kwh"]
                    >= c.minimum_current_a * c.voltage * min(c.phases) / 1000 * c.ev_efficiency / 12
                )
                if task and worthwhile and not phase_preparation:
                    ev = max(
                        ev, min(residual_pv, (task["target_ev_kwh"] - o.ev_kwh) / c.ev_efficiency / period_h)
                    )
                    conditional = True
        projection = self.peak.project(o, at, plan, position, limit, ev, self.ev_enabled, direct)
        headroom = projection.import_kw
        self.estimated_quarter_kwh = projection.prefix_kwh
        self.peak_evidence = {"at": at.isoformat(), "prefix_kwh": projection.prefix_kwh,
                              "deadline_safeguard": self.deadline_execution.evidence,
                              "task_target_kwh": task_target, "plan_id": plan["id"] if plan else None,
                              "unavoidable_kwh": projection.unavoidable_kwh,
                              "ev_limit_kw": projection.ev_kw, "import_limit_kw": projection.import_kw}
        desired_ess = net_house + (o.ev_power_kw if self.ev_enabled else 0)
        ess = 0.
        allowance_kwh = 0.
        if plan and position is not None and planned_ess:
            interval = plan["intervals"][position]
            slot_start, slot_end = instant(interval["start"]), instant(interval["end"])
            adopted = max(slot_start, instant(plan.get("adopted_at", interval["start"])))
            allowance_kwh = self.ess_delivery.available(slot_start, slot_end, adopted, at, planned_ess)
            window_h = min(period_h, (slot_end - at).total_seconds() / 3600)
            allowance_kw = allowance_kwh / window_h
            if planned_ess > 0:
                if o.ess_kwh > c.ess_automatic_kwh:
                    if planned_export and forecast_fresh and (not require_direct or direct is not None):
                        export_left = self.ess_export_delivery.available(slot_start, slot_end, adopted, at, planned_export)
                        export_request = min(export_left / max(window_h, (slot_end - at).total_seconds() / 3600),
                                             max(0., c.grid_connection_kw - max(0., -desired_ess)))
                    ess = min(allowance_kw, max(0., desired_ess) + export_request, available_discharge)
            else:
                surplus = max(0., -net_house - max(ev, o.ev_power_kw if self.ev_enabled else 0.))
                grid_kw = f["grid_store"][position] + (f["reserve_induced_grid"][position]
                                                       if joint and "reserve_induced_grid" in f else 0.)
                if joint and "reserve_refill_grid" in f:
                    slot_h = (slot_end - slot_start).total_seconds() / 3600
                    refill_kw = f["reserve_refill_grid"][position] / c.ac_charge_efficiency / slot_h
                    measured_deficit = max(0., c.ess_automatic_kwh - o.ess_kwh)
                    reachable_kw = measured_deficit / c.ac_charge_efficiency / window_h
                    grid_kw = max(0., grid_kw - refill_kw) + min(refill_kw, reachable_kw)
                # Only the grid portion of a mixed allocation can use import headroom.
                room = max(0., headroom - net_house - ev)
                if direct:
                    already_importing = min(direct.import_kw, max(0., -direct.ess_kw))
                    remaining_h = (900 - at.minute % 15 * 60 - at.second - at.microsecond / 1e6) / 3600
                    p1_limit = min(c.grid_connection_kw, max(0., (limit * .25 - projection.prefix_kwh) / remaining_h))
                    extra = min(headroom, p1_limit) - direct.import_kw
                    room = max(0., already_importing + (extra if direct.response_confirmed else min(0., extra)))
                ess = -min(
                    allowance_kw, c.ac_charge_kw, surplus + min(grid_kw, room),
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
            ess = min(max(0, net_house + external - headroom), physical_discharge)
        elif ev > 0 and abs(ev - self.last_ev_kw) > 0.5 and self.last_ev_kw > 0:
            if self.deviation_since is None:
                self.deviation_since = at
            if (at - self.deviation_since).total_seconds() < p.sustained_deviation_seconds:
                ev = min(self.last_ev_kw, max(0, headroom - net_house + ess))
        else:
            self.deviation_since = None
        if direct:
            # A command or inverter readback alone cannot free measured grid headroom.
            measured_ev = max(0., o.ev_power_kw)
            extra = max(0., headroom - direct.import_kw) if direct.response_confirmed else 0.
            ev = min(ev, measured_ev + extra)
            self.peak_evidence["import_kw"] = direct.import_kw
        # An optional task cannot purchase direct grid energy during a sustained source loss.
        if joint and plan and position is not None and (metered_ev > 1e-5 or grid_requested):
            ceiling = plan["ev_meter_ceiling_kwh"][position]
            ev = min(ev, max(0., ceiling - o.ev_kwh) / c.ev_efficiency / period_h)
        elif (plan and position is not None and plan["flows"]["grid_ev"][position] < 1e-5
                and not carried_grid and not grid_requested):
            eligible_discharge = min(
                available_discharge,
                max(0, o.ess_kwh - c.ess_automatic_kwh - o.ess_grid_kwh - protected_solar)
                * c.ac_discharge_efficiency
                / period_h,
            )
            if joint:
                eligible_discharge = min(available_discharge, max(0., measured_ess_kw or 0.))
                solar_source = o.pv_ac_kw + eligible_discharge
            else:
                solar_source = o.pv_ac_kw + direct_dc_ac + eligible_discharge
            source_limit = max(0, solar_source - (0 if conditional else o.house_kw))
            source_limited = source_limit < max(ev, o.ev_power_kw - phases * c.voltage / 1000) - 1e-6
            ev = min(ev, source_limit)
        if not o.ev_phase_known or not o.connected or not ev_valid or not o.ev_state_known or not progress_usable:
            ev = 0.0
        manual = (o.ev_progress or {}).get("manual") or {}
        manual_allowed = True
        if manual.get("enabled"):
            manual_allowed = manual["status"] == "active" and at < instant(manual["goal"]["deadline"])
            remaining = min(manual["quantity_kwh"] - manual["delivered_kwh"], manual["limit_kwh"] - o.ev_kwh)
            ev = min(ev, max(0.0, remaining) / c.ev_efficiency / period_h) if manual_allowed else 0.0
        amps = min(c.maximum_current_a, math.floor((ev + 1e-9) * 1000 / (c.voltage * phases)))
        if amps < c.minimum_current_a:
            amps = 0
        observed_amps = math.ceil(max(0., o.ev_power_kw) * 1000 / (phases * c.voltage))
        ramp_steps = max(0, observed_amps - amps)
        ramp_battery = sum(max(amps, observed_amps - step) * phases * c.voltage / 1000 * 5 / 3600
                           for step in range(1, ramp_steps)) * c.ev_efficiency
        quantity_limited = task_target is not None and ramp_battery > max(0., task_target - o.ev_kwh)
        if (amps and phases == o.ev_phases and o.ev_power_kw > amps * phases * c.voltage / 1000 + .01
                and (emergency or source_limited or quantity_limited or manual.get("enabled"))):
            # A live ramp cannot purchase extra source/peak/quantity permission.
            # Protection requests OFF; ordinary lower setpoints still ramp without stopping.
            amps = 0
        prepare_phase = bool(plan and plan.get("execution") and position is not None
            and f["one"][position] + f["three"][position] > .5 and task_target is not None
            and not task_complete and o.ev_kwh < task_target - 1e-6 and not amps and ev_valid and o.ev_state_known
            and o.ev_phase_known and o.connected and progress_usable and manual_allowed and (forecast_fresh or eligible)
            and (conditional_valid or eligible or grid_requested or carried_grid))
        ev = amps * phases * c.voltage / 1000
        if ess > 0:
            residual_demand = max(0., net_house + (o.ev_power_kw if self.ev_enabled else 0.))
            ess = min(ess, residual_demand + export_request)
        if direct:
            peak_ess, target = self.peak.reserve(at, plan, position, limit, baseline, direct, ess,
                                                o.ev_power_kw if ev_valid else 0., ev, physical_discharge)
            if peak_ess is not None:
                if peak_ess > max(0., ess):
                    self.ess_reserve.requested(at, p.measurement_max_age_seconds)
                ess = peak_ess
                emergency = True
            self.peak_evidence.update(protection_target_kw=target, ess_peak_override=peak_ess is not None)
        self.last_ev_kw = ev
        self.last_tick = at
        self.last_import_kw = max(0, net_house + ev - ess)
        reason = (
            "EV hands-off; advisory plan only, ESS balancing continues" if not self.ev_enabled else
            "Charger phase information unavailable; EV paused, ESS balancing continues"
            if not o.ev_phase_known
            else "EV paused: charging progress unavailable" if not progress_usable
            else
            "Quarter-hour peak protection"
            if emergency
            else "Active EV task target reached" if task_complete
            else "EV task authority unavailable" if not ev_valid
            else "EV task source unavailable" if source_limited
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
                instant(plan["intervals"][position]["end"])) if plan and position is not None else
                o.at + timedelta(seconds=p.measurement_max_age_seconds),
            target_kwh=task_target,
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
        connection_epoch: Callable[[], int | None] | None = None,
    ) -> None:
        self.client, self.entities, self.c, self.enabled = client, entities, capabilities, enabled
        self.clock, self.ev_guard = clock, ev_guard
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
        if not self.enabled or self.generation and self.generation() != self.command_generation:
            raise StaleDispatch()
        if key != "ess_setpoint" and (not self.ev_enabled or self.dispatch_ev_epoch != self.ev_epoch
                or self.dispatch_target_epoch != self.target_epoch):
            raise StaleDispatch("EV control or target was revoked")
        if (self.active_observation and self.active_observation.ev_power_kw >= .1
                and (key == "current" or key == "force" and str(value) == "1")):
            self.ev_sent_at = self.clock() if self.clock else datetime.now(UTC)
        await self.client.service(domain, service, {"entity_id": self.entities[key], value_key: value})
        self.write_dispatched = True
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
                await self.client.service(domain, service, {"entity_id": self.entities[key], value_key: value})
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

    async def apply_ess(self, command: Command, generation: int) -> None:
        epoch = self.connection_epoch() if self.connection_epoch else 0
        if epoch is None:
            return
        value = -math.trunc(command.ess_kw * 1000 / 10) * 10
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
                    self.resume_after = command.at + timedelta(seconds=RESUME_DELAY_SECONDS)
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
                    self.resume_after = command.at + timedelta(seconds=RESUME_DELAY_SECONDS)
                if self.resume_after is not None and command.at < self.resume_after:
                    self.charging_since = None
                    return
                await self.write("number", "set_value", "current", "value", command.current_a)
                await self.write("select", "select_option", "force", "option", "2")
                self.resume_after = None
            else:
                await self.write("select", "select_option", "force", "option", "1")
                if self.resume_after is None or observation.ev_power_kw >= .1:
                    self.resume_after = command.at + timedelta(seconds=RESUME_DELAY_SECONDS)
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
