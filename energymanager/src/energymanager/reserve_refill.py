"""ESS reserve priority constraints for the staged joint planner."""

from __future__ import annotations

from time import monotonic
from typing import Any, TYPE_CHECKING

from .domain import instant

if TYPE_CHECKING:
    from .optimization import JointModel


TOL = 1e-6
SCALE = 1000.


def prioritize_refill(model: JointModel, deadline: float, stages: list[dict[str, Any]]) -> str | None:
    """Freeze the earliest feasible recovery prefix before the ordinary objective.

    Every policy solve retains the physical and required-service constraints.
    Keep capacity for solar that can refill within the original deferral window.
    """
    s, m = model.snapshot, model.linear
    active = (s.execution or {}).get("ess_reserve_recovery")
    c = s.capabilities
    deficit = c.ess_automatic_kwh - s.observation.ess_kwh
    if not active or deficit <= TOL:
        return None
    wait_until = instant(active["solar_wait_until"])
    if any(interval.start < wait_until < interval.end for interval in s.intervals):
        return "Reserve solar deadline must be on the frozen decision grid"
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
    if solar_columns and any(s.intervals[t].pv_ac_kw or s.intervals[t].pv_dc_kw for t in solar_slots):
        solar = maximize("reserve_solar_feasibility", solar_columns)
        if solar is None:
            return "Reserve solar feasibility remains unresolved"
        m.row([(column, 1.) for column in solar_columns], lower=max(0., solar - TOL))
        m.row([(grid[t], 1.) for t in solar_slots], upper=max(0., deficit - solar) + TOL)

    recovered = 0.
    for t in range(n):
        reached = maximize(f"reserve_priority:{t}", [filled[t + 1]])
        if reached is None:
            return "Earliest authorized reserve recovery remains unresolved"
        if reached > recovered + TOL:
            m.row([(filled[t + 1], 1.)], lower=max(0., reached - TOL))
            recovered = reached
        if reached >= deficit - TOL:
            break
    return None
