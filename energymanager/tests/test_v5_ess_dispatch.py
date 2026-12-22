"""Deterministic ESS control with synthetic AC power and direct P1 evidence."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from energymanager.adapters import HomeAssistantAdapter
from energymanager.control import FastControl
from energymanager.ess_reserve import EssReserve
from energymanager.domain import Capabilities, json_data
from energymanager.live_peak import DirectPeak
from energymanager.measurements import MeasurementOptions
from test_first_slice import tiny
from test_publication_closed_loop import result_for, scheduled_flows


def test_idle_and_measured_allowance_across_replan_with_unchanged_power():
    snapshot = tiny(hours=.25, house=1.5, ess=6.)
    c, o = snapshot.capabilities, snapshot.observation
    at = o.at
    control = FastControl(c, snapshot.policy)
    plan = result_for(snapshot, scheduled_flows(snapshot, [0.] * len(snapshot.intervals)))
    assert control.tick(o, at, None, 1).ess_kw == 0.
    assert control.tick(o, at, plan, 1).ess_kw == 0.
    slot = plan["intervals"][0]
    interval_seconds = (snapshot.intervals[0].end - at).total_seconds()
    from energymanager.ess_delivery import windows
    plan["flows"]["ess_kw"][0] = .5
    plan["windows"]=windows(plan["intervals"],plan["flows"])
    assert control.tick(o, at, plan, 2).ess_kw == pytest.approx(1.5)
    measured = replace(o, ess_power_kw=1.5)
    control.tick(measured, at, plan, 2)
    used_seconds = interval_seconds / 3
    spent_at = at + timedelta(seconds=used_seconds)
    assert spent_at.isoformat() < slot["end"]
    assert control.tick(replace(measured, at=spent_at), spent_at, plan, 2).ess_kw == pytest.approx(0.)
    replacement = deepcopy(plan)
    replacement.update(id="synthetic-replan", adopted_at=spent_at.isoformat())
    assert control.tick(replace(measured, at=spent_at), spent_at, replacement, 3).ess_kw == pytest.approx(0.)


def test_recorded_p1_rollover_does_not_spend_ess_reserve_on_a_false_peak():
    # Recorded timestamps and counter totals, with synthetic import power and ESS state.
    quarter = datetime(2026, 12, 1, 23, 30, tzinfo=UTC)  # 00:30 local on 2 December.
    s = tiny()
    c = replace(s.capabilities, ess_automatic_soc_percent=20, ess_lower_soc_percent=5)
    o = replace(s.observation, ess_kwh=.10 * c.ess_capacity_kwh, monthly_peak_kw=3.5, connected=False)
    units = {"grid_import_kw": "kW", "quarter_import_kwh": "kW", "monthly_peak_kw": "kW",
             "ess_kw": "kW", "ess_soc": "%", "pv_dc_kw": "kW"}
    entities = {key: f"sensor.{key}" for key in units}
    ha = HomeAssistantAdapter(
        "http://127.0.0.1/api", entities,
        measurement_options=MeasurementOptions(house_source="separate_grid", quarter_source="fixed_quarter_average"),
    )
    ha.subscription.ready = True
    control = FastControl(c, s.policy)

    def push(key, value, at):
        ha.subscription.rows[entities[key]] = {
            "state": str(value), "attributes": {"unit_of_measurement": units[key]},
            "last_reported": at.isoformat(), "state_received_at": at,
        }

    def tick(seconds, energy, power):
        at = quarter + timedelta(seconds=seconds)
        changed = {entities["grid_import_kw"]}
        push("grid_import_kw", power, at)
        if energy is not None:
            push("quarter_import_kwh", energy * 4, at)
            changed.add(entities["quarter_import_kwh"])
        ha.update_inputs(changed, at)
        direct = ha.direct_peak(c, at)
        assert direct is not None
        command = control.tick(replace(o, at=at, house_kw=power), at, None, 1,
                                  direct=direct, require_direct=True)
        return direct, command

    before = quarter - timedelta(seconds=.963)
    for key, value in {"monthly_peak_kw": 3.5, "ess_kw": 0., "ess_soc": 10., "pv_dc_kw": 0.}.items():
        push(key, value, before)
    old, _ = tick(-.963, .663, .7)
    rollover, _ = tick(.017, .664, .7)
    rollover_estimate = control.estimated_quarter_kwh
    tick(.517, None, .7)
    fallback_estimate = control.estimated_quarter_kwh
    reset, _ = tick(1.230, .00075, .7)
    later, _ = tick(8.036, .0055, .837)
    at_risk, command = tick(868., .20075, 1.53)

    assert command.ess_kw == 0.
    assert not control.peak_evidence["ess_peak_override"]
    assert control.peak_evidence["protection_target_kw"] == 3.5
    assert control.estimated_quarter_kwh == pytest.approx(.0055 + .837 * (868. - 8.036) / 3600)
    assert old.prefix_kwh == pytest.approx(.663)
    assert (rollover.prefix_kwh, rollover.response_confirmed) == (0., False)
    assert rollover_estimate == 0.
    assert fallback_estimate == pytest.approx(.7 * .5 / 3600)
    assert reset.prefix_kwh == pytest.approx(.00075) and reset.response_confirmed
    assert later.prefix_kwh == pytest.approx(.0055)
    assert at_risk.response_confirmed

    # A separate synthetic quarter has a genuine late threat in the same operating state.
    genuine, command = tick(900. + 868., .86547, 1.53)
    assert genuine.response_confirmed
    assert control.peak_evidence["ess_peak_override"]
    assert command.ess_kw > 0.


def test_rejected_cached_p1_total_does_not_become_plausible_with_age():
    at = datetime(2026, 12, 2, 0, 30, 0, 17000, tzinfo=UTC)
    values = {"grid_import_kw": (.7, "kW"), "quarter_import_kwh": (.664, "kWh"), "monthly_peak_kw": (3.5, "kW"),
              "ess_kw": (0., "kW"), "ess_soc": (10., "%"), "pv_dc_kw": (0., "kW")}
    entities = {key: f"sensor.{key}" for key in values}
    ha = HomeAssistantAdapter(
        "http://127.0.0.1/api", entities,
        measurement_options=MeasurementOptions(house_source="separate_grid", quarter_source="energy"),
    )
    ha.subscription.ready = True
    ha.subscription.configure(set(entities.values()))
    initial = {"a": {entities[key]: {"s": str(value), "lu": at.timestamp(), "a": {"unit_of_measurement": unit}}
                     for key, (value, unit) in values.items()}}
    ha.update_inputs(ha.subscription.update(ha.subscription.epoch, initial, at), at)
    # After three minutes the value fits the evaluation time, but the cached reading was impossible when sampled.
    later = at + timedelta(minutes=3)
    direct = ha.direct_peak(Capabilities(), later)
    assert direct is not None and direct.prefix_kwh == 0.

    entity = entities["quarter_import_kwh"]
    metadata = {"c": {entity: {"+": {"lu": later.timestamp(), "a": {"icon": "mdi:flash"}}}}}
    ha.update_inputs(ha.subscription.update(ha.subscription.epoch, metadata, later), later)
    direct = ha.direct_peak(Capabilities(), later)
    assert direct is not None and direct.prefix_kwh == 0.


def test_direct_p1_harmless_spike_and_late_threat_with_or_without_reserve():
    s = tiny(hours=1, house=4.)
    quarter = s.intervals[0].start.replace(minute=0, second=0, microsecond=0)
    c = replace(s.capabilities, ess_automatic_soc_percent=20, ess_lower_soc_percent=5)
    o = replace(s.observation, ess_kwh=c.ess_automatic_kwh, monthly_peak_kw=3.5)
    control = FastControl(c, s.policy)
    at = quarter + timedelta(minutes=1)
    direct = DirectPeak(4., .05, 3.5, 0., o.ess_kwh, 0., True)
    assert control.tick(replace(o, at=at), at, None, 1, direct=direct, require_direct=True).ess_kw == 0.
    at = quarter + timedelta(minutes=14, seconds=40)
    direct = replace(direct, import_kw=6., prefix_kwh=.87)
    result = control.tick(replace(o, at=at), at, None, 1, direct=direct, require_direct=True)
    assert result.ess_kw == c.ac_discharge_kw  # Late, power-limited response.
    no_reserve = FastControl(replace(c, ess_lower_soc_percent=20), s.policy)
    assert no_reserve.tick(replace(o, at=at), at, None, 1, direct=direct, require_direct=True).ess_kw == 0.
    at += timedelta(seconds=1)
    direct = replace(direct, ess_kwh=c.ess_lower_kwh)
    assert control.tick(replace(o, at=at, ess_kwh=c.ess_lower_kwh), at, None, 1,
                        direct=direct, require_direct=True).ess_kw == 0.


def test_a_planned_high_quarter_keeps_its_authorized_target_during_a_p1_spike():
    from energymanager.domain import Goal

    s = tiny(hours=1, house=1.5, automatic_peak_kw=4.)
    s = replace(s, goals=(Goal("required", "SYNTHETIC required work", s.intervals[-1].end, 45.),),
                observation=replace(s.observation, monthly_peak_kw=2.5))
    plan = result_for(s, scheduled_flows(s, [2.3] * len(s.intervals)))
    c = replace(s.capabilities, ess_automatic_soc_percent=20., ess_lower_soc_percent=5.)
    control = FastControl(c, s.policy)
    at = s.observation.at + timedelta(minutes=14)
    o = replace(s.observation, at=at, ess_kwh=c.ess_automatic_kwh, ev_power_kw=2.3)
    plan["grants"]=[dict(members=["ev"],expiry=s.intervals[-1].end.isoformat(),caps=[(s.observation.at.isoformat(),.95)])]
    direct = DirectPeak(3.8, 3.8 * 14 / 60, 2.5, 0., o.ess_kwh, 0., True)
    command = control.tick(o, at, plan, 1, direct=direct, require_direct=True)
    assert command.ess_kw == 0.
    assert control.peak_evidence["protection_target_kw"] == pytest.approx(3.8)

    # A separate controller with no approved peak must not adopt a higher
    # protection target simply because a replacement reflects the load spike.
    unplanned = FastControl(c, s.policy)
    o = replace(o, ev_power_kw=0.)
    threat = replace(direct, import_kw=6., prefix_kwh=.61)
    first = unplanned.tick(o, at, None, 1, direct=threat, require_direct=True)
    assert first.ess_kw > 0.
    same_quarter = unplanned.tick(o, at, plan, 2, direct=threat, require_direct=True)
    assert same_quarter.ess_kw > 0.
    assert unplanned.peak_evidence["protection_target_kw"] == pytest.approx(2.5)


def test_two_kw_per_available_unit_is_a_timing_bound_and_ess_can_bridge_delayed_ev():
    s = tiny(hours=1)
    c = replace(s.capabilities, ess_automatic_soc_percent=20., ess_lower_soc_percent=5.)
    at = s.observation.at + timedelta(minutes=12)
    o = replace(s.observation, at=at, ess_kwh=c.ess_automatic_kwh)
    direct = DirectPeak(2.4, .595, 2.5, 0., o.ess_kwh, 0., True)
    single = FastControl(c, s.policy)
    two = FastControl(c, s.policy)
    assert 2. < single.tick(o, at, None, 1, direct=direct, require_direct=True).ess_kw <= c.ac_discharge_kw
    assert two.tick(o, at, None, 1, direct=replace(direct, available_victron_units=2), require_direct=True).ess_kw == 0.

    at = s.observation.at + timedelta(minutes=14, seconds=50)
    o = replace(o, at=at, ev_power_kw=3.68)
    direct = replace(direct, import_kw=4.5, prefix_kwh=.622)
    delayed = FastControl(c, replace(s.policy, measurement_max_age_seconds=6.))
    bridge = delayed.tick(o, at, None, 1, direct=direct, require_direct=True)
    assert bridge.ev_kw == 0. and bridge.ess_kw > 0.
    at += timedelta(seconds=6)
    o = replace(o, at=at, ev_power_kw=0.)
    direct = replace(direct, import_kw=0., prefix_kwh=.624)
    assert delayed.tick(o, at, None, 1, direct=direct, require_direct=True).ess_kw == 0.


def test_historical_capability_serialization_omits_new_fields_and_config_converts_kwh():
    from energymanager.measurements import installation_configuration

    c = Capabilities(ess_capacity_kwh=14., ess_min_kwh=2.8)
    serialized = json_data(c)
    assert "ess_automatic_soc_percent" not in serialized and "ess_lower_soc_percent" not in serialized
    converted = installation_configuration({"capabilities": serialized})["capabilities"]
    assert "ess_min_kwh" not in converted
    assert converted["ess_automatic_soc_percent"] == converted["ess_lower_soc_percent"] == 20.

def test_recovery_tracks_measured_soc_without_discharge_or_peak_request():
    s = tiny()
    at = s.observation.at
    c = replace(s.capabilities, ess_capacity_kwh=15.36, ess_automatic_soc_percent=20, ess_lower_soc_percent=5)
    control = FastControl(c, s.policy)
    reserve = control.ess_reserve
    low = replace(s.observation, ess_kwh=.17 * c.ess_capacity_kwh)
    control.tick(replace(low, quality="unknown"), at, None, 1)
    control.tick(low, at + timedelta(minutes=1), None, 1)
    assert reserve.used_at is None
    assert control.tick(low, at, None, 1).ess_kw == 0
    assert reserve.snapshot(at, low.ess_kwh, c.ess_automatic_kwh)["measured_deficit_kwh"] == pytest.approx(.4608)


@pytest.mark.parametrize("band", [0, .5, 1, 2])
def test_recovery_boundaries_and_original_clock_survive_restart(band):
    at = tiny().observation.at
    c = Capabilities(ess_capacity_kwh=15.36, ess_automatic_soc_percent=20, ess_lower_soc_percent=5,
                     ess_recovery_hysteresis_pp=band)
    floor = c.ess_automatic_kwh
    threshold = (20 - band) / 100 * c.ess_capacity_kwh
    reserve = EssReserve()
    reserve.observe(at, threshold + .00001, c)
    assert reserve.used_at is None
    reserve.observe(at, threshold, c)
    if band == 0:
        assert reserve.used_at is None
        reserve.observe(at, floor - .00001, c)
    assert reserve.used_at == at
    restored = EssReserve(reserve.used_at)
    later = at + timedelta(hours=4)
    restored.observe(later, threshold - .01, c)
    restored.observe(later, floor - .001, c)
    memo = restored.snapshot(later, floor - .001, floor)
    assert memo["measured_deficit_kwh"] == pytest.approx(.001)
    assert memo["solar_wait_until"] == (at + timedelta(hours=3)).isoformat()
    restored.observe(later, floor, c)
    restored.observe(later, threshold + .00001, c)
    assert restored.used_at is None
