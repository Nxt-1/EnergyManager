"""Synthetic P1 pushes and go-e settings, without live connections."""

from dataclasses import replace
from datetime import timedelta
from time import monotonic

import pytest

from energymanager.adapters import HomeAssistantAdapter
from energymanager.live_peak import DirectPeak, LivePeak, start_fits
from energymanager.measurements import MeasurementOptions
from energymanager.service import Application, QuarterMeterPending
from energymanager.v6.capture import capture
from pg_fixture import open_store
from test_ess_surplus import scenario
from test_first_slice import tiny
from test_goe import ChargerFixture


def meter_fixture(first=-8):
    s = tiny(hours=168)
    boundary = s.observation.at
    inputs = dict(grid_import_kw=(5.8, "kW"), grid_export_kw=(0, "kW"), quarter_import_kwh=(.977, "kW"),
                  monthly_peak_kw=(4.429, "kW"), ess_kw=(0, "kW"), ess_soc=(70, "%"),
                  pv_ac_kw=(0, "kW"), pv_dc_kw=(0, "kW"), ev_kw=(0, "kW"), ev_soc=(70, "%"),
                  ev_phases=(1, None), connected=("on", None))
    ha = HomeAssistantAdapter("http://127.0.0.1:1", {k: "sensor." + k for k in inputs},
                              measurement_options=MeasurementOptions.installation(), phase_entity="sensor.ev_phases")
    ha.subscribed = ha.subscription.ready = True

    def push(seconds, value):
        at = boundary + timedelta(seconds=seconds)
        values = inputs if not ha.subscription.rows else {"quarter_import_kwh": (value, "kW")}
        rows = {ha.entities[k]: dict(entity_id=ha.entities[k], state=str(v), last_updated=at.isoformat(),
                                      state_received_at=at, attributes={"unit_of_measurement": unit})
                for k, (v, unit) in values.items()}
        ha.subscription.rows.update(rows)
        ha.update_inputs(set(rows), at)
        return at

    push(first, .977)
    return s, ha, push


def test_early_p1_reset_keeps_both_quarters_and_worker_evidence(tmp_path):
    s, ha, push = meter_fixture()
    c, boundary = s.capabilities, s.observation.at
    peak = LivePeak(c, s.policy)
    store = open_store(tmp_path / "rollover")
    try:
        app = Application(store, ha=ha, demo=False, snapshot=s)
        app.now = lambda: at
        for seconds, average in [(-6, .006), (-4, .019), (-2, .032)]:
            at = push(seconds, average)
            app.observation = ha.cached_observation(c, at)
            meter = ha.direct_peak(c, at)
            assert app.observation.quarter_import_kwh == meter.prefix_kwh == .977 / 4
            assert meter.next_prefix_kwh == average / 4
            assert meter.prefix_at == boundary - timedelta(seconds=8)
            peak.update_prefix(at, boundary - timedelta(minutes=15), meter.import_kw, meter.prefix_kwh)
            with pytest.raises(QuarterMeterPending):
                app.build_snapshot()

        assert peak.prefix_kwh > .977 / 4
        # With no new push at :00 the last pre-boundary value already belongs to this quarter.
        at = boundary
        assert ha.planning_quarter_pending(c, at, app.observation)
        app.observation = ha.cached_observation(c, at)
        carried = ha.direct_peak(c, at)
        assert carried.prefix_kwh == .032 / 4
        assert carried.next_prefix_kwh == 0
        assert carried.prefix_at == boundary - timedelta(seconds=2)
        assert peak.update_prefix(at, boundary, carried.import_kw, carried.prefix_kwh) == .032 / 4
        request = capture(app.build_snapshot(), "carried", monotonic())
        assert request.start == boundary
        assert request.observation.quarter_import_kwh == .032 / 4
        # The next cumulative figure replaces the carry. Adding it would double-count the overlap.
        push(0, .045)
        app.observation = ha.cached_observation(c, at)
        meter = ha.direct_peak(c, at)
        assert meter.prefix_at == boundary
        assert peak.update_prefix(at, boundary, meter.import_kw, meter.prefix_kwh) == .045 / 4
        frozen = app.build_snapshot()
        assert capture(frozen, "updated", monotonic()).observation.quarter_import_kwh == .045 / 4
        meta = frozen.execution["capture"]
        reset = meta.pop("quarter_reset")
        for invalid in [None, dict(reset, previous_kwh=0), dict(reset, first_at=boundary.isoformat()),
                        dict(reset, first_kwh=.1)]:
            if invalid:
                meta["quarter_reset"] = invalid
            with pytest.raises(ValueError, match="Implausible quarter prefix"):
                capture(frozen, "unwitnessed", monotonic())
        meta["quarter_reset"] = {"first_at": reset["first_at"]}
        with pytest.raises(ValueError, match="Invalid P1 quarter reset"):
            capture(frozen, "incomplete", monotonic())
    finally:
        store.close()


def test_appliance_projection_counts_the_early_reading_once():
    s, ha, push = meter_fixture()
    push(-6, .006)
    at = push(-2, .032)
    boundary = s.observation.at
    end = boundary + timedelta(minutes=15)
    plan = dict(appliance=dict(planned_start=at, accounting_end=end),
                intervals=[dict(start=at, end=boundary), dict(start=boundary, end=end)],
                flows=dict(import_kw=[1., 2.47]))
    o = replace(s.observation, at=at, monthly_peak_kw=2.5)
    assert start_fits(plan, [], at, o, s.policy, s.capabilities.grid_connection_kw)
    assert not start_fits(plan, [], at, o, s.policy, s.capabilities.grid_connection_kw,
                          next_prefix_kwh=ha.next_quarter_import(at))
    plan["flows"]["import_kw"][1] = 2.46
    assert start_fits(plan, [], at, o, s.policy, s.capabilities.grid_connection_kw,
                      next_prefix_kwh=ha.next_quarter_import(at))


@pytest.mark.parametrize("event", ["missing", "disconnect", "invalid", "implausible", "early"])
def test_no_general_time_shift_or_unverified_carry(event):
    s, ha, push = meter_fixture(-60 if event == "early" else -8)
    c = s.capabilities
    if event == "early":
        push(-54, .006)
    elif event != "missing":
        push(-6, .006)
        if event == "disconnect":
            ha.subscription.ready = False
            ha.update_inputs(set(), s.observation.at)
            ha.subscription.ready = True
        if event == "invalid":
            push(-3, "unavailable")
    at = push(0, .9 if event == "implausible" else .045)
    assert ha.direct_peak(c, at).prefix_at is None
    assert ha.planning_quarter_pending(c, at, ha.cached_observation(c, at))
    at = push(1, 0)
    assert not ha.planning_quarter_pending(c, at, ha.cached_observation(c, at))


@pytest.mark.parametrize("measured", [0., -.01, 1.183663, 1.38])
def test_waiting_for_p1_preserves_active_setting_but_cannot_restart(measured):
    control, o, plan = scenario(ev=1.38)
    o = replace(o, ev_power_kw=measured, house_kw=.4, pv_ac_kw=0., monthly_peak_kw=4.429)
    meter = DirectPeak(.131, .01, 4.429, .5, 6., 0., False, prefix_at=o.at, ev_at_meter_kw=1.18)
    state = dict(current_a=6, force=2, acknowledged_phase=1, allowed=True)
    cmd = control.tick(o, o.at, plan, 1, direct=meter, require_direct=True, charger=state)
    assert cmd.current_a == 6 and not cmd.prepare_phase
    assert control.covered(o, o.at, plan, 0, 1.38, [], meter, state)
    starting = dict(state, force=1, allowed=False, pending={"force": {"value": 2, "requested_at": o.at}})
    assert control.covered(o, o.at, plan, 0, 1.38, [], meter, starting)
    assert not control.covered(o, o.at, plan, 0, 1.38, [], meter, dict(state, force=1, allowed=False))
    assert not control.covered(o, o.at, plan, 0, 1.38, [], meter, dict(state, pending={"force": {"value": 1}}))
    assert not control.covered(o, o.at, plan, 0, 1.38, [], meter, dict(state, acknowledged_phase=3))
    assert not control.covered(o, o.at, plan, 0, 1.38, [], meter, dict(state, selector_transitioning=True))
    assert not control.covered(o, o.at, plan, 0, 1.38, [], meter, dict(state, current_a=None))
    assert not control.covered(o, o.at, plan, 0, 1.38, [], meter)


@pytest.mark.parametrize("reported,issued,expected", [(6, None, 6), (9, 6, 6), (6, 7, 7), (9, None, 8)])
def test_meter_wait_uses_the_effective_amp_limit(reported, issued, expected):
    control, o, plan = scenario(ev=1.84)
    o = replace(o, ev_power_kw=1.9, house_kw=.4, pv_ac_kw=0., monthly_peak_kw=4.429)
    meter = DirectPeak(.131, .01, 4.429, .5, 6., 0., False, prefix_at=o.at)
    state = dict(current_a=reported, issued_current_a=issued, force=2, acknowledged_phase=1)
    cmd = control.tick(o, o.at, plan, 1, direct=meter, require_direct=True, charger=state)
    assert cmd.current_a == expected


def test_active_setting_still_has_to_fit_at_rated_power():
    control, o, plan = scenario(ev=1.38)
    o = replace(o, ev_power_kw=1.184, house_kw=.4, pv_ac_kw=0., monthly_peak_kw=4.429)
    meter = DirectPeak(.131, .01, 4.429, .5, 6., 0., False, prefix_at=o.at, ev_at_meter_kw=1.184)
    state = dict(current_a=6, force=2, acknowledged_phase=1)
    for tight in [replace(meter, import_kw=control.c.grid_connection_kw - .1), replace(meter, prefix_kwh=4.429 / 4)]:
        cmd = control.tick(o, o.at, plan, 1, direct=tight, require_direct=True, charger=state)
        assert not cmd.current_a and cmd.required_stop


@pytest.mark.parametrize("phases,draw", [(1, 1.184), (3, 4.015)])
async def test_active_charger_does_not_cycle_during_p1_wait(phases, draw):
    f = ChargerFixture()
    for key, value in dict(force=2, phase=2 if phases == 3 else 1, ev_status=2,
                           charger_status=3, charge_allowed="on").items():
        f.set(key, value)
    f.refresh()
    _, o = await f.tick(phases=phases, power=draw)
    f.calls.clear()
    control, _, plan = scenario(ev=1.38 * phases)
    plan["forecast_at"] = f.at
    plan["intervals"] = [dict(start=f.at, end=f.at + timedelta(minutes=15), house_kw=.2,
                              pv_ac_kw=0., withdrawal_kwh=0.)]
    plan["flows"] = dict(one=[int(phases == 1)], three=[int(phases == 3)], grid_store=[0.],
                         amps_one=[6 if phases == 1 else 0], amps_three=[6 if phases == 3 else 0],
                         ev_energy=[30., 31.], ev_kw=[1.38 * phases], ess_kw=[0.], export_kw=[0.], dc_store=[0.])
    meter = DirectPeak(.131, .01, 4.429, .5, 6., 0., False, prefix_at=f.at, ev_at_meter_kw=draw)
    for _ in range(19):
        state = f.actuator.goe_control.planning_state(f.at, o)
        o = replace(o, at=f.at, house_kw=.2, pv_ac_kw=0., monthly_peak_kw=4.429)
        cmd = control.tick(o, f.at, plan, 1, direct=meter, require_direct=True, charger=state)
        assert (cmd.phases, cmd.current_a) == (phases, 6)
        await f.actuator.apply_ev(cmd, 1, o)
        f.refresh()
    assert not f.calls and not f.incidents
