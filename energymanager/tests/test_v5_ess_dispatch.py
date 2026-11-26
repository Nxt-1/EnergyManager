"""Deterministic ESS control with synthetic AC power and direct P1 evidence."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta

import pytest

from energymanager.control import FastControl
from energymanager.ess_reserve import EssReserve
from energymanager.domain import Capabilities, Snapshot, json_data
from energymanager.live_peak import DirectPeak
from energymanager.optimization import JointModel
from energymanager.validation import validate
from test_first_slice import tiny
from test_publication_closed_loop import result_for, scheduled_flows


def test_measured_stock_below_automatic_and_true_limits_is_a_valid_initial_state():
    snapshot = tiny(hours=.25)
    c = replace(snapshot.capabilities, ess_automatic_soc_percent=20, ess_lower_soc_percent=5)
    for percent in (0., 3., 10., 20.):
        low = replace(snapshot, capabilities=c, observation=replace(
            snapshot.observation, ess_kwh=percent / 100 * c.ess_capacity_kwh, ess_grid_kwh=0.))
        restored = Snapshot.from_dict(json_data(low))
        assert restored.digest == low.digest and restored.observation.ess_kwh == low.observation.ess_kwh
        result = JointModel(low).run(3.)
        assert result["feasible"]
        assert validate(low, result["flows"]) == []
        assert sum(result["flows"]["solar_dis_house"]) == 0.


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
    plan["flows"]["solar_dis_house"][0] = .5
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

def test_reserve_recovery_window_uses_first_measured_discharge_after_peak_request():
    at = tiny(hours=.25).observation.at
    reserve = EssReserve()
    reserve.observe(at, 2.6, 2.8, .4)
    assert reserve.snapshot(at, 2.6, 2.8) is None
    reserve.requested(at, 15.)
    reserve.observe(at, 2.6, 2.8, 0.)
    assert reserve.snapshot(at, 2.6, 2.8) is None
    response = at + timedelta(seconds=8)
    reserve.observe(response, 2.55, 2.8, .4)
    memo = reserve.snapshot(response, 2.55, 2.8)
    assert memo["used_at"] == response.isoformat()
    assert memo["measured_deficit_kwh"] == pytest.approx(.25)
    restored = EssReserve(response)
    later = at + timedelta(hours=1)
    restored.requested(later, 15.)
    restored.observe(later, 2.4, 2.8, .7)
    assert restored.snapshot(later, 2.4, 2.8)["solar_wait_until"] == (response + timedelta(hours=3)).isoformat()
    restored.observe(later, 2.8, 2.8, 0.)
    assert restored.snapshot(later, 2.8, 2.8) is None
