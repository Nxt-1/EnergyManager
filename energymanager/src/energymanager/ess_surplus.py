"""Bound optional AC solar capture independently of scheduled ESS allowances."""

from datetime import datetime, timedelta
from typing import Any

from .domain import Capabilities, Observation, Policy, instant
from .ev_power import exposure_kw
from .live_peak import DirectPeak

# Leave three 10 W setpoint steps exporting to limit reversals near zero.
EXPORT_MARGIN_KW = .03


def surplus_charge_kw(
    c: Capabilities, p: Policy, o: Observation, at: datetime, plan: dict[str, Any],
    position: int, requested_ev_kw: float, charger: dict[str, Any] | None, direct: DirectPeak | None,
) -> float:
    """Return a total charging ceiling from PV alone, never an increment to a grid target."""
    rows, flows = plan["intervals"], plan["flows"]
    energy = flows.get("ess_energy")
    if (o.quality != "measured" or not plan.get("valid") or not plan.get("adopted_at")
            or at < instant(plan["adopted_at"]) or not energy or len(energy) != len(rows) + 1
            or flows["export_kw"][position] > 0):
        return 0.

    measured_ev = max(0., o.ev_power_kw)
    surplus = o.pv_ac_kw - o.house_kw - measured_ev
    stock, dc = o.ess_kwh, o.pv_dc_kw
    if direct:
        if direct.import_kw > 0 or direct.solar_surplus_kw is None:
            return 0.
        surplus = min(surplus, direct.solar_surplus_kw)
        stock = max(stock, direct.ess_kwh)
        dc = max(dc, direct.pv_dc_kw)
    if surplus <= EXPORT_MARGIN_KW:
        return 0.

    # Reserve the larger of measured, requested, in-flight and imminent EV demand.
    response = p.measurement_max_age_seconds + max(1., p.control_period_seconds)
    until = at + timedelta(seconds=response)
    state = charger or {}
    pending = state.get("pending") or {}
    ev = max(measured_ev, requested_ev_kw)
    if state.get("force") == 2 or (pending.get("force") or {}).get("value") == 2:
        amps = max(state.get("current_a") or 0, state.get("issued_current_a") or 0)
        ev = max(ev, amps * (state.get("phase") or o.ev_phases) * c.voltage / 1000)
    task = plan.get("appliance") or {}
    if task.get("planned_start"):
        start = instant(task["planned_start"])
        if start <= until and at < start + timedelta(seconds=response):
            return 0.

    # House already includes running appliances. Reserve imminent increases.
    appliance = rows[position].get("dishwasher_kw", 0.)
    upcoming = appliance

    # Compare against the scheduled stock at this instant, not the beginning
    # of a partially completed interval.
    current = rows[position]
    start, end = instant(current["start"]), instant(current["end"])
    progress = (at - start) / (end - start)
    planned_stock = energy[position] + progress * (energy[position + 1] - energy[position])
    missed_discharge = 0.
    for index in range(position, len(rows)):
        row = rows[index]
        if instant(row["start"]) > until:
            break
        ev = max(ev, exposure_kw(c, flows["ev_kw"][index]))
        upcoming = max(upcoming, row.get("dishwasher_kw", 0.))
        # Do not rely on discharge we could displace during the response.
        if energy[index] > energy[index + 1]:
            left, right = instant(row["start"]), instant(row["end"])
            overlap = min(until, right) - max(at, left)
            missed_discharge += (energy[index] - energy[index + 1]) * (overlap / (right - left))
    surplus -= ev - measured_ev + upcoming - appliance + EXPORT_MARGIN_KW
    if surplus <= 0:
        return 0.

    # Reserve the largest remaining planned stock rise, including direct DC PV.
    # Limit simultaneous AC + DC gain through the measurement/response interval.
    reserved = max(0., max(energy[position + 1:]) - planned_stock + missed_discharge)
    room = max(0., c.ess_capacity_kwh - stock - reserved)
    dc_gain = min(dc, c.dc_charge_kw) * c.dc_efficiency
    battery_kw = min(c.battery_charge_kw, room * 3600 / response) - dc_gain
    return max(0., min(surplus, c.ac_charge_kw, battery_kw / c.ac_charge_efficiency))
