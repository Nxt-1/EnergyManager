"""ESS reserve priority constraints for the staged joint planner."""

from __future__ import annotations

from dataclasses import replace
from time import monotonic
from typing import Any

from .domain import instant
from .ev_path import continued_service_path
from .optimization import JointModel
from .required_work import required_envelope
from .validation import validate


TOL = 1e-6
SCALE = 1000.


def prioritize_refill(
    model: JointModel, deadline: float, stages: list[dict[str, Any]], *, seed_seconds: float,
) -> tuple[str | None, tuple[JointModel, dict[str, Any]] | None]:
    """Freeze the earliest feasible recovery prefix before the ordinary objective.

    Every policy solve retains the physical and required-service constraints.
    Keep capacity for solar that can refill within the original deferral window.
    """
    s, m = model.snapshot, model.linear
    active = (s.execution or {}).get("ess_reserve_recovery")
    c = s.capabilities
    deficit = c.ess_automatic_kwh - s.observation.ess_kwh
    if not active or deficit <= TOL:
        return None, None
    wait_until = instant(active["solar_wait_until"])
    if any(interval.start < wait_until < interval.end for interval in s.intervals):
        return "Reserve solar deadline must be on the frozen decision grid", None
    filled, pv, grid = add_refill_constraints(model, deficit)

    def maximize(name: str, columns: list[int]) -> float | None:
        remaining = deadline - monotonic() - .25
        if remaining <= .1:
            return None
        result = model.run(remaining * .8, objective={column: -SCALE for column in columns},
                           objective_abs_gap=SCALE * TOL)
        stages.append({"name": name, **{key: value for key, value in result.items() if key not in ("flows", "values")}})
        if result["status"] != "Optimal" or not result["feasible"]:
            return None
        return min(deficit, max(0., sum(result["values"][column] for column in columns)))

    solar_slots = [t for t, interval in enumerate(s.intervals) if interval.end <= wait_until]
    solar_columns = [pv[t] for t in solar_slots]
    if any(s.intervals[t].pv_ac_kw or s.intervals[t].pv_dc_kw for t in solar_slots):
        solar = maximize("reserve_solar_feasibility", solar_columns)
        if solar is None:
            return "Reserve solar feasibility remains unresolved", None
        m.row([(column, 1.) for column in solar_columns], lower=max(0., solar - TOL))
        m.row([(grid[t], 1.) for t in solar_slots], upper=max(0., deficit - solar) + TOL)
    elif seed_seconds > .1:
        seed = prove_grid_refill(model, deficit, monotonic() + seed_seconds, stages)
        if seed:
            return None, seed

    recovered = 0.
    for t, column in enumerate(filled[1:]):
        reached = maximize(f"reserve_priority:{t}", [column])
        if reached is None:
            return "Earliest authorized reserve recovery remains unresolved", None
        if reached > recovered + TOL:
            m.row([(column, 1.)], lower=max(0., reached - TOL))
            recovered = reached
        if reached >= deficit - TOL:
            break
    return None, None


def add_refill_constraints(model: JointModel, deficit: float) -> tuple[list[int], list[int], list[int]]:
    s, m = model.snapshot, model.linear
    c = s.capabilities
    n = len(s.intervals)
    v = m.variables
    filled = m.variable("reserve_filled", n + 1, deficit)
    pv = m.variable("reserve_refill_pv", n, deficit)
    grid = m.variable("reserve_refill_grid", n, deficit)
    capped = m.variable("reserve_full", n, 1., integer=True)
    induced = m.variable("reserve_induced_grid", n, c.ac_charge_kw)
    source = m.variable("reserve_induced_source", n, 1., integer=True)
    m.equality([(filled[0], 1.)])
    stock_span = c.ess_capacity_kwh - s.ess_stock_origin_kwh
    for t, interval in enumerate(s.intervals):
        stock = [(v["ess_solar"][t + 1], -1.), (v["ess_grid"][t + 1], -1.)]
        m.row([(filled[t + 1], 1.), *stock], upper=0.)
        m.row([(filled[t + 1], 1.), (capped[t], stock_span), *stock], lower=0.)
        m.row([(filled[t + 1], 1.), (capped[t], -deficit)], lower=0.)
        m.equality([(filled[t + 1], 1.), (filled[t], -1.), (pv[t], -1.), (grid[t], -1.)])
        dt = interval.hours
        dc_factor, ac_factor = dt * c.dc_efficiency, dt * c.ac_charge_efficiency
        pv_store, grid_house = v["pv_store"][t], v["grid_house"][t]
        m.row([(induced[t], 1.), (pv_store, -1.)], upper=0.)
        m.row([(induced[t], 1.), (grid_house, -1.)], upper=0.)
        m.row([(induced[t], 1.), (pv_store, -1.), (source[t], c.ac_charge_kw)], lower=0.)
        m.row([(induced[t], 1.), (grid_house, -1.), (source[t], -c.grid_connection_kw)],
              lower=-c.grid_connection_kw)
        m.row([(pv[t], 1.), (pv_store, -ac_factor), (induced[t], ac_factor),
               (v["dc_store"][t], -dc_factor)], upper=0.)
        m.row([(grid[t], 1.), (v["grid_store"][t], -ac_factor), (induced[t], -ac_factor)], upper=0.)

    return filled, pv, grid


def grid_refill_upper_bounds(model: JointModel, deficit: float, idle_kw: float) -> list[float]:
    """Bound each refill endpoint through the first possible full recovery."""
    s = model.snapshot
    c, p, o = s.capabilities, s.policy, s.observation
    bounds: list[float] = []
    quarter_kwh = max(p.billing_floor_kw, p.automatic_peak_kw, o.monthly_peak_kw) * .25
    charge_kw = min(c.ac_charge_kw * c.ac_charge_efficiency, c.battery_charge_kw)
    for quarter, slots in model.quarters.items():
        intervals = [s.intervals[t] for t in slots]
        if (any(i.pv_ac_kw or i.pv_dc_kw for i in intervals)
                or model.quarter_extensions.get((quarter, "grid_store"))):
            return []
        house_kwh = sum((i.house_kw + idle_kw) * i.hours for i in intervals)
        measured_kwh = o.quarter_import_kwh if not bounds else 0.
        # Until recovery, discharging cannot draw stock below the refill endpoint.
        # Later discharge in this PV-free quarter can only spend later grid charge.
        room = max(0., quarter_kwh - measured_kwh - house_kwh) * c.ac_charge_efficiency
        prior = bounds[-1] if bounds else 0.
        elapsed = 0.
        for interval in intervals:
            elapsed += interval.hours
            bounds.append(min(deficit, prior + min(room, charge_kw * elapsed)))
            if bounds[-1] >= deficit:
                return bounds
    return []


def prove_grid_refill(
    model: JointModel, deficit: float, cutoff: float, stages: list[dict[str, Any]],
) -> tuple[JointModel, dict[str, Any]] | None:
    s = model.snapshot
    if s.appliance and s.appliance.get("points"):
        return None
    idle_kw = s.appliance["idle_w"] / 1000 if s.appliance else 0.
    prefix = grid_refill_upper_bounds(model, deficit, idle_kw)
    if not prefix:
        return None
    # Reserve the prefix for the ESS when proposing EV commands. The seed then
    # checks those commands on the original grid with every required goal intact.
    if required_envelope(s, s.observation.ev_kwh):
        commands = continued_service_path(replace(s, intervals=tuple(
            replace(interval, available=interval.available and t >= len(prefix), house_kw=interval.house_kw + idle_kw)
            for t, interval in enumerate(s.intervals)
        )))
    else:
        commands = [(0, 0)] * len(s.intervals)
    if commands is None or monotonic() >= cutoff:
        return None
    try:
        seed = JointModel(s, optional=True, joint_routes=True, exact_ev_deadline=cutoff, ev_commands=commands)
    except TimeoutError:
        return None
    filled, _, _ = add_refill_constraints(seed, deficit)
    m = seed.linear
    for column, bound in zip(filled[1:], prefix):
        m.lower[column] = bound
    for route in ("pv_store", "dc_store", *seed.ess_ev_sources, *seed.ess_other_sources):
        for column in m.variables[route]:
            m.upper[column] = 0.
    for column in m.variables["grid_store"][len(prefix):]:
        m.upper[column] = 0.

    remaining = cutoff - monotonic()
    if remaining <= .1:
        return None
    result = seed.run(remaining, objective={}, capture_seed=True)
    stages.append({"name": "reserve_grid_prefix_seed", **{key: value for key, value in result.items()
                   if key not in ("flows", "values", "native_values")}})
    if (not result["feasible"] or monotonic() >= cutoff
            or validate(s, result["flows"], joint_routes=True, exact_ev=True) or monotonic() >= cutoff):
        return None
    for column, bound in zip(model.linear.variables["reserve_filled"][1:], prefix):
        model.linear.lower[column] = max(0., bound - TOL)
    return seed, result
