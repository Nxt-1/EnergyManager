"""Synthetic solar changes, accepted schedules and local HA subscription events."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta

import pytest

from energymanager.adapters import HomeAssistantAdapter
from energymanager.control import FastControl
from energymanager.live_peak import DirectPeak
from energymanager.measurements import MeasurementOptions
from test_first_slice import tiny
from test_publication_closed_loop import result_for, scheduled_flows


def scenario(ess=0., export=0., ev=0.):
    s = tiny(hours=.5, house=.8, pv=.6, ess=6.)
    n = len(s.intervals)
    flows = scheduled_flows(s, [ev] * n)
    flows.update(ess_kw=[ess] * n, export_kw=[export] * n, ess_energy=[6.] * (n + 1))
    o = replace(s.observation, pv_ac_kw=1.89, house_kw=1.377, pv_dc_kw=1.628, ess_power_kw=.005)
    return FastControl(s.capabilities, s.policy), o, result_for(s, flows)


@pytest.mark.parametrize("scheduled", [0., .178, -.1])
def test_unexpected_solar_with_idle_supply_or_charge(scheduled):
    ctl, o, plan = scenario(scheduled)
    original = deepcopy(plan)
    cmd = ctl.tick(o, o.at, plan, 1)
    assert cmd.ess_kw == pytest.approx(-.483)
    assert ctl.peak_evidence["ess_surplus_kw"] == pytest.approx(.483 + min(0., scheduled))
    assert not cmd.replan and plan == original
    low = replace(o, at=o.at + timedelta(seconds=1), pv_ac_kw=1.)
    cmd = ctl.tick(low, low.at, plan, 1)
    assert cmd.ess_kw == pytest.approx(.377 if scheduled > 0 else 0.)
    assert "ess_surplus_kw" not in ctl.peak_evidence


def test_surplus_does_not_restore_spent_supply_or_create_grid_permission():
    ctl, o, plan = scenario(.001)
    demand = replace(o, pv_ac_kw=0., house_kw=1., ess_power_kw=1.)
    assert ctl.tick(demand, o.at, plan, 1).ess_kw == 1.
    at = o.at + timedelta(seconds=2)
    assert ctl.tick(replace(o, at=at, ess_power_kw=-.48), at, plan, 1).ess_kw < 0
    at += timedelta(seconds=5)
    assert ctl.tick(replace(demand, at=at), at, plan, 1).ess_kw == 0.
    assert ctl.peak_evidence["ess_allowance_kwh"] == 0.


def test_solar_does_not_stack_with_grid_power_or_renew_a_spent_charge():
    ctl, o, plan = scenario(-.1)
    plan["flows"]["grid_store"] = [.1] * len(plan["intervals"])
    assert ctl.tick(o, o.at, plan, 1).ess_kw == pytest.approx(-.483)
    ctl.tick(replace(o, ess_power_kw=-.48), o.at, plan, 1)
    for seconds in range(10, 391, 10):
        at = o.at + timedelta(seconds=seconds)
        cmd = ctl.tick(replace(o, at=at, ess_power_kw=-.48), at, plan, 1)
    assert ctl.peak_evidence["ess_allowance_kwh"] == 0.
    assert cmd.ess_kw == pytest.approx(-.483)
    assert ctl.tick(replace(o, at=at, pv_ac_kw=.1), at, plan, 1).ess_kw == 0


def test_export_priority_and_independent_authority():
    ctl, o, plan = scenario(.5, .5)
    assert ctl.tick(o, o.at, plan, 1).ess_kw > 0
    ctl, o, plan = scenario(export=.3)
    assert ctl.tick(o, o.at, plan, 1).ess_kw == 0
    ctl, o, plan = scenario()
    assert ctl.tick(o, o.at, None, 1).ess_kw == 0
    assert ctl.tick(o, o.at, dict(plan, valid=False), 1).ess_kw == 0
    assert ctl.tick(o, o.at, dict(plan, adopted_at=o.at + timedelta(seconds=5)), 1).ess_kw == 0
    assert ctl.tick(replace(o, pv_ac_kw=o.house_kw+.02), o.at, plan, 1).ess_kw == 0
    assert ctl.tick(o, o.at, plan, 1, ess_valid=False).ess_kw == 0
    assert ctl.tick(o, o.at, plan, 1, require_direct=True).ess_kw == 0
    assert ctl.tick(replace(o, quality="stale"), o.at, plan, 1).ess_kw == 0
    assert ctl.tick(o, o.at + timedelta(seconds=31), plan, 1).ess_kw == 0
    assert ctl.tick(o, o.at, dict(plan, forecast_at=o.at-timedelta(days=1)), 1).ess_kw == 0
    end = o.at + timedelta(minutes=30)
    assert ctl.tick(replace(o, at=end), end, plan, 1).ess_kw == 0


def test_physical_limits_and_future_stock_maximum():
    ctl, o, plan = scenario()
    bright = replace(o, pv_ac_kw=6.)
    assert ctl.tick(bright, o.at, plan, 1).ess_kw == -ctl.c.ac_charge_kw
    both = replace(bright, pv_dc_kw=6.)
    assert ctl.tick(both, o.at, plan, 1).ess_kw == pytest.approx(-(8.-6.*.98)/.95)
    plan["flows"]["ess_energy"][-2] = ctl.c.ess_capacity_kwh - .2
    assert ctl.tick(replace(o, ess_kwh=6.2), o.at, plan, 1).ess_kw == 0
    plan["flows"]["ess_energy"][-2] = 6.
    assert ctl.tick(replace(o, ess_kwh=ctl.c.ess_capacity_kwh-.001), o.at, plan, 1).ess_kw == 0


def test_priority_for_ev_and_appliance():
    ctl, o, plan = scenario()
    pending = dict(phase=1, current_a=6, pending={"force": {"value": 2}})
    assert ctl.tick(o, o.at, plan, 1, charger=pending).ess_kw == 0
    plan["appliance"] = dict(planned_start=o.at + timedelta(seconds=10))
    assert ctl.tick(o, o.at, plan, 1).ess_kw == 0
    plan["appliance"] = None
    at = o.at + timedelta(seconds=5)
    plan["intervals"][1]["dishwasher_kw"] = 1.
    assert ctl.tick(replace(o, at=at), at, plan, 1).ess_kw == 0
    plan["intervals"][1]["dishwasher_kw"] = 0.
    plan["flows"]["ev_kw"][1] = 2.3
    assert ctl.tick(replace(o, at=at), at, plan, 1).ess_kw == 0
    ctl, o, plan = scenario(ev=1.38)
    cmd = ctl.tick(replace(o, pv_ac_kw=3.), o.at, plan, 1)
    assert cmd.current_a == 6 and cmd.ess_kw == pytest.approx(-.213)


@pytest.mark.parametrize("reported, issued, expected", [(6, 6, -1.213), (16, 6, 0.), (6, 16, 0.)])
def test_ev_reservation_covers_both_issued_and_reported_limits(reported, issued, expected):
    ctl, o, plan = scenario()
    state = dict(phase=1, force=2, current_a=reported, issued_current_a=issued)
    command = ctl.tick(replace(o, pv_ac_kw=4.), o.at, plan, 1, charger=state)
    assert command.ess_kw == pytest.approx(expected)


def test_peak_protection_and_no_unconfirmed_charge():
    ctl, o, plan = scenario()
    direct = DirectPeak(0., 0., 2.5, 0., 6., 1.628, True)
    assert ctl.tick(o, o.at, plan, 1, direct=direct).ess_kw == 0
    direct = replace(direct, solar_surplus_kw=.513)
    assert ctl.tick(o, o.at, plan, 1, direct=direct).ess_kw < 0
    assert ctl.tick(o, o.at, plan, 1, direct=replace(direct, import_kw=.1)).ess_kw == 0
    at = o.at + timedelta(minutes=14, seconds=59)
    threat = replace(direct, prefix_kwh=.625, import_kw=2.)
    assert ctl.tick(replace(o, at=at), at, plan, 1, direct=threat).ess_kw > 0
    assert ctl.peak_evidence["ess_peak_override"]


def meter_control(ctl, o, plan, values):
    entities = {key: "sensor."+key for key in values}
    ha = HomeAssistantAdapter("http://127.0.0.1/api", entities,
                              measurement_options=MeasurementOptions(house_source="separate_grid"))
    ha.subscription.ready = True

    def tick(seconds, **changes):
        at = o.at + timedelta(seconds=seconds)
        for key, value in changes.items():
            unit = {"quarter_import_kwh": "kWh", "ess_soc": "%"}.get(key, "kW")
            ha.subscription.rows[entities[key]] = dict(state=str(value), attributes={"unit_of_measurement": unit},
                                                        last_reported=at.isoformat(), state_received_at=at)
        ha.update_inputs({entities[k] for k in changes}, at)
        sample = replace(o, at=at, house_kw=ha.inputs.house_power(at), ev_power_kw=ha.inputs.number("ev_kw", at),
                         ess_kwh=ha.inputs.number("ess_soc", at) * ctl.c.ess_capacity_kwh / 100,
                         ess_power_kw=ha.inputs.number("ess_kw", at), pv_ac_kw=ha.inputs.number("pv_ac_kw", at))
        return ctl.tick(sample, at, plan, 1, direct=ha.direct_peak(ctl.c, at), require_direct=True).ess_kw

    return ha, tick


def test_one_import_sample_cannot_raise_supply_repeatedly():
    # December 27 readings, replayed with a synthetic supply plan and compressed time.
    ctl, o, plan = scenario(ess=.89)
    values = dict(grid_import_kw=.131, grid_export_kw=0., ess_kw=.374, ess_soc=43.,
                  pv_ac_kw=1.467, pv_dc_kw=1.565, ev_kw=1.188, quarter_import_kwh=0., monthly_peak_kw=4.429)
    ha, tick = meter_control(ctl, o, plan, values)
    assert tick(0, **values) == pytest.approx(.505)
    assert tick(5, ess_kw=.455) == pytest.approx(.505)
    # Attributes, the quarter counter, EV stop and inverter response are not new grid power samples.
    ha.update_inputs({ha.entities["grid_import_kw"]}, o.at + timedelta(seconds=6))
    assert tick(10, ess_kw=.755, quarter_import_kwh=.0015, ev_kw=0.) == pytest.approx(.505)
    assert tick(35, ess_kw=1.401) == pytest.approx(.505)
    assert tick(60, ess_kw=1.777) == pytest.approx(.505)
    assert not ctl.peak_evidence["ess_peak_override"]
    assert ctl.ess_delivery.power_kw == pytest.approx(1.777)
    assert tick(61, grid_import_kw=0., grid_export_kw=2.673) <= 0.


def test_supply_follows_new_grid_samples_in_both_directions():
    ctl, o, plan = scenario(ess=1.)
    values = dict(grid_import_kw=.3, grid_export_kw=0., ess_kw=.4, ess_soc=43.,
                  pv_ac_kw=1., pv_dc_kw=0., ev_kw=0., quarter_import_kwh=0., monthly_peak_kw=4.)
    _, tick = meter_control(ctl, o, plan, values)
    assert tick(0, **values) == pytest.approx(.7)
    assert tick(1, ess_kw=.2) == pytest.approx(.7)
    assert tick(2, grid_import_kw=.4) == pytest.approx(.6)
    assert tick(3, ess_kw=.6, grid_import_kw=0.) == pytest.approx(.6)
    assert tick(4, grid_export_kw=.2) == pytest.approx(.4)
    assert tick(5, ess_kw=.4) == pytest.approx(.4)
    assert tick(6, grid_export_kw=.1) == pytest.approx(.3)
    assert tick(7, grid_export_kw=0., grid_import_kw=.5, ess_kw=-.2) == pytest.approx(.3)
    assert tick(8, ess_kw=.3) == pytest.approx(.3)
    assert tick(9, ess_soc=1.) == 0.


def test_meter_pair_recovery_and_independent_peak_override():
    ctl, o, plan = scenario()
    values = dict(grid_import_kw=.5, grid_export_kw=0., ess_kw=.2, ess_soc=43.,
                  pv_ac_kw=0., pv_dc_kw=0., ev_kw=0., quarter_import_kwh=0., monthly_peak_kw=3.)
    ha, tick = meter_control(ctl, o, plan, values)
    assert tick(0, **values) == 0.  # No planned supply.
    with pytest.raises(ValueError, match="unavailable"):
        tick(1, grid_import_kw=.9, ess_kw="unavailable")
    assert ha.direct_peak(ctl.c, o.at + timedelta(seconds=1)) is None
    assert tick(2, ess_kw=.1) == 0.
    assert tick(3, ess_kw=.3) == 0.
    assert ha.direct_peak(ctl.c, o.at + timedelta(seconds=3)).net_demand_at_meter_kw == pytest.approx(1.)
    ha.subscription.ready = False
    ha.update_inputs(set(), o.at + timedelta(seconds=4))
    assert ha.net_demand_at_meter_kw is None
    ha.subscription.ready = True
    assert tick(5, **values) == 0.
    # Even without a new power sample, the quarter total can require immediate intervention.
    assert tick(895, quarter_import_kwh=.75) > 0.
    assert ctl.peak_evidence["ess_peak_override"]


def test_peak_protection_stops_when_export_covers_battery_output():
    ctl, o, _ = scenario()
    # 5 Wh left in this quarter. Only the export channel changes as the load drops.
    values = dict(grid_import_kw=0., grid_export_kw=0., ess_kw=2., ess_soc=43.,
                  pv_ac_kw=.5, pv_dc_kw=0., ev_kw=0., quarter_import_kwh=.745, monthly_peak_kw=3.)
    ha, tick = meter_control(ctl, o, None, values)
    assert tick(838, **values) > 0.
    assert tick(839, grid_export_kw=.5) > 0.  # Still supporting 1.5 kW of demand.
    assert tick(840, grid_export_kw=2.2) == 0.
    assert not ctl.peak_evidence["ess_peak_override"]
    assert ha.direct_peak(ctl.c, o.at + timedelta(seconds=840)).non_ev_import(o) == 0.
    assert tick(841, grid_export_kw=2.) == 0.


def test_export_and_inverter_events_cannot_multiply_the_same_surplus():
    ctl, o, plan = scenario()
    values = dict(grid_import_kw=0., grid_export_kw=.518, ess_kw=.005, ess_soc=43.,
                  pv_ac_kw=1.89, pv_dc_kw=1.628, ev_kw=0., quarter_import_kwh=0., monthly_peak_kw=3.)
    ha, tick = meter_control(ctl, o, plan, values)
    assert tick(0, **values) == pytest.approx(-.483)
    assert tick(1, ess_kw=-.48) == pytest.approx(-.483)
    assert tick(2, grid_export_kw=.033) == pytest.approx(-.483)
    assert tick(3, pv_ac_kw=1.7) == pytest.approx(-.293)
    assert tick(4, ev_kw=.5) == 0

    # Charge reduction before EV draw. Import stays at zero throughout.
    sent = o.at + timedelta(seconds=4)
    tick(5, ess_kw=0.)
    assert not ha.direct_peak(ctl.c, sent+timedelta(seconds=1), sent).ev_support_confirmed
    tick(6, grid_export_kw=0.)
    assert not ha.direct_peak(ctl.c, sent+timedelta(seconds=2), sent).ev_support_confirmed
    tick(7, grid_export_kw=.1)
    direct = ha.direct_peak(ctl.c, sent+timedelta(seconds=3), sent)
    assert direct.ev_support_confirmed and direct.import_kw == 0
    assert direct.non_ev_import(o) == 0
    assert tick(8, grid_import_kw=.1, grid_export_kw=0.) == 0
    assert tick(9, grid_import_kw=0., ev_kw=0., ess_kw=.6, grid_export_kw=.6) == 0
