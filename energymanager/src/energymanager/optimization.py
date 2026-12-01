"""Sparse joint EV/ESS MILP. All powers are kW; storage and flows use kWh."""

from __future__ import annotations

from bisect import bisect_right

import math
from collections import defaultdict
from collections.abc import Callable, Hashable, Sequence
from datetime import datetime, timedelta
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

import highspy
import numpy as np

from .appliance_plan import CycleCurve, starts_for
from .domain import Snapshot
from .ev_path import add_ev_path
from .ev_timing import EVPhaseClock, execution_protocol, initial_ev_phase_clock
from .execution import delivery_fraction, transition_power, transition_trace, wait_events
from .validation import TOL

INF = highspy.kHighsInf
MIP_FEASIBILITY_TOLERANCE = 1e-7


class LinearModel:
    """Collect sparse rows once rather than making thousands of Python solver calls."""

    def __init__(self) -> None:
        self.lower: list[float] = []
        self.upper: list[float] = []
        self.integer: list[int] = []
        self.cost: list[float] = []
        self.row_lower: list[float] = []
        self.row_upper: list[float] = []
        self.starts: list[int] = [0]
        self.indices: list[int] = []
        self.values: list[float] = []
        self.variables: dict[str, list[int]] = {}
        self.hint_groups: dict[tuple[Hashable, ...], Sequence[int] | None] = {}
        self.execution_check: Callable[[list[float]], tuple[list[int], list[float]]] | None = None

    def variable(
        self, name: str, count: int, upper: float = INF, lower: float = 0, integer: bool = False,
        *, scope: tuple[Hashable, ...] = (),
    ) -> list[int]:
        indexes = list(range(len(self.lower), len(self.lower) + count))
        self.variables[name] = indexes
        if not name.startswith("_"):
            self.register_hint_group((name, *scope), indexes)
        self.lower.extend([lower] * count)
        self.upper.extend([upper] * count)
        self.cost.extend([0.0] * count)
        if integer:
            self.integer.extend(indexes)
        return indexes

    def register_hint_group(self, key: tuple[Hashable, ...], indexes: Sequence[int]) -> None:
        self.hint_groups[key] = None if key in self.hint_groups else indexes

    def row(self, terms: Sequence[tuple[int, float]], lower: float = -INF, upper: float = INF) -> None:
        combined: dict[int, float] = defaultdict(float)
        for index, coefficient in terms:
            combined[index] += coefficient
        for index, coefficient in combined.items():
            if abs(coefficient) > 1e-14:
                self.indices.append(index)
                self.values.append(coefficient)
        self.starts.append(len(self.indices))
        self.row_lower.append(lower)
        self.row_upper.append(upper)

    def equality(self, terms: Sequence[tuple[int, float]], value: float = 0) -> None:
        self.row(terms, value, value)

    def accepts(self, values: list[float], tolerance: float = 1e-6) -> bool:
        """Check a complete candidate against every bound, integer and sparse row."""
        candidate = np.asarray(values)
        if len(values) != len(self.lower) or not np.all(np.isfinite(candidate)):
            return False
        if np.any(candidate < np.asarray(self.lower) - tolerance) or np.any(
            candidate > np.asarray(self.upper) + tolerance
        ):
            return False
        integers = candidate[self.integer]
        if np.any(np.abs(integers - np.rint(integers)) > tolerance):
            return False
        totals = self.row_activities(candidate)
        execution = getattr(self, "execution_check", None)
        if execution is not None:
            rows, corrections = execution(values)
            for row, correction in zip(rows, corrections):
                totals[row] -= correction
        return bool(np.all(totals >= np.asarray(self.row_lower) - tolerance)
                    and np.all(totals <= np.asarray(self.row_upper) + tolerance))

    def row_activities(self, candidate: np.ndarray) -> np.ndarray:
        starts = np.asarray(self.starts)
        occupied = np.diff(starts) > 0
        totals = np.zeros(len(self.row_lower))
        products = np.asarray(self.values) * candidate[self.indices]
        totals[occupied] = np.add.reduceat(products, starts[:-1][occupied])
        return totals

    def audit_seed(self, native: list[float], canonical: list[float]) -> dict[str, Any]:
        """Check both complete vectors against the exact path model passed to HiGHS."""
        column_lower, column_upper = np.asarray(self.lower), np.asarray(self.upper)
        row_lower, row_upper = np.asarray(self.row_lower), np.asarray(self.row_upper)
        integer_columns = np.asarray(self.integer, dtype=np.intp)
        tolerance = MIP_FEASIBILITY_TOLERANCE

        def inspect(candidate: np.ndarray) -> dict[str, Any]:
            if candidate.shape != column_lower.shape or not np.all(np.isfinite(candidate)):
                return {"feasible": False, "error": "Invalid seed vector"}
            activities = self.row_activities(candidate)
            rows = np.maximum(row_lower - activities, activities - row_upper)
            columns = np.maximum(column_lower - candidate, candidate - column_upper)
            integers = candidate[integer_columns]
            integrality = np.abs(integers - np.rint(integers))
            bad_rows = np.flatnonzero(rows > tolerance).tolist()
            bad_bounds = np.flatnonzero(columns > tolerance).tolist()
            bad_integers = integer_columns[integrality > tolerance].tolist()
            return {
                "feasible": not (bad_rows or bad_bounds or bad_integers),
                "failing_rows": bad_rows,
                "failing_bounds": bad_bounds,
                "failing_integers": bad_integers,
                "max_row_residual": float(np.max(rows, initial=0.)),
                "max_bound_residual": float(np.max(columns, initial=0.)),
                "max_integrality_residual": float(np.max(integrality, initial=0.)),
            }

        before, after = np.asarray(native), np.asarray(canonical)
        changed = np.flatnonzero(np.abs(before - after) > tolerance).tolist() if before.shape == after.shape else None
        return {
            "tolerance": tolerance,
            "changed_columns": changed,
            "native": inspect(before),
            "canonical": inspect(after),
        }

    def solver(self) -> highspy.Highs:
        model = highspy.Highs()
        for name, value in (
            ("output_flag", False),
            ("threads", 1),
            ("random_seed", 7),
            ("mip_rel_gap", 0.0001),
            ("mip_feasibility_tolerance", MIP_FEASIBILITY_TOLERANCE),
        ):
            model.setOptionValue(name, value)
        count = len(self.lower)
        model.addCols(
            count,
            np.asarray(self.cost),
            np.asarray(self.lower),
            np.asarray(self.upper),
            0,
            np.zeros(count + 1, dtype=np.int32),
            np.array([], dtype=np.int32),
            np.array([]),
        )
        if self.integer:
            model.changeColsIntegrality(
                len(self.integer),
                np.asarray(self.integer, dtype=np.int32),
                np.ones(len(self.integer), dtype=np.uint8),
            )
        model.addRows(
            len(self.row_lower),
            np.asarray(self.row_lower),
            np.asarray(self.row_upper),
            len(self.values),
            np.asarray(self.starts, dtype=np.int32),
            np.asarray(self.indices, dtype=np.int32),
            np.asarray(self.values),
        )
        return model


class JointModel:
    def __init__(
        self,
        snapshot: Snapshot,
        *,
        optional: bool = False,
        ceilings: list[float] | None = None,
        grid_ess: bool = False,
        service: dict[str, float] | None = None,
        relaxed_service: bool = False,
        ev_total_limit: float | None = None,
        tight_ceilings: bool = False,
        joint_routes: bool = False,
        exact_ev_deadline: float | None = None,
        ev_off_from: int | None = None,
        ev_commands: list[tuple[int, int]] | None = None,
    ) -> None:
        execution_protocol(snapshot)
        self.snapshot = snapshot
        self.joint_routes = joint_routes
        self.exact_ev = exact_ev_deadline is not None and snapshot.execution is not None
        self.ess_ev_sources = ("solar_dis_ev", "grid_dis_ev") if joint_routes else ("solar_dis_ev",)
        self.ess_export_sources = ("solar_dis_export", "grid_dis_export") if joint_routes else ()
        self.ev_sources = ("pv_ev", "grid_ev", *self.ess_ev_sources)
        self.ess_other_sources = ("solar_dis_house", "grid_dis_house", *self.ess_export_sources)
        self.deadline_bounds: dict[str, int] | None = None
        self.linear = LinearModel()
        self.optional = optional
        self.seed_issue: str | None = None
        self.service = service or {}
        self.relaxed_service = relaxed_service
        self.tight_ceilings = tight_ceilings
        self.ceilings = ceilings
        self.goal_slack: dict[str, int] = {}
        self.quarters: dict[str, list[int]] = defaultdict(list)
        self.quarter_extensions: dict[tuple[str, str], list[int]] = {}
        self.months: dict[str, int] = {}
        self.rolling_metadata: dict[int, tuple[int, int, list[tuple[list[int], float]]]] = {}
        self.continuity_limits_added = False
        self.execution_products: list[tuple[int, int, int]] = []
        self.execution_power_rows: list[int] = []
        self.execution_arcs: list[dict[tuple[EVPhaseClock, int], tuple[int, EVPhaseClock]]] = []
        self.execution_wait_flags: list[list[tuple[int, list[int]]]] = []
        self.build(ceilings, grid_ess, ev_total_limit)
        # Append operational bookkeeping after the physical model. Keep its variable
        # ordering stable for the economic MIP and its checked starting schedule.
        self.linear.variable("phase_setting", len(snapshot.intervals), 1, integer=self.exact_ev)
        restarts = self.linear.variable("phase_restart", len(snapshot.intervals), 1)
        self.operations.update({index: 10.0 for index in restarts})
        if self.exact_ev:
            assert exact_ev_deadline is not None
            add_ev_path(self, exact_ev_deadline, ev_off_from=ev_off_from, ev_commands=ev_commands)
        elif snapshot.execution is not None:
            self.add_execution_limits()

    def build(self, ceilings: list[float] | None, grid_ess: bool, ev_total_limit: float | None) -> None:
        s, m = self.snapshot, self.linear
        c, p, o = s.capabilities, s.policy, s.observation
        n = len(s.intervals)
        # Explicit solar allocation includes DC PV routed directly through the inverter.
        for name in (
            "pv_ev",
            "pv_house",
            "pv_store",
            "export",
            "curtail",
            "grid_ev",
            "grid_house",
            "grid_store",
            "solar_dis_ev",
            "solar_dis_house",
            "grid_dis_house",
            "dc_store",
            "dc_invert",
        ):
            m.variable(name, n, c.grid_connection_kw + c.dc_charge_kw)
        if self.joint_routes:
            for name in ("grid_dis_ev", *self.ess_export_sources):
                m.variable(name, n, c.ac_discharge_kw)
        if self.joint_routes:
            m.variable("induced_grid_ev", n, c.grid_connection_kw)
            m.variable("grid_ev_allocation_mode", n, 1, integer=True)
            m.variable("grid_ev_purchase_mode", n, 1, integer=True)
        ev = m.variable("ev_energy", n + 1, s.ev_ceiling_kwh)
        solar = m.variable("ess_solar", n + 1, c.ess_capacity_kwh - s.ess_stock_origin_kwh)
        grid = m.variable("ess_grid", n + 1, c.ess_capacity_kwh - s.ess_stock_origin_kwh)
        for name in (
            "one",
            "three",
            "battery_charge",
            "converter_charge",
            "grid_direction",
            "pv_store_mode",
            "start",
        ):
            m.variable(name, n, 1, integer=name != "start")
        for name in ("amps_one", "amps_three"):
            m.variable(name, n, c.maximum_current_a, integer=True)
        m.variable("variation", n, max(c.voltage * 3 * c.maximum_current_a / 1000, o.ev_power_kw))
        m.variable("phase_change", n, 1, integer=self.exact_ev)
        m.variable("non_grid_cumulative", n + 1)
        m.variable("grid_cumulative", n + 1)
        appliance_support: dict[int,list[datetime]] = {}
        if s.appliance:
            task = s.appliance
            power = m.variable("dishwasher_power",n,c.grid_connection_kw)
            choices = starts_for(s)
            idle = task["idle_w"]/1000
            if task.get("points") and not choices:
                m.equality([],1)  # Explicit infeasibility; never silently omit a required cycle.
            if choices:
                selection = m.variable("dishwasher_start",len(choices),1,integer=True)
                m.equality([(index,1) for index in selection],1)
                curve = CycleCurve(task["points"])
                coefficients: list[list[tuple[int,float]]] = [[] for _ in s.intervals]
                interval_ends = [interval.end for interval in s.intervals]
                for index,at in zip(selection,choices):
                    curve_end = at+timedelta(seconds=curve.times[-1])
                    first_index = bisect_right(interval_ends,at)
                    for t in range(first_index,n):
                        interval = s.intervals[t]
                        if interval.start >= curve_end:
                            break
                        value = curve.mean_kw(at,interval.start,interval.end,task["idle_w"])-idle
                        if abs(value)>1e-12:
                            coefficients[t].append((index,-value))
                for t in range(n):
                    m.equality([(power[t],1),*coefficients[t]],idle)
                    if grid_ess:
                        interval=s.intervals[t]
                        same_month=interval.start.astimezone(ZoneInfo(p.timezone)).strftime("%Y-%m")==s.intervals[0].start.astimezone(ZoneInfo(p.timezone)).strftime("%Y-%m")
                        baseline=max(p.billing_floor_kw,o.monthly_peak_kw) if same_month else p.billing_floor_kw
                        for column,negative_delta in coefficients[t]:
                            if interval.house_kw+idle-negative_delta-interval.pv_ac_kw>baseline+1e-8:
                                appliance_support.setdefault(column,[]).append(interval.start)
            else:
                for index in power:
                    m.equality([(index,1)],idle)
        v = m.variables
        m.equality([(ev[0], 1)], o.ev_kwh)
        m.equality([(solar[0], 1)], o.ess_kwh - s.ess_stock_origin_kwh - o.ess_grid_kwh)
        m.equality([(grid[0], 1)], o.ess_grid_kwh)
        m.equality([(v["non_grid_cumulative"][0], 1)])
        m.equality([(v["grid_cumulative"][0], 1)])
        self.economic: dict[int, float] = defaultdict(float)
        self.cash: dict[int, float] = defaultdict(float)
        self.operations: dict[int, float] = defaultdict(float)
        total_withdrawal = 0.0
        initial_month = s.intervals[0].start.astimezone(ZoneInfo(p.timezone)).strftime("%Y-%m")
        background_peaks = [i.start for i in s.intervals if grid_ess and
                            i.house_kw+(s.appliance["idle_w"]/1000 if s.appliance and not s.appliance.get("points") else 0)
                            -i.pv_ac_kw>max(p.billing_floor_kw,o.monthly_peak_kw
                            if i.start.astimezone(ZoneInfo(p.timezone)).strftime("%Y-%m")==initial_month else 0)]
        service_deadlines = sorted(g.deadline for g in s.goals) if grid_ess else []
        meter_ceilings = s.metered_ev_ceilings_kwh() if self.joint_routes else []
        for t, interval in enumerate(s.intervals):
            dt = interval.hours

            def get(name: str) -> int:
                return v[name][t]

            power_terms = [(get("amps_one"), c.voltage / 1000), (get("amps_three"), c.voltage * 3 / 1000)]
            charge_terms = [(get(name), 1) for name in self.ev_sources]
            if s.execution is None:
                m.equality(charge_terms + [(index, -coef) for index, coef in power_terms])
            for phase, phase_allowed in (("one", 1 in c.phases), ("three", 3 in c.phases)):
                phase_active, amps = get(phase), get(f"amps_{phase}")
                m.row([(amps, 1), (phase_active, -c.maximum_current_a)], upper=0)
                m.row([(amps, 1), (phase_active, -c.minimum_current_a)], lower=0)
                if not phase_allowed or not interval.available:
                    m.upper[phase_active] = 0
                if s.execution is None and (interval.start - s.intervals[0].start).total_seconds() < 15:
                    if (phase == "three") != (o.ev_phases == 3):
                        m.upper[phase_active] = 0
            m.row([(get("one"), 1), (get("three"), 1)], upper=1)
            commitment = s.ev_commitment(t)
            if commitment is not None:
                committed_kw, phases = commitment
                phase = "three" if phases == 3 else "one"
                amps = round(committed_kw * 1000 / (phases * c.voltage)) if interval.available else 0
                for mode in ("one", "three"):
                    hold_active = float(amps > 0 and mode == phase)
                    m.equality([(get(mode), 1)], hold_active)
                    m.equality([(get(f"amps_{mode}"), 1)], amps if hold_active else 0)
            # The converter direction is separate from net battery direction.
            ac_charge = [(get("pv_store"), 1), (get("grid_store"), 1)]
            discharge_sources = (*self.ess_ev_sources, *self.ess_other_sources)
            battery_dis = [(get(name), 1 / c.ac_discharge_efficiency) for name in discharge_sources]
            converter_out: list[tuple[int, float]] = [(get(name), 1) for name in discharge_sources]
            converter_out.append((get("dc_invert"), c.ac_discharge_efficiency))
            m.row(ac_charge + [(get("converter_charge"), -c.ac_charge_kw)], upper=0)
            m.row(converter_out + [(get("converter_charge"), c.ac_discharge_kw)], upper=c.ac_discharge_kw)
            m.row([(get("dc_store"), 1), (get("dc_invert"), 1)], upper=interval.pv_dc_kw)
            m.upper[get("dc_store")] = c.dc_charge_kw
            m.row(
                [(get("dc_store"), c.dc_efficiency)]
                + [(index, coef * c.ac_charge_efficiency) for index, coef in ac_charge]
                + [(get("battery_charge"), -c.battery_charge_kw)],
                upper=0,
            )
            m.row(
                battery_dis + [(get("battery_charge"), c.battery_discharge_kw)], upper=c.battery_discharge_kw
            )
            m.row([(solar[t], 1), (grid[t], 1)], upper=c.ess_capacity_kwh - s.ess_stock_origin_kwh)
            floor = c.ess_automatic_kwh - s.ess_stock_origin_kwh
            if floor > 0:
                # The charge-side mode includes idle and has zero battery discharge.
                m.row([(solar[t + 1], 1), (grid[t + 1], 1), (get("battery_charge"), floor)], lower=floor)
            m.equality(
                [
                    (solar[t + 1], 1),
                    (solar[t], -1),
                    (get("pv_store"), -dt * c.ac_charge_efficiency),
                    (get("dc_store"), -dt * c.dc_efficiency),
                    (get("solar_dis_ev"), dt / c.ac_discharge_efficiency),
                    (get("solar_dis_house"), dt / c.ac_discharge_efficiency),
                ] + ([(get("solar_dis_export"), dt / c.ac_discharge_efficiency)] if self.joint_routes else [])
            )
            m.equality(
                [
                    (grid[t + 1], 1),
                    (grid[t], -1),
                    (get("grid_store"), -dt * c.ac_charge_efficiency),
                    (get("grid_dis_house"), dt / c.ac_discharge_efficiency),
                ] + ([(get(name), dt / c.ac_discharge_efficiency)
                      for name in ("grid_dis_export", "grid_dis_ev")] if self.joint_routes else [])
            )
            m.equality(
                [(get(name), 1) for name in ("pv_ev", "pv_house", "pv_store", "export", "curtail")]
                + [(get("dc_invert"), -c.ac_discharge_efficiency)]
                + [(get(name), -1) for name in self.ess_export_sources],
                interval.pv_ac_kw,
            )
            if self.joint_routes:
                m.row([(get(name), 1) for name in self.ess_export_sources] + [(get("export"), -1)], upper=0)
                m.row([(get("pv_store"), 1), (get("pv_store_mode"), -c.ac_charge_kw)], upper=0)
            else:
                # Preserve the historical source allocation rule for its replay model.
                m.row([(get("pv_store"), 1), (get("pv_store_mode"), -c.ac_charge_kw)], upper=0)
                house_limit = c.grid_connection_kw if s.appliance else interval.house_kw
                m.row([(get("grid_house"), 1), (get("pv_store_mode"), house_limit)], upper=house_limit)
            m.equality(
                [(get(name), 1) for name in ("pv_house", "grid_house", "solar_dis_house", "grid_dis_house")]
                + ([(get("dishwasher_power"),-1)] if s.appliance else []),
                interval.house_kw,
            )
            m.equality(
                [(ev[t + 1], 1), (ev[t], -1)]
                + [(index, -coef * dt * c.ev_efficiency) for index, coef in charge_terms],
                -interval.withdrawal_kwh,
            )
            total_withdrawal += interval.withdrawal_kwh
            m.equality(
                [
                    (v["non_grid_cumulative"][t + 1], 1),
                    (v["non_grid_cumulative"][t], -1),
                    (get("pv_ev"), -dt * c.ev_efficiency),
                    (get("solar_dis_ev"), -dt * c.ev_efficiency),
                ] + ([(get("grid_dis_ev"), -dt * c.ev_efficiency)] if self.joint_routes else [])
            )
            m.equality(
                [
                    (v["grid_cumulative"][t + 1], 1),
                    (v["grid_cumulative"][t], -1),
                    (get("grid_ev"), -dt * c.ev_efficiency),
                ]
            )
            if self.joint_routes:
                induced, choose = get("induced_grid_ev"), get("grid_ev_allocation_mode")
                # Attribution of AC PV diverted to the EV while the household imports.
                pv, house = get("pv_ev"), get("grid_house")
                m.row([(induced, 1), (pv, -1)], upper=0.)
                m.row([(induced, 1), (house, -1)], upper=0.)
                m.row([(induced, 1), (pv, -1), (choose, m.upper[pv])], lower=0.)
                m.row([(induced, 1), (house, -1), (choose, -m.upper[house])], lower=-m.upper[house])
                purchase = get("grid_ev_purchase_mode")
                metered_ev = [(get("grid_ev"), 1.), (induced, 1.)]
                m.row(metered_ev + [(purchase, -c.grid_connection_kw)], upper=0.)
                big = c.ev_capacity_kwh
                m.row([(column, coef * dt * c.ev_efficiency) for column, coef in metered_ev]
                      + [(ev[t], 1.), (purchase, big)], upper=meter_ceilings[t] + big)
            if ceilings:
                # This restricts new charging; an initially high SoC does not force discharge.
                inactive_headroom = max(0.0, c.ev_capacity_kwh - ceilings[t])
                m.row(
                    [(ev[t + 1], 1), (get("one"), inactive_headroom), (get("three"), inactive_headroom)],
                    upper=c.ev_capacity_kwh,
                )
                if self.tight_ceilings:
                    m.upper[ev[t + 1]] = max(ceilings[t], o.ev_kwh - total_withdrawal)
            ordinary_support = False
            if grid_ess:
                for times in (background_peaks,service_deadlines):
                    position=bisect_right(times,interval.start)
                    if position<len(times) and times[position]<=interval.start+timedelta(hours=24):
                        ordinary_support=True
                        break
            support_columns = []
            if grid_ess and not ordinary_support:
                for column,times in appliance_support.items():
                    position=bisect_right(times,interval.start)
                    if position<len(times) and times[position]<=interval.start+timedelta(hours=24):
                        support_columns.append(column)
            if not self.joint_routes and (not grid_ess or not (ordinary_support or support_columns)):
                m.upper[get("grid_store")] = 0
            elif not self.joint_routes and not ordinary_support:
                m.row([(get("grid_store"),1)]+[(column,-c.ac_charge_kw) for column in support_columns],upper=0)
            imp = [(get(name), 1) for name in ("grid_ev", "grid_house", "grid_store")]
            m.row(imp + [(get("grid_direction"), -c.grid_connection_kw)], upper=0)
            m.row(
                [(get("export"), 1), (get("grid_direction"), c.grid_connection_kw)],
                upper=c.grid_connection_kw,
            )
            for index, coefficient in imp:
                self.cash[index] += dt * p.import_eur_kwh * coefficient
            self.cash[get("export")] -= dt * p.export_eur_kwh
            for name in (
                "pv_store",
                "grid_store",
                "dc_store",
                "solar_dis_ev",
                "solar_dis_house",
                "grid_dis_house",
            ):
                self.operations[get(name)] += dt / max(1, c.ess_capacity_kwh)
            self.operations[get("start")] = 10.0
            self.operations[get("phase_change")] = 5.0
            self.operations[get("variation")] = 0.1
            # Explicit readiness: prefer earlier delivery, without changing required quantity.
            self.operations[get("amps_one")] = dt * t / max(1, n) * c.voltage / 1000 * 0.01
            self.operations[get("amps_three")] = self.operations[get("amps_one")] * 3
            active = [(get("one"), 1), (get("three"), 1)]
            if t:
                active += [(v["one"][t - 1], -1), (v["three"][t - 1], -1)]
                old_power = [
                    (v["amps_one"][t - 1], c.voltage / 1000),
                    (v["amps_three"][t - 1], c.voltage * 3 / 1000),
                ]
                for sign in (-1, 1):
                    m.row(
                        [(index, sign * coef) for index, coef in power_terms]
                        + [(index, -sign * coef) for index, coef in old_power]
                        + [(get("variation"), -1)],
                        upper=0,
                    )
            else:
                for sign in (-1, 1):
                    m.row([(index, sign * coef) for index, coef in power_terms]
                          + [(get("variation"), -1)], upper=sign * max(0.0, o.ev_power_kw))
            m.row(active + [(get("start"), -1)], upper=0 if t or o.ev_power_kw < 0.1 else 1)
            quarter = interval.start.replace(minute=interval.start.minute // 15 * 15, second=0, microsecond=0)
            self.quarters[quarter.isoformat()].append(t)
        m.row([(solar[n], 1), (grid[n], 1)], upper=c.ess_capacity_kwh - s.ess_stock_origin_kwh)
        self.economic.update(self.cash)
        if s.ev_known_at(n):
            self.economic[ev[-1]] -= p.ev_value_eur_kwh
        self.economic[solar[-1]] -= p.ess_value_eur_kwh
        self.economic[grid[-1]] -= p.ess_value_eur_kwh
        deficits: list[tuple[int, float]] = []
        deficit_slacks: list[int | None] = []
        for goal in s.goals:
            k = s.checkpoint_index(goal.deadline)
            if not s.ev_known_at(k):
                continue
            if not s.intervals[0].start <= goal.deadline <= s.intervals[-1].end:
                continue
            target = self.service.get(goal.id, goal.target(c, p))
            terms: list[tuple[int, float]] = [(ev[k], 1)]
            slack = None
            if self.relaxed_service:
                slack = m.variable(f"shortfall_{goal.id}", 1, target)[0]
                terms.append((slack, 1))
                self.goal_slack[goal.id] = slack
            m.row(terms, lower=target)
            margin_at = max(
                s.intervals[0].start, goal.deadline - timedelta(minutes=p.completion_margin_minutes)
            )
            margin_index = s.checkpoint_index(margin_at)
            if margin_index < k and not self.relaxed_service:
                shortage = m.variable(f"margin_shortfall_{goal.id}", 1, target)[0]
                m.row([(ev[margin_index], 1), (shortage, 1)], lower=target)
                self.operations[shortage] = 10000 / c.ev_capacity_kwh
            withdrawals = sum(i.withdrawal_kwh for i in s.intervals[:k])
            deficits.append((k, target + withdrawals - o.ev_kwh))
            deficit_slacks.append(slack)
        energy_need = max([0.0] + [value for _, value in deficits])
        if self.optional and not self.joint_routes and energy_need <= 1e-7:
            for t in range(n):
                elapsed = 0.0
                k = t
                while k < n and elapsed < 5 / 60 - 1e-9:
                    m.row([(v["start"][t], 1), (v["one"][k], -1), (v["three"][k], -1)], upper=0)
                    elapsed += s.intervals[k].hours
                    k += 1
                if elapsed < 5 / 60 - 1e-9:
                    m.upper[v["start"][t]] = 0
        quantum = min(c.phases) * c.voltage / 1000 * c.ev_efficiency * max(i.hours for i in s.intervals)
        # Integer amperes require a final increment. Zero-deficit witness still permits no grid.
        rounding = quantum * c.minimum_current_a
        if not self.optional:
            delivered = [(v["non_grid_cumulative"][-1], 1), (v["grid_cumulative"][-1], 1)]
            if self.relaxed_service:
                maximum = m.variable("service_energy_maximum", 1, energy_need)[0]
                witnesses = m.variable("service_energy_witness", len(deficits) + 1, 1, integer=True)
                m.equality([(index, 1) for index in witnesses], 1)
                big_service = max(1, c.ev_capacity_kwh + total_withdrawal + energy_need)
                m.row([(maximum, 1), (witnesses[0], big_service)], upper=big_service)
                for j, (_, deficit) in enumerate(deficits):
                    shortfall = deficit_slacks[j]
                    terms = [(maximum, 1.0)] + ([(shortfall, 1.0)] if shortfall is not None else [])
                    m.row(terms, lower=deficit)
                    m.row(terms + [(witnesses[j + 1], big_service)], upper=deficit + big_service)
                m.row(delivered + [(maximum, -1), (witnesses[0], rounding)], upper=rounding)
            else:
                cap = energy_need + rounding if energy_need > 1e-7 else 0.0
                m.row(delivered, upper=cap if ev_total_limit is None else ev_total_limit)
        if not self.joint_routes:
            self.add_causal_purchase_limits(deficits, deficit_slacks, total_withdrawal, energy_need, rounding)

        zone = ZoneInfo(p.timezone)
        for quarter_key, slots in self.quarters.items():
            first = s.intervals[slots[0]]
            month = first.start.astimezone(zone).strftime("%Y-%m")
            if month not in self.months:
                peak = m.variable(
                    f"peak_{month}",
                    1,
                    c.grid_connection_kw,
                    max(p.billing_floor_kw, o.monthly_peak_kw) if not self.months else p.billing_floor_kw,
                )[0]
                self.months[month] = peak
                self.cash[peak] = p.capacity_eur_kw_month
                self.economic[peak] = p.capacity_eur_kw_month
            prefix = o.quarter_import_kwh if slots[0] == 0 else 0
            terms = [
                (v[name][t], s.intervals[t].hours)
                for t in slots
                for name in ("grid_ev", "grid_house", "grid_store")
            ]
            m.row(terms + [(self.months[month], -0.25)], upper=-prefix)
            baseline = (
                max(p.billing_floor_kw, o.monthly_peak_kw)
                if month == s.intervals[0].start.astimezone(zone).strftime("%Y-%m")
                else p.billing_floor_kw
            )
            eligible = [
                g
                for g in s.goals
                if first.start < g.deadline and (g.earliest is None or first.start >= g.earliest)
            ]
            automatic = max(baseline, p.automatic_peak_kw)
            big_quarter = c.grid_connection_kw * 0.25
            if s.appliance and s.appliance.get("points") and not s.appliance.get("started_at"):
                task = s.appliance
                choices = starts_for(s)
                dwelling = [index for index,at in zip(v.get("dishwasher_start",[]),choices)
                          if at < s.intervals[slots[-1]].end and at+timedelta(seconds=task["curve_seconds"]) > first.start]
                ceiling = max(automatic,task.get("approved_peak_kw") or 0)
                if dwelling:
                    m.row(terms+[(index,big_quarter) for index in dwelling],upper=ceiling*.25-prefix+big_quarter)
            for resource in ("grid_ev", "grid_store"):
                controlled = m.variable(f"quarter_control_{resource}_{quarter_key}", 1, 1, integer=True)[0]
                meter_sources = (resource, "induced_grid_ev") if self.joint_routes and resource == "grid_ev" else (resource,)
                m.row(
                    [(v[name][t], s.intervals[t].hours) for t in slots for name in meter_sources]
                    + [(controlled, -big_quarter)], upper=0.,
                )
                if self.joint_routes and resource == "grid_store":
                    # PV can supply storage while the house imports. This
                    # allocation cannot bypass the ESS quarter permission.
                    for t in slots:
                        m.row([(v["grid_house"][t], 1.), (v["pv_store_mode"][t], c.grid_connection_kw),
                               (controlled, -c.grid_connection_kw)], upper=c.grid_connection_kw)
                extensions: list[tuple[int, float]] = []
                if resource == "grid_ev":
                    for g in eligible:
                        if (
                            g.approval_state != "granted"
                            or g.approval_revision != g.revision
                            or (g.approved_peak_kw or 0) <= automatic
                        ):
                            continue
                        k = s.checkpoint_index(g.deadline)
                        deficit = g.target(c, p) + sum(i.withdrawal_kwh for i in s.intervals[:k]) - o.ev_kwh
                        if deficit <= 0:
                            continue
                        use = m.variable(f"quarter_grant_{quarter_key}_{g.id}", 1, 1, integer=True,
                                         scope=(resource, quarter_key, g.id, g.revision))[0]
                        # A higher ceiling buys only energy still attributable to this exact goal.
                        end = slots[-1] + 1
                        m.row(
                            [
                                (v["non_grid_cumulative"][end], 1),
                                (v["grid_cumulative"][end], 1),
                                (use, c.ev_capacity_kwh * 4),
                            ],
                            upper=deficit + rounding + c.ev_capacity_kwh * 4,
                        )
                        extensions.append((use, -((g.approved_peak_kw or automatic) - automatic) * 0.25))
                else:
                    for grant in s.peak_permissions:
                        if (
                            grant.state == "granted"
                            and grant.forecast_id == s.forecast_id
                            and first.start < grant.deadline <= first.start + timedelta(hours=24)
                            and grant.peak_kw > automatic
                        ):
                            use = m.variable(f"quarter_grant_{quarter_key}_{grant.id}", 1, 1, integer=True,
                                             scope=(resource, quarter_key, grant.id, grant.forecast_id))[0]
                            extensions.append((use, -(grant.peak_kw - automatic) * 0.25))
                if s.appliance and (s.appliance.get("approved_peak_kw") or 0)>automatic:
                    task = s.appliance
                    overlap = [index for index,at in zip(v.get("dishwasher_start",[]),starts_for(s))
                               if at < s.intervals[slots[-1]].end and at+timedelta(seconds=task["curve_seconds"])>first.start]
                    if overlap:
                        appliance_grant = m.variable(f"appliance_grant_{resource}_{quarter_key}",1,1,integer=True)[0]
                        m.row([(appliance_grant,1)]+[(index,-1) for index in overlap],upper=0)
                        extensions.append((appliance_grant,-(task["approved_peak_kw"]-automatic)*.25))
                if extensions:
                    self.quarter_extensions[quarter_key, resource] = [index for index, _ in extensions]
                    m.row([(index, 1) for index, _ in extensions], upper=1)
                allowed = automatic if (eligible or resource == "grid_store" and (grid_ess or self.joint_routes)) else baseline
                # Uncontrollable house demand may exceed permission, but controlled purchases cannot add to it.
                m.row(
                    terms + [(controlled, big_quarter)] + extensions,
                    upper=allowed * 0.25 - prefix + big_quarter,
                )
        self.economic = dict(self.economic)
        self.cash = dict(self.cash)

    def add_causal_purchase_limits(
        self, deficits: list[tuple[int, float]], deficit_slacks: list[int | None],
        total_withdrawal: float, energy_need: float, rounding: float,
    ) -> None:
        """Retain the released required-only direct grid purchase rules for replay."""
        m, c = self.linear, self.snapshot.capabilities
        v = m.variables
        witness = m.variable("causal_witness", len(deficits) + 1, 1, integer=True)
        m.equality([(index, 1) for index in witness], 1)
        big = max(1.0, c.ev_capacity_kwh + total_withdrawal + energy_need)
        m.row([(v["grid_cumulative"][-1], 1), (witness[0], big)], upper=big)
        for j, (k, deficit) in enumerate(deficits):
            shortfall_index = deficit_slacks[j]
            shortfall_terms: list[tuple[int, float]] = (
                [(shortfall_index, 1.0)] if shortfall_index is not None else []
            )
            m.row(
                [(v["grid_cumulative"][-1], 1), (v["non_grid_cumulative"][k], 1), (witness[j + 1], big)]
                + shortfall_terms,
                upper=deficit + big + rounding,
            )
            m.row(
                [(v["non_grid_cumulative"][k], 1), (witness[j + 1], big)] + shortfall_terms,
                upper=deficit + big - TOL - 1e-6,
            )

    def add_optional_peak_limits(self, reference: dict[str, list[float]]) -> None:
        s, m = self.snapshot, self.linear
        p, o = s.policy, s.observation
        zone = ZoneInfo(p.timezone)
        initial_month = s.intervals[0].start.astimezone(zone).strftime("%Y-%m")
        for _, slots in self.quarters.items():
            month = s.intervals[slots[0]].start.astimezone(zone).strftime("%Y-%m")
            baseline = (
                max(p.billing_floor_kw, o.monthly_peak_kw) if month == initial_month else p.billing_floor_kw
            )
            prefix = o.quarter_import_kwh if slots[0] == 0 else 0.0
            ref_energy = (
                sum(
                    sum(reference[name][t] for name in ("grid_ev", "grid_house", "grid_store"))
                    * s.intervals[t].hours
                    for t in slots
                )
                + prefix
            )
            ref_house = sum(reference["grid_house"][t] * s.intervals[t].hours for t in slots) + prefix
            terms = [
                (m.variables[name][t], s.intervals[t].hours)
                for t in slots
                for name in ("grid_ev", "grid_house", "grid_store")
            ]
            m.row(terms, upper=max(baseline * 0.25, ref_energy) - prefix)
            house = [(m.variables["grid_house"][t], s.intervals[t].hours) for t in slots]
            m.row(house, upper=max(baseline * 0.25, ref_house) - prefix)

    def add_rolling_limits(self, reference: dict[str, list[float]], origins: set[int] | None = None) -> None:
        """Constrain joint cash/inventories in every rolling window, rather than reject a good solve afterward."""
        from datetime import timedelta
        from .validation import accounting

        s, m = self.snapshot, self.linear
        p, o, n = s.policy, s.observation, len(s.intervals)
        v = m.variables
        if "rolling_cash_prefix" in v:
            prefix = v["rolling_cash_prefix"]
            averages = {key:v[f"rolling_quarter_{key}"][0] for key in self.quarters}
        else:
            prefix = m.variable("rolling_cash_prefix", n + 1, lower=-INF)
            m.equality([(prefix[0], 1)])
            for t, interval in enumerate(s.intervals):
                m.equality(
                    [
                        (prefix[t + 1], 1),
                        (prefix[t], -1),
                        *[
                            (v[name][t], -interval.hours * p.import_eur_kwh)
                            for name in ("grid_ev", "grid_house", "grid_store")
                        ],
                        (v["export"][t], interval.hours * p.export_eur_kwh),
                    ]
                )
            averages = {}
            for key, slots in self.quarters.items():
                average = m.variable(f"rolling_quarter_{key}", 1)[0]
                averages[key] = average
                terms = [
                    (v[name][t], -s.intervals[t].hours * 4)
                    for t in slots
                    for name in ("grid_ev", "grid_house", "grid_store")
                ]
                m.equality([(average, 1)] + terms, o.quarter_import_kwh * 4 if slots[0] == 0 else 0)
        zone = ZoneInfo(p.timezone)
        initial_month = s.intervals[0].start.astimezone(zone).strftime("%Y-%m")
        for start, interval in enumerate(s.intervals):
            if start in self.rolling_metadata:
                continue
            if origins is not None and start not in origins:
                continue
            end_time = interval.start + timedelta(hours=24)
            end = next((k for k in range(start + 1, n) if s.intervals[k].start >= end_time), n)
            peaks: dict[str, int] = {}
            baseline_sum = 0.0
            metadata: list[tuple[list[int], float]] = []
            for key, all_slots in self.quarters.items():
                if all_slots[-1] < start or all_slots[0] >= end:
                    continue
                slots = [t for t in all_slots if start <= t < end]
                month = s.intervals[slots[0]].start.astimezone(zone).strftime("%Y-%m")
                baseline = (
                    max(p.billing_floor_kw, o.monthly_peak_kw)
                    if month == initial_month
                    else p.billing_floor_kw
                )
                if month not in peaks:
                    peaks[month] = m.variable(f"rolling_peak_{start}_{month}", 1, lower=baseline)[0]
                    baseline_sum += baseline * p.capacity_eur_kw_month
                peak = peaks[month]
                if slots == all_slots:
                    m.row([(averages[key], 1), (peak, -1)], upper=0)
                else:
                    m.row(
                        [
                            (v[name][t], s.intervals[t].hours * 4)
                            for t in slots
                            for name in ("grid_ev", "grid_house", "grid_store")
                        ]
                        + [(peak, -1)],
                        upper=0,
                    )
                metadata.append((slots, baseline))
            terms = [
                (prefix[end], 1),
                (prefix[start], -1),
                (v["ev_energy"][start], p.ev_value_eur_kwh if s.ev_known_at(start) else 0),
                (v["ev_energy"][end], -p.ev_value_eur_kwh if s.ev_known_at(end) else 0),
            ]
            for name in ("ess_solar", "ess_grid"):
                terms += [(v[name][start], p.ess_value_eur_kwh), (v[name][end], -p.ess_value_eur_kwh)]
            terms += [(index, p.capacity_eur_kw_month) for index in peaks.values()]
            m.row(terms, upper=accounting(s, reference, start, end)["comparison_eur"] + baseline_sum + 1e-6)
            self.rolling_metadata[start] = (start, end, metadata)

    def complete_warm(self, initial: list[float] | None) -> list[float] | None:
        if initial is None:
            return None
        values = initial[: len(self.linear.lower)] + [0.0] * max(0, len(self.linear.lower) - len(initial))
        if not self.rolling_metadata:
            return values
        s, v = self.snapshot, self.linear.variables
        p = s.policy
        prefix = v["rolling_cash_prefix"]
        values[prefix[0]] = 0.
        zone = ZoneInfo(p.timezone)
        for t, interval in enumerate(s.intervals):
            imp = sum(values[v[name][t]] for name in ("grid_ev", "grid_house", "grid_store"))
            values[prefix[t + 1]] = values[prefix[t]] + interval.hours * (
                imp * p.import_eur_kwh - values[v["export"][t]] * p.export_eur_kwh
            )
        for key, slots in self.quarters.items():
            values[v[f"rolling_quarter_{key}"][0]] = sum(
                sum(values[v[name][t]] for name in ("grid_ev", "grid_house", "grid_store"))
                * s.intervals[t].hours
                * 4
                for t in slots
            ) + (s.observation.quarter_import_kwh * 4 if slots[0] == 0 else 0)
        for origin, (_, _, metadata) in self.rolling_metadata.items():
            for slots, baseline in metadata:
                month = s.intervals[slots[0]].start.astimezone(zone).strftime("%Y-%m")
                index = v[f"rolling_peak_{origin}_{month}"][0]
                average = sum(
                    sum(values[v[name][t]] for name in ("grid_ev", "grid_house", "grid_store"))
                    * s.intervals[t].hours
                    * 4
                    for t in slots
                )
                if slots[0] == 0:
                    average += s.observation.quarter_import_kwh * 4
                values[index] = max(values[index], baseline, average)
        return values

    def add_execution_limits(self) -> None:
        """Use the shared phase clock in the compatibility search, with a candidate-local ramp repair."""
        s, m, c = self.snapshot, self.linear, self.snapshot.capabilities
        assert s.execution is not None
        v = m.variables
        initial_phase = float(s.execution["initial_phase"] == 3)
        incoming: dict[EVPhaseClock, list[int]] = {initial_ev_phase_clock(s): []}
        loss_columns: list[int] = []
        for t, interval in enumerate(s.intervals):
            setting, change = v["phase_setting"][t], v["phase_change"][t]
            active = [(v["one"][t], 1), (v["three"][t], 1)]
            previous = [(v["phase_setting"][t - 1], 1)] if t else []
            prior = 0. if t else initial_phase
            m.row([(v["three"][t], 1), (setting, -1)], upper=0)
            m.row([(v["one"][t], 1), (setting, 1)], upper=1)
            m.row([(change, 1)] + [(i, -a) for i, a in active], upper=0)
            m.row([(change, 1), (setting, -1)] + previous, lower=-prior)
            m.row([(change, 1), (setting, 1)] + [(i, -a) for i, a in previous], lower=prior)
            m.row([(change, 1), (setting, -1)] + [(i, -a) for i, a in previous], upper=prior)
            m.row([(change, 1), (setting, 1)] + previous, upper=2 - prior)

            modes = [0] + [phase for phase, name in ((1, "one"), (3, "three")) if m.upper[v[name][t]] > 0.]
            if (commitment := s.ev_commitment(t)) is not None:
                kw, phase = commitment
                mode = phase if kw and interval.available else 0
                modes = [p for p in modes if p == mode]
            duration = (interval.end - interval.start).total_seconds()
            successors: dict[EVPhaseClock, list[int]] = defaultdict(list)
            by_mode: dict[int, list[int]] = defaultdict(list)
            waits: dict[int, dict[float, list[int]]] = defaultdict(lambda: defaultdict(list))
            arcs: dict[tuple[EVPhaseClock, int], tuple[int, EVPhaseClock]] = {}
            for clock, entries in incoming.items():
                outgoing = []
                for mode in modes:
                    successor, wait = clock.advance(mode, duration)
                    arc = m.variable("_execution_arc", 1, 1.)[0]
                    arcs[clock, mode] = arc, successor
                    successors[successor].append(arc)
                    by_mode[mode].append(arc)
                    outgoing.append((arc, 1.))
                    if mode:
                        waits[mode][min(1., wait / duration)].append(arc)
                m.equality(outgoing + [(arc, -1.) for arc in entries], 0. if t else 1.)
            for mode, name in ((1, "one"), (3, "three")):
                m.equality([(arc, 1.) for arc in by_mode[mode]] + [(v[name][t], -1.)])
            incoming = successors
            self.execution_arcs.append(arcs)

            power = [(v[name][t], 1.) for name in self.ev_sources]
            wait_flags = []
            for mode, name in ((1, "one"), (3, "three")):
                amps = v[f"amps_{name}"][t]
                groups = waits[mode]
                if not groups:
                    continue
                amp_groups: list[tuple[int, float]] = []
                for lost, group in groups.items():
                    fraction = 1. - lost
                    if len(groups) == 1 and not lost:
                        power.append((amps, -mode * c.voltage / 1000))
                        continue
                    flag = m.variable("_execution_wait", 1, 1.)[0]
                    m.equality([(flag, 1.)] + [(arc, -1.) for arc in group])
                    wait_flags.append((flag, group))
                    part = m.variable("_execution_product", 1, c.maximum_current_a)[0]
                    self.execution_products.append((part, amps, flag))
                    m.row([(part, 1.), (flag, -c.maximum_current_a)], upper=0.)
                    m.row([(part, 1.), (flag, -c.minimum_current_a)], lower=0.)
                    amp_groups.append((part, 1.))
                    power.append((part, -fraction * mode * c.voltage / 1000))
                    if lost:
                        loss_columns.append(part)
                    if 1e-8 < fraction < 1.:
                        limits = [
                            ([(v["grid_ev"][t], 1 / fraction), (v["grid_house"][t], 1),
                              (v["grid_store"][t], 1)], c.grid_connection_kw),
                            ([(v["pv_ev"][t], 1 / fraction), (v["pv_house"][t], 1),
                              (v["pv_store"][t], 1), (v["dc_invert"][t], -c.ac_discharge_efficiency)], interval.pv_ac_kw),
                            *self.ess_instantaneous_limits(t, 1 / fraction),
                        ]
                        for terms, upper in limits:
                            bound = sum(max(0., coefficient) * m.upper[index] for index, coefficient in terms)
                            m.row(terms + [(flag, bound)], upper=upper + bound)
                if amp_groups:
                    m.equality(amp_groups + [(amps, -1.)])
            self.execution_wait_flags.append(wait_flags)
            self.execution_power_rows.append(len(m.row_lower))
            m.equality(power)
        m.execution_check = self.execution_corrections
        for name in ("_execution_arc", "_execution_wait", "_execution_product"):
            m.variables.pop(name, None)
        m.variables["execution_loss"] = loss_columns

    def ess_instantaneous_limits(self, t: int, ev_ratio: float) -> list[tuple[list[tuple[int, float]], float]]:
        v, c = self.linear.variables, self.snapshot.capabilities
        power = ([(v[name][t], ev_ratio) for name in self.ess_ev_sources]
                 + [(v[name][t], 1.) for name in self.ess_other_sources])
        return [
            (power + [(v["dc_invert"][t], c.ac_discharge_efficiency)], c.ac_discharge_kw),
            ([(column, weight / c.ac_discharge_efficiency) for column, weight in power], c.battery_discharge_kw),
        ]

    def execution_corrections(self, values: list[float]) -> tuple[list[int], list[float]]:
        """Candidate-local ramp energy, leaving the released optimization horizon unchanged."""
        v, s = self.linear.variables, self.snapshot
        one = [values[i] for i in v["amps_one"]]
        three = [values[i] for i in v["amps_three"]]
        trace = transition_power(s, one, three, [values[i] for i in v["ev_energy"]])
        # The original sparse equality already removes phase/start forecast waits.
        modes = [3 if b > .5 else 1 if a > .5 else 0 for a, b in zip(one, three)]
        waits = wait_events(s, modes)
        return self.execution_power_rows, [average - (one[t] + 3 * three[t]) * s.capabilities.voltage / 1000
                * delivery_fraction(s, t, waits) for t, (average, _) in enumerate(trace)]

    def reconcile_transition(self, model: highspy.Highs, values: list[float], seconds: float, *, solve: bool = True) -> bool:
        """Reallocate joint flows for the proposed fixed profile inside the same solve budget.

        This certifies the candidate, not global optimality of all possible ramp profiles.
        No nominal instantaneous-reduction candidate can pass acceptance/publication.
        """
        repair_started = monotonic()
        rows, corrections = self.execution_corrections(values)
        v, s = self.linear.variables, self.snapshot
        for name in ("one", "three", "amps_one", "amps_three", "phase_setting", "phase_change"):
            for index in v[name]:
                model.changeColBounds(index, round(values[index]), round(values[index]))
        # The endpoint is the candidate's existing task quantity, not permission
        # to consume extra ramp energy. A final partial interval may stop at it.
        for t in range(len(s.intervals)):
            on = values[v["one"][t]] + values[v["three"][t]] > .5
            next_on = t + 1 < len(s.intervals) and values[v["one"][t + 1]] + values[v["three"][t + 1]] > .5
            if on and not next_on:
                index = v["ev_energy"][t + 1]
                model.changeColBounds(index, values[index], values[index])
        for row, correction in zip(rows, corrections):
            model.changeRowBounds(row, correction, correction)
        trace = transition_power(s, [values[i] for i in v["amps_one"]], [values[i] for i in v["amps_three"]],
                                 [values[i] for i in v["ev_energy"]])
        c = s.capabilities
        segments_by_interval = transition_trace(s, [values[i] for i in v["amps_one"]],
                                               [values[i] for i in v["amps_three"]], [values[i] for i in v["ev_energy"]])
        for t, (average, peak) in enumerate(trace):
            if average <= 1e-8:
                continue
            ratio = peak / average
            limits = [
                ([(v["grid_ev"][t], ratio), (v["grid_house"][t], 1), (v["grid_store"][t], 1)], c.grid_connection_kw),
                ([(v["pv_ev"][t], ratio), (v["pv_house"][t], 1), (v["pv_store"][t], 1),
                  (v["dc_invert"][t], -c.ac_discharge_efficiency)], s.intervals[t].pv_ac_kw),
                *self.ess_instantaneous_limits(t, ratio),
            ]
            for terms, upper in limits:
                model.addRow(-INF, upper, len(terms), np.asarray([i for i, _ in terms], dtype=np.int32),
                             np.asarray([a for _, a in terms]))
            segments = segments_by_interval[t]
            delivered_area = 0.0
            for left, right, power in segments[:-1]:
                delivered_area += (right - left).total_seconds() * power
                elapsed = (right - s.intervals[t].start).total_seconds() / 3600
                ev_hours = delivered_area / average / 3600
                solar = [(v["ess_solar"][t], 1), (v["dc_store"][t], elapsed * c.dc_efficiency),
                         (v["pv_store"][t], elapsed * c.ac_charge_efficiency),
                         (v["solar_dis_house"][t], -elapsed / c.ac_discharge_efficiency),
                         (v["solar_dis_ev"][t], -ev_hours / c.ac_discharge_efficiency)]
                restricted = [(v["ess_grid"][t], 1), (v["grid_store"][t], elapsed * c.ac_charge_efficiency),
                              (v["grid_dis_house"][t], -elapsed / c.ac_discharge_efficiency)]
                if self.joint_routes:
                    solar.append((v["solar_dis_export"][t], -elapsed / c.ac_discharge_efficiency))
                    restricted.extend(((v["grid_dis_export"][t], -elapsed / c.ac_discharge_efficiency),
                                       (v["grid_dis_ev"][t], -ev_hours / c.ac_discharge_efficiency)))
                for terms, lower, upper in ((solar, 0., INF), (restricted, 0., INF),
                        (solar + restricted, 0., c.ess_capacity_kwh - s.ess_stock_origin_kwh)):
                    model.addRow(lower, upper, len(terms), np.asarray([i for i, _ in terms], dtype=np.int32),
                                 np.asarray([a for _, a in terms]))
        if not solve:
            return True
        model.setOptionValue("time_limit", max(.001, seconds - (monotonic() - repair_started)))
        model.run()
        return model.getInfo().primal_solution_status == highspy.SolutionStatus.kSolutionStatusFeasible

    def fixed_transition_values(self) -> list[float] | None:
        """Build a known pinned profile before allocation, so nominal arithmetic cannot reject its ramp."""
        if self.snapshot.execution is None:
            return None
        m, s = self.linear, self.snapshot
        v = m.variables
        wanted = set(v["amps_one"] + v["amps_three"] + v["ev_energy"])
        fixed = {i: m.lower[i] for i in wanted if abs(m.upper[i] - m.lower[i]) < 1e-8}
        for row, (low, high) in enumerate(zip(m.row_lower, m.row_upper)):
            start, end = m.starts[row], m.starts[row + 1]
            if end - start == 1 and abs(high - low) < 1e-8:
                index = m.indices[start]
                if index in wanted:
                    fixed[index] = low / m.values[start]
        if not all(index in fixed for index in v["amps_one"] + v["amps_three"]):
            return None
        values = [0.] * len(m.lower)
        one, three = [fixed[i] for i in v["amps_one"]], [fixed[i] for i in v["amps_three"]]
        for t in range(len(s.intervals)):
            for name, value in (("amps_one", one[t]), ("amps_three", three[t]),
                                ("one", float(one[t] > .5)), ("three", float(three[t] > .5))):
                values[v[name][t]] = value
        stock = s.observation.ev_kwh
        values[v["ev_energy"][0]] = stock
        manual = (s.observation.ev_progress or {}).get("manual") or {}
        manual_ceiling = s.ev_ceiling_kwh if manual.get("enabled") else math.inf
        for t, (average, _) in enumerate(transition_power(s, one, three)):
            stock += average * s.intervals[t].hours * s.capabilities.ev_efficiency - s.intervals[t].withdrawal_kwh
            # A forecast ramp can reach the authorized quantity before the last command ends.
            # Reconciliation locates the actual in-slot cutoff using this capped endpoint.
            stock = min(stock, manual_ceiling)
            values[v["ev_energy"][t + 1]] = stock
        # Preserve explicit matching-quantity rows. Their endpoint may precede
        # trailing OFF intervals; a quantity stop belongs inside the trace.
        for end in range(1, len(s.intervals) + 1):
            on = one[end - 1] + three[end - 1] > .5
            if not on or end < len(s.intervals) and one[end] + three[end] > .5:
                continue
            for k in range(end, len(s.intervals) + 1):
                if k > end and one[k - 1] + three[k - 1] > .5:
                    break
                index = v["ev_energy"][k]
                if index in fixed:
                    target = fixed[index] + sum(i.withdrawal_kwh for i in s.intervals[end:k])
                    difference = target - values[v["ev_energy"][end]]
                    for j in range(end, len(s.intervals) + 1):
                        values[v["ev_energy"][j]] += difference
                    break
        return self.canonical_values(values)

    def canonical_values(self, initial: list[float]) -> list[float]:
        """Tighten unpriced auxiliary indicators without altering any physical decision."""
        values = self.complete_warm(initial)
        assert values is not None
        v, c, o = self.linear.variables, self.snapshot.capabilities, self.snapshot.observation
        previous_on = o.ev_power_kw > 0.1
        previous_power = max(0.0, o.ev_power_kw)
        previous_setting = float((self.snapshot.execution["initial_phase"] if self.snapshot.execution else o.ev_phases) == 3)
        timing = initial_ev_phase_clock(self.snapshot) if self.execution_arcs else None
        for t in range(len(self.snapshot.intervals)):
            on = values[v["one"][t]] + values[v["three"][t]] > 0.5
            power = (values[v["amps_one"][t]] + 3 * values[v["amps_three"][t]]) * c.voltage / 1000
            previously_idle = not previous_on if t else o.ev_power_kw < .1
            values[v["start"][t]] = float(on and previously_idle)
            setting = float(values[v["three"][t]] > 0.5) if on else previous_setting
            values[v["phase_setting"][t]] = setting
            values[v["variation"][t]] = abs(power - previous_power)
            values[v["phase_change"][t]] = abs(setting - previous_setting)
            values[v["phase_restart"][t]] = abs(setting - previous_setting) if on and previous_on else 0.0
            if timing is not None:
                mode = (3 if setting else 1) if on else 0
                arcs = self.execution_arcs[t]
                chosen = arcs.get((timing, mode))
                if chosen is not None:
                    selected, timing = chosen
                    for arc, _ in arcs.values():
                        values[arc] = float(arc == selected)
                    for flag, group in self.execution_wait_flags[t]:
                        values[flag] = float(selected in group)
                else:
                    timing = None  # The proposed warm start violates an existing commitment.
            previous_on, previous_power, previous_setting = on, power, setting
            if "ess_change" in v:
                values[v["ess_change"][t]] = (
                    abs(values[v["battery_charge"][t]] - values[v["battery_charge"][t - 1]]) if t else 0
                )
        for product, amps, flag in self.execution_products:
            values[product] = values[amps] * values[flag]
        for goal in self.snapshot.goals:
            name = f"margin_shortfall_{goal.id}"
            if name in v:
                at = max(
                    self.snapshot.intervals[0].start,
                    goal.deadline - timedelta(minutes=self.snapshot.policy.completion_margin_minutes),
                )
                k = self.snapshot.checkpoint_index(at)
                target = self.service.get(goal.id, goal.target(c, self.snapshot.policy))
                values[v[name][0]] = max(0, target - values[v["ev_energy"][k]])
        s, p = self.snapshot, self.snapshot.policy
        service_deficits = []
        causal_deficits = []
        for goal in s.goals:
            if not s.intervals[0].start <= goal.deadline <= s.intervals[-1].end:
                continue
            k = s.checkpoint_index(goal.deadline)
            if not s.ev_known_at(k):
                continue
            shortfall = values[self.goal_slack[goal.id]] if goal.id in self.goal_slack else 0
            deficit = (
                self.service.get(goal.id, goal.target(c, p))
                + sum(i.withdrawal_kwh for i in s.intervals[:k])
                - o.ev_kwh
                - shortfall
            )
            service_deficits.append(deficit)
            causal_deficits.append(deficit - values[v["non_grid_cumulative"][k]])
        grid_delivered = values[v["grid_cumulative"][-1]]
        delivered = values[v["non_grid_cumulative"][-1]] + grid_delivered
        tolerance = MIP_FEASIBILITY_TOLERANCE
        for name, deficit_values, required_gap, needs_witness in (
            ("causal_witness", causal_deficits, TOL + 1e-6, grid_delivered > tolerance),
            ("service_energy_witness", service_deficits, 0., delivered > tolerance),
        ):
            if name in v:
                choice = 0
                if deficit_values:
                    largest = max(range(len(deficit_values)), key=deficit_values.__getitem__)
                    deficit = deficit_values[largest]
                    # The zero witness removes the rounding allowance. A tied
                    # goal can keep it when the modeled delivery already uses it.
                    if deficit > required_gap or (needs_witness and deficit >= required_gap - tolerance):
                        choice = largest + 1
                for j, index in enumerate(v[name]):
                    values[index] = float(j == choice)
        if "service_energy_maximum" in v:
            values[v["service_energy_maximum"][0]] = max([0.0] + service_deficits)
        rounding = (
            min(c.phases)
            * c.voltage
            / 1000
            * c.ev_efficiency
            * max(i.hours for i in s.intervals)
            * c.minimum_current_a
        )
        for key, slots in self.quarters.items():
            # The purchase rows exclude the measured prefix. The ceiling rows
            # retain it and may use a solver-selected scoped grant.
            grid_connection = c.grid_connection_kw
            for resource in ("grid_ev", "grid_store"):
                sources = (resource, "induced_grid_ev") if self.joint_routes and resource == "grid_ev" else (resource,)
                bought = sum(values[v[name][t]] * s.intervals[t].hours for t in slots for name in sources)
                guard = max(
                    values[v["grid_house"][t]] + grid_connection * (values[v["pv_store_mode"][t]] - 1.)
                    for t in slots
                ) if self.joint_routes and resource == "grid_store" else 0.
                column = v[f"quarter_control_{resource}_{key}"][0]
                control = values[column]
                if bought <= tolerance and guard <= tolerance:
                    values[column] = 0.
                elif bought - control * grid_connection * .25 > tolerance or guard - control * grid_connection > tolerance:
                    values[column] = 1.
            if self.joint_routes or not values[v[f"quarter_control_grid_ev_{key}"][0]]:
                continue
            extensions = self.quarter_extensions.get((key, "grid_ev"), ())
            if any(values[index] > .5 for index in extensions):
                continue
            month = s.intervals[slots[0]].start.astimezone(ZoneInfo(p.timezone)).strftime("%Y-%m")
            baseline = self.linear.lower[self.months[month]]
            total = sum(
                sum(values[v[name][t]] for name in ("grid_ev", "grid_house", "grid_store"))
                * s.intervals[t].hours
                for t in slots
            ) + (o.quarter_import_kwh if slots[0] == 0 else 0)
            if total * 4 <= max(baseline, p.automatic_peak_kw) + tolerance:
                continue
            charged = (
                values[v["non_grid_cumulative"][slots[-1] + 1]] + values[v["grid_cumulative"][slots[-1] + 1]]
            )
            for goal in s.goals:
                name = f"quarter_grant_{key}_{goal.id}"
                if name not in v or v[name][0] not in extensions or total * 4 > (goal.approved_peak_kw or 0.) + tolerance:
                    continue
                k = s.checkpoint_index(goal.deadline)
                deficit = goal.target(c, p) + sum(i.withdrawal_kwh for i in s.intervals[:k]) - o.ev_kwh
                if charged <= deficit + rounding + tolerance:
                    values[v[name][0]] = 1.
                    break
        return values

    def partial_start_from(self, source: JointModel, native: list[float]) -> dict[int, float]:
        """Map shared columns on the same frozen interval, goal and permission context."""
        if self.snapshot is not source.snapshot and self.snapshot.digest != source.snapshot.digest:
            return {}
        hint: dict[int, float] = {}
        for key, source_columns in source.linear.hint_groups.items():
            target_columns = self.linear.hint_groups.get(key)
            if source_columns is not None and target_columns is not None and len(source_columns) == len(target_columns):
                hint.update((target, native[column]) for target, column in zip(target_columns, source_columns))
        return hint

    def warm_from(self, flows: dict[str, list[float]]) -> list[float]:
        """Transfer by contract name; diagnostics can have different auxiliary columns."""
        values = [0.0] * len(self.linear.lower)
        for name, indexes in self.linear.variables.items():
            for index, value in zip(indexes, flows.get(name, [])):
                values[index] = value
        return self.canonical_values(values)

    def add_continuity_limits(self) -> None:
        """Price real selector changes only in operational searches/certificates.

        These auxiliary rows do not restrict any physical schedule. Omitting them
        from the pure economic reference keeps its MIP search free of unpriced state.
        """
        if self.continuity_limits_added:
            return
        self.continuity_limits_added = True
        m, o = self.linear, self.snapshot.observation
        v = m.variables
        for t in range(len(self.snapshot.intervals)):
            setting, change, restart = v["phase_setting"][t], v["phase_change"][t], v["phase_restart"][t]
            active = [(v["one"][t], 1), (v["three"][t], 1)]
            m.row([(v["three"][t], 1), (setting, -1)], upper=0)
            m.row([(v["one"][t], 1), (setting, 1)], upper=1)
            for sign in (-1, 1):
                if t:
                    m.row([(setting, sign), (v["phase_setting"][t - 1], -sign), (change, -1)], upper=0)
                else:
                    phase = self.snapshot.execution["initial_phase"] if self.snapshot.execution else o.ev_phases
                    m.row([(setting, sign), (change, -1)], upper=sign * float(phase == 3))
            if t:
                m.row([(change, 1), (restart, -1)] + active
                      + [(v["one"][t - 1], 1), (v["three"][t - 1], 1)], upper=2)
            else:
                m.row([(change, 1), (restart, -1)] + active, upper=2 - float(o.ev_power_kw > 0.1))

    def continuity_objective(self) -> dict[int, float]:
        """Guide economic searches away from needless charger transitions."""
        return {index: self.operations[index]
                for name in ("start", "phase_change", "phase_restart", "variation")
                for index in self.linear.variables[name]}

    def run(
        self,
        seconds: float,
        objective: dict[int, float] | None = None,
        warm: list[float] | None = None,
        bounds: list[tuple[dict[int, float], float]] | None = None,
        on_candidate: Callable[[list[float]], None] | None = None,
        objective_abs_gap: float | None = None,
        partial_warm: dict[int, float] | None = None,
        capture_seed: bool = False,
    ) -> dict[str, Any]:
        before = monotonic()
        m = self.linear
        if capture_seed and not self.exact_ev:
            raise ValueError("Native seed capture requires the EV command-path model")
        if objective is not None and any(index in objective for index in m.variables["phase_change"]):
            self.add_continuity_limits()
        if objective is self.operations and "ess_change" not in m.variables:
            changes = m.variable("ess_change", len(self.snapshot.intervals), 1)
            modes = m.variables["battery_charge"]
            for t in range(1, len(changes)):
                for sign in (-1, 1):
                    m.row([(modes[t], sign), (modes[t - 1], -sign), (changes[t], -1)], upper=0)
                self.operations[changes[t]] = 2.0
        for terms, upper in bounds or []:
            m.row(list(terms.items()), upper=upper)
        m.cost = [0.0] * len(m.cost)
        for index, value in (objective if objective is not None else self.economic).items():
            m.cost[index] = value
        model = m.solver()
        if objective_abs_gap is not None:
            model.setOptionValue("mip_rel_gap", 0.)
            model.setOptionValue("mip_abs_gap", objective_abs_gap)
        fixed_template = self.fixed_transition_values() if not self.exact_ev else None
        if fixed_template is not None:
            self.reconcile_transition(model, fixed_template, seconds - (monotonic() - before), solve=False)
        if objective is not None and any(index in objective for index in m.variables["start"]):
            model.setOptionValue("mip_heuristic_effort", 0.5)
        if warm:
            warm = self.canonical_values(warm)
            if self.exact_ev:
                integers = np.asarray(m.integer, dtype=np.int32)
                model.setSolution(len(integers), integers, np.rint(np.asarray(warm)[integers]))
            else:
                model.setSolution(len(warm), np.arange(len(warm), dtype=np.int32), np.asarray(warm))
        hint_submission = None
        if partial_warm:
            indexes = np.asarray(list(partial_warm), dtype=np.int32)
            hint_submission = model.setSolution(len(indexes), indexes, np.asarray(list(partial_warm.values())))
        if on_candidate is not None:
            if not self.exact_ev:
                raise ValueError("Native candidate streaming requires the EV command-path model")
            model.cbMipImprovingSolution.subscribe(lambda event: on_candidate(list(event.data_out.mip_solution)))
        model.setOptionValue("time_limit", max(0.001, seconds - (monotonic() - before)))
        native_at = monotonic()
        model.run()
        native_seconds = monotonic() - native_at
        info = model.getInfo()
        status = model.modelStatusToString(model.getModelStatus())
        feasible = info.primal_solution_status == highspy.SolutionStatus.kSolutionStatusFeasible
        result: dict[str, Any] = {
            "status": status,
            "feasible": feasible,
            "seconds": monotonic() - before,
            "native_seconds": native_seconds,
            "columns": model.getNumCol(),
            "rows": model.getNumRow(),
            "integers": len(m.integer),
            "objective": None,
            "bound": None,
            "gap": None,
        }
        if hint_submission is not None:
            result["hint_submission"] = {"columns": len(partial_warm or {}), "api_status": hint_submission.name}
        for key, value in (
            ("objective", info.objective_function_value),
            ("bound", info.mip_dual_bound),
            ("gap", info.mip_gap),
        ):
            if math.isfinite(value):
                result[key] = value
        if fixed_template is not None:
            result.update(raw_search_status=status, repair_status=status, bound=None, gap=None,
                          status="Transition candidate checked" if feasible else "Transition candidate unresolved",
                          transition_scope="fixed integer profile; joint source/stock/peak reallocation")
        if feasible:
            proposed = list(model.getSolution().col_value)
            if self.snapshot.execution is not None and not self.exact_ev and fixed_template is None:
                _, corrections = self.execution_corrections(proposed)
                trace = transition_trace(self.snapshot,
                    [proposed[i] for i in m.variables["amps_one"]], [proposed[i] for i in m.variables["amps_three"]],
                    [proposed[i] for i in m.variables["ev_energy"]])
                if any(abs(x) > 1e-7 for x in corrections) or any(len(segments) > 1 for segments in trace):
                    repair_at = monotonic()
                    remaining = seconds - (repair_at - before)
                    repaired = remaining > .001 and self.reconcile_transition(model, proposed, remaining)
                    result.update(
                        raw_search_status=result["status"],
                        repair_status=model.modelStatusToString(model.getModelStatus()) if remaining > .001
                        else "Skipped: time budget exhausted",
                        repair_seconds=monotonic() - repair_at,
                        bound=None,
                        gap=None,
                        transition_scope="fixed integer profile; joint source/stock/peak reallocation",
                    )
                    if not repaired:
                        return {**result, "feasible": False, "status": "Transition candidate unresolved",
                                "seconds": monotonic() - before}
                    result["status"] = "Transition candidate checked"
            native = list(model.getSolution().col_value)
            values = self.canonical_values(native)
            if capture_seed:
                audit = m.audit_seed(native, values)
                result["seed_matrix_audit"] = audit
                if not audit["native"]["feasible"]:
                    return {**result, "feasible": False, "status": "Native seed failed matrix verification",
                            "seconds": monotonic() - before}
                if not audit["canonical"]["feasible"]:
                    values = native
                result["native_values"] = native
            result["canonical_objective"] = self.value(
                objective if objective is not None else self.economic, values
            )
            result["objective"] = result["canonical_objective"]
            result["seconds"] = monotonic() - before
            result["values"] = values
            result["flows"] = {
                name: [max(0.0, values[index]) for index in indexes]
                for name, indexes in m.variables.items()
                if not name.startswith("quarter_")
            }
        return result

    @staticmethod
    def value(objective: dict[int, float], values: list[float]) -> float:
        return sum(coefficient * values[index] for index, coefficient in objective.items())
