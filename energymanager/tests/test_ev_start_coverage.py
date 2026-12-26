"""Synthetic quarter boundaries, no HA or real charger commands."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from test_v6_replay import SEC, MIN, START, inputs, idle
from test_goe import ChargerFixture

from energymanager.control import FastControl
from energymanager.domain import Capabilities, Goal, Observation, Policy
from energymanager.live_peak import DirectPeak
from energymanager.v6.assessment import assess
from energymanager.v6.chronology import Order
from energymanager.v6.joint import Joint
from energymanager.v6.linear import Miss
from energymanager.v6.replay import Command, replay
from energymanager.v6.request import Request


def split(width, room, *, following=1.0, complete=True, response=True, progress=None, meter=None):
    at = datetime(2026, 12, 21, 21, 14, 30, tzinfo=UTC)
    prefix = 0.625 - 30 / 3600 - room / 1000
    o = Observation(at, 20, 3, True, 1.0, 0.0, 0.0, quarter_import_kwh=prefix, ev_progress=progress)
    direct = DirectPeak(1.0, prefix, 2.5, 0.0, 3.0, 0.0, response)
    if meter:
        direct = replace(direct, **meter)
    cuts = sorted({0, width, 30, 35, 60, 930 if complete else 60})
    rows = [
        dict(
            start=at + a * SEC,
            end=at + b * SEC,
            house_kw=1.0 if a < 30 else following,
            pv_ac_kw=0.0,
            withdrawal_kwh=0.0,
        )
        for a, b in zip(cuts, cuts[1:])
    ]
    on = [int(a < 60) for a in cuts[:-1]]
    zeros = [0.0] * len(on)
    flows = dict(
        grid_store=zeros,
        ess_kw=zeros,
        export_kw=zeros,
        dc_store=zeros,
        ev_kw=[1.38 if 35 <= a < 60 else 0.0 for a in cuts[:-1]],
        one=on,
        three=zeros,
        amps_one=[6 * a for a in on],
        amps_three=zeros,
        ev_energy=[20.0 if a <= 35 else 20.1 for a in cuts],
    )
    plan = dict(
        intervals=rows,
        flows=flows,
        id="synthetic",
        format=6,
        revision=1,
        execution_id="one",
        execution={"protocol": 4},
        goals=[],
        grants=[],
    )
    control = FastControl(Capabilities(), Policy())
    return control.tick(o, at, plan, 1, direct=direct, require_direct=True)


@pytest.mark.parametrize("grid, battery, ev", [(.773, -.017, -.010873), (.627, -.012, -.01116)])
def test_measured_grid_capacity_does_not_depend_on_reconstructed_house_rounding(grid, battery, ev):
    at = datetime(2026, 12, 24, 9, 52, tzinfo=UTC)
    house = grid + battery - ev
    o = Observation(at, 20, 3, True, house, 0., 0., ev_power_kw=ev, ess_power_kw=battery)
    direct = DirectPeak(grid, .08, 4.429, battery, 3., 0., True)
    row = dict(start=at, end=at + 15 * MIN, house_kw=house, pv_ac_kw=0., withdrawal_kwh=0.)
    plan = dict(id="synthetic", format=6, revision=1, execution_id="one", goals=[], grants=[], intervals=[row],
                flows=dict(grid_store=[0.], ess_kw=[0.], export_kw=[0.], dc_store=[0.], ev_kw=[1.38],
                           one=[1], three=[0], amps_one=[6], amps_three=[0], ev_energy=[20., 20.25]))
    for margin, expected in ((.001, 6), (-.0001, 0)):
        control = FastControl(Capabilities(grid_connection_kw=grid + 1.38 + margin), Policy())
        command = control.tick(o, at, plan, 1, direct=direct, require_direct=True)
        assert command.current_a == expected
        # The final pre-write check must catch a new meter change independently of the sizing tick.
        assert not control.covered(o, at, plan, 0, 1.38, [], replace(direct, import_kw=grid + .002))


@pytest.mark.parametrize("width", [1, 8, 12, 20, 30])
def test_exposure_invariant_across_row_splits(width):
    # 30 s at 1.38 kW needs 11.5 Wh now, then 9 s in the following quarter.
    assert split(width, 3.5).current_a == 0
    assert split(width, 11.49).current_a == 0
    assert split(width, 11.51).current_a == 6
    assert split(width, 12, following=2.5).current_a == 0
    assert split(width, 12, complete=False).current_a == 0
    assert split(width, 12, response=False).current_a == 0


def test_phase_preparation_reports_the_limiting_check():
    at = datetime(2026, 12, 21, 21, 14, 30, tzinfo=UTC)
    for command, detail in [
        (split(8, 12, response=False), "P1 quarter-hour"),
        (split(8, 12, response=False, meter=dict(prefix_at=at)), "P1 confirmation"),
        (split(8, 12, following=2.5), "next quarter-hour"),
        (split(8, 12, complete=False), "full quarter-hour"),
        (split(8, 12, progress=dict(usable=True, valid_until=at+SEC)), "charging time"),
        (split(8, 12, meter=dict(import_kw=40.)), "peak limit"),
        (split(8, 600, meter=dict(import_kw=40.)), "grid connection"),
    ]:
        assert command.prepare_phase and not command.current_a, command
        assert detail in command.reason
    assert split(8, 12).current_a == 6
    idle = dict(usable=True, valid_until=at + MIN, counter_received_at=at - 60 * SEC)
    assert split(8, 12, progress=idle).current_a == 6
    assert split(8, 12, progress=idle, following=2.5).current_a == 0


async def test_confirmed_preparation_explains_wait_even_with_old_current_pending():
    fixture = ChargerFixture()
    control = fixture.actuator.goe_control
    command = replace(split(8, 12, response=False), at=fixture.at)
    observation = Observation(fixture.at, 20, 3, True, 1., 0., 0.)
    control.pending["current"] = (7, fixture.at)
    await control.apply(command, observation)
    view = control.view(fixture.at, observation, command)
    assert control.status == view["blocking_reason"] == command.reason
    assert view["label"] == "Waiting to charge"
    assert not fixture.calls and not fixture.incidents
    control.pending["force"] = (1, fixture.at)
    assert control.view(fixture.at, observation, command)["label"] == "Confirming stop"


def test_p1_and_lost_battery_output_constrain_the_actual_quarter_independently():
    # 12 Wh free covers 30 seconds of 1.38 kW, with just 60 W to spare.
    assert split(8, 12, meter=dict(import_kw=1.059)).current_a == 6
    assert split(8, 12, meter=dict(import_kw=1.061)).current_a == 0
    lag = dict(ess_kw=.4, ev_meter_ready=True)
    assert split(8, 12, response=False, meter=dict(lag, measured_ess_kw=.35)).current_a == 6
    assert split(8, 12, response=False, meter=dict(lag, measured_ess_kw=.33)).current_a == 0
    # Inverter output alone cannot open enough space for a start.
    assert split(8, 11, response=False, meter=dict(lag, measured_ess_kw=1.5)).current_a == 0


async def test_stopped_counter_and_repeated_battery_writes_allow_one_uninterrupted_start():
    # Synthetic December 24 pattern. The old 3p/16A bound exhausted a 1.556 kWh
    # remainder while stopped. ESS changes then interrupted each 1p/11A start.
    f = ChargerFixture()
    f.set("current", 11)
    f.refresh(1)
    control = FastControl(Capabilities(), Policy())
    origin = f.at
    for _ in range(121):
        _, o = await f.tick(amps=0)
        f.refresh(5)
    o = replace(o, ev_progress=dict(usable=True, counter_received_at=origin.isoformat(),
                                    entity_id="sensor.synthetic", counter_kwh=1162.185))
    f.calls.clear()
    plan = dict(id="synthetic", format=6, revision=1, execution_id="one", goals=[], grants=[],
                execution={"protocol": 4}, intervals=[dict(start=f.at, end=f.at+15*MIN, house_kw=.4,
                                                            pv_ac_kw=0., withdrawal_kwh=0.)],
                flows=dict(grid_store=[0.], ess_kw=[0.], export_kw=[0.], dc_store=[0.], ev_kw=[2.53],
                           one=[1], three=[0], amps_one=[11], amps_three=[0], ev_energy=[30., 31.556]))
    for i in range(25):
        state = f.actuator.goe_control.planning_state(f.at, o)
        progress = dict(o.ev_progress, valid_until=(f.at + 30*SEC).isoformat())
        o = replace(o, at=f.at, house_kw=.4, pv_ac_kw=0., ess_power_kw=.3, ev_progress=progress)
        meter = DirectPeak(.1, .02, 4.429, .3, 7., 0., False, unassisted_import_kw=.4 + .01*(i % 3))
        cmd = control.tick(o, f.at, plan, 1, direct=meter, require_direct=True, charger=state)
        assert cmd.current_a == 11 and not cmd.prepare_phase
        await f.actuator.apply_ev(cmd, 1, o)
        f.refresh(1)
    assert [data["option"] for _, _, data in f.calls if "option" in data] == ["2"]
    assert not f.incidents
    for missing in (replace(meter, unassisted_import_kw=None), replace(meter, unassisted_import_kw=17.)):
        assert not control.tick(o, f.at, plan, 1, direct=missing, require_direct=True, charger=state).current_a


def test_only_ev_power_already_in_the_p1_sample_can_be_subtracted():
    o = Observation(START, 20, 3, True, 1., 0., 0., ev_power_kw=2.3)
    direct = DirectPeak(3., .1, 4., 0., 3., 0., True, ev_at_meter_kw=1.38)
    assert direct.non_ev_import(o) == pytest.approx(1.62)
    assert direct.non_ev_import(replace(o, ev_power_kw=0.)) == 3.
    assert replace(direct, ev_at_meter_kw=0.).non_ev_import(o) == 3.


@pytest.mark.parametrize("legacy_bound", [None, 25.82247])
def test_december_26_idle_start_uses_available_total_even_after_hours(legacy_bound):
    from test_first_slice import tiny
    from test_publication_closed_loop import result_for, scheduled_flows

    s = tiny(ev=18.748, automatic_peak_kw=3.5)
    at = s.observation.at
    caps = replace(s.capabilities, ev_capacity_kwh=43.6)
    duration = timedelta(hours=3.052 / (1.38 * caps.ev_efficiency))
    s = replace(s, capabilities=caps, goals=(Goal("ev", "SYNTHETIC", at + 16 * 60 * MIN, 50),),
                intervals=(replace(s.intervals[0], end=at + duration),))
    plan = result_for(s, scheduled_flows(s, [1.38]))
    assert plan["flows"]["ev_energy"][-1] == pytest.approx(21.8)
    progress = dict(usable=True, valid_until=at + 30 * SEC, counter_received_at=at - 316 * MIN,
                    estimated_kwh=18.748, reported_kwh=18.748, counter_kwh=1162.638)
    if legacy_bound is not None:
        progress.update(delivery_bound_kwh=legacy_bound, delivery_bound_at=at)
    o = replace(s.observation, ev_kwh=18.748, ev_power_kw=0., ev_progress=progress)
    control = FastControl(s.capabilities, s.policy)
    stopped = dict(force=1, allowed=False, current_a=6, stopped=True)
    assert control.tick(o, at, plan, 1, charger=stopped).current_a == 6
    for bad in (dict(usable=False), dict(valid_until=at - SEC)):
        invalid = replace(o, ev_progress=dict(progress, **bad))
        assert not control.tick(invalid, at, plan, 1, charger=stopped).current_a


@pytest.mark.parametrize("limit", ["quantity", "stock"])
def test_manual_limit_includes_active_meter_lag_and_future_stop_time(limit):
    from test_ev_live_protection import example

    s, plan = example(1.38)
    at = s.observation.at
    # 31 seconds to stop = 10.695 Wh. Two seconds of unreported draw add 0.69 Wh.
    manual = dict(enabled=True, status="active", goal=dict(deadline=at + 5 * MIN),
                  quantity_kwh=1., delivered_kwh=.989 if limit == "quantity" else 0.,
                  limit_kwh=s.observation.ev_kwh + (.011 if limit == "stock" else 1.))
    progress = dict(usable=True, valid_until=at + 30 * SEC, counter_received_at=at - 2 * SEC, manual=manual)
    o = replace(s.observation, ev_progress=progress, ev_power_kw=1.38)
    active = dict(force=2, allowed=True, allowed_since=at - 20 * SEC, current_a=6)
    control = FastControl(s.capabilities, s.policy)
    held = control.tick(o, at, plan, 1, charger=active)
    assert held.current_a == 0 and "EV energy meter" in held.reason
    caught_up = replace(o, ev_progress=dict(progress, counter_received_at=at))
    assert control.tick(caught_up, at, plan, 1, charger=active).current_a == 6


def test_manual_residual_and_deadline_have_independent_limits():
    at = datetime(2026, 12, 21, 21, 14, 30, tzinfo=UTC)
    manual = dict(
        enabled=True,
        status="active",
        quantity_kwh=0.004,
        delivered_kwh=0.0,
        limit_kwh=20.1,
        goal=dict(deadline=at + MIN),
    )
    progress = dict(usable=True, valid_until=at + MIN, manual=manual)
    assert not split(8, 12, progress=progress).current_a
    assert "charge allowance" in split(8, 12, progress=progress).reason
    manual["quantity_kwh"] = 0.1
    assert split(8, 12, progress=progress).current_a == 6
    manual["goal"]["deadline"] = at + 7 * SEC
    assert not split(8, 12, progress=progress).current_a


@pytest.mark.parametrize("duration", [5, 8, 10, 35])
def test_no_delivery_credit_or_executable_empty_pulse(duration):
    req = Request.capture(
        **inputs(charger=dict(phase=1, stopped_since=datetime(2026, 10, 24, 9, tzinfo=UTC)))
    )
    cmds = (Command("on", req.start, 1, 6), Command("off", req.start + duration * SEC, 0, 0))
    candidate = replace(idle(req), commands=cmds)
    result = replay(req, req, candidate)
    assert all(not x.ev_kw for x in result.segments)
    with pytest.raises(Miss, match="permission|without delivery"):
        assess(req, candidate)
    with pytest.raises(Miss, match="permission|without delivery"):
        Joint(req, order=Order(cmds))


@pytest.mark.parametrize("room,feasible", [(6, True), (4, False)])
def test_mobile_opening_with_two_quarter_exposure(room, feasible):
    from energymanager.v6.planning import Search
    from energymanager.v6.scheduling import steady

    at = START - 40 * SEC
    args = inputs(
        at,
        ev=10,
        house=0,
        prefix=0.625 - 1.38 * room / 3600,
        charger=dict(phase=1, stopped_since=at - SEC, current_a=6),
    )
    args["caps"] = replace(args["caps"], phases=(1,), maximum_current_a=6)
    args["goals"] = (Goal("tight", "SYNTHETIC deadline", at + 640 * SEC, 100 * 10.207 / 60),)
    req = Request.capture(**args)
    trial = Search(req, req.deadline - 1, lambda _: None, lambda _: None)
    for order in steady(req, (), False):
        trial.trial(order, "test")
    assert bool(trial.best) == feasible, trial.misses
    if trial.best:
        start = next(c.at for c in trial.best.candidate.commands if c.amps)
        assert at + 4 * SEC <= start <= at + 5 * SEC


def test_elapsed_permitted_start_and_current_change_do_not_restart_clock():
    args = inputs()
    at = args["start"]
    args["execution"]["charger"] = dict(
        phase=1,
        force=2,
        allowed=True,
        current_a=6,
        start_requested_at=at - 7 * SEC,
        allowed_since=at - 4 * SEC,
    )
    req = Request.capture(**args)
    commands = (Command("adjust", at, 1, 8), Command("off", at + SEC, 0, 0))
    assert assess(req, replace(idle(req), commands=commands)).charged == 0.0
    with pytest.raises(Miss, match="permission"):
        Joint(req, order=Order((commands[0], replace(commands[1], at=at + SEC - timedelta(microseconds=1)))))


@pytest.mark.parametrize("pending,expected", [(None, 5), (2, 3), (6, 5)])
def test_stopped_preparation_overlaps_settling_and_reestimates_overdue_setting(pending, expected):
    from energymanager.v6.replay import _waveform

    state = dict(phase=1, force=1, current_a=6, stopped_since=START - SEC)
    if pending:
        state["pending"] = dict(current=dict(value=8, requested_at=START - pending * SEC))
    req = Request.capture(**inputs(charger=state))
    events = []
    _waveform(req, (Command("on", START, 1, 8), Command("repeat", START + SEC, 1, 8)), events)
    assert [e.at for e in events if e.kind == "start"] == [START + expected * SEC]
    assert [e.at for e in events if e.kind == "delivery_ready"] == [START + (expected + 35) * SEC]


def test_measured_charge_can_close_a_small_ordinary_target_under_spare_capacity():
    from test_ev_live_protection import example

    s, plan = example()
    o = replace(s.observation, ev_kwh=plan["flows"]["ev_energy"][-1] - 0.003, ev_power_kw=2.3)
    active = dict(force=2, allowed=True, allowed_since=o.at - 10 * SEC, current_a=10)
    control = FastControl(s.capabilities, s.policy)
    assert control.tick(o, o.at, plan, 1, charger=active).current_a == 10
    assert not control.tick(replace(o, ev_power_kw=0.0), o.at, plan, 1, charger=dict(force=1)).current_a
