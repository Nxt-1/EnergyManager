"""Synthetic quarter boundaries, no HA or real charger commands."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from test_v6_replay import SEC, MIN, START, inputs, idle

from energymanager.control import FastControl
from energymanager.domain import Capabilities, Goal, Observation, Policy
from energymanager.live_peak import DirectPeak
from energymanager.v6.assessment import assess
from energymanager.v6.chronology import Order
from energymanager.v6.joint import Joint
from energymanager.v6.linear import Miss
from energymanager.v6.replay import Command, replay
from energymanager.v6.request import Request


def split(width, room, *, following=1.0, complete=True, response=True, progress=None):
    at = datetime(2026, 12, 21, 21, 14, 30, tzinfo=UTC)
    prefix = 0.625 - 30 / 3600 - room / 1000
    o = Observation(at, 20, 3, True, 1.0, 0.0, 0.0, quarter_import_kwh=prefix, ev_progress=progress)
    direct = DirectPeak(1.0, prefix, 2.5, 0.0, 3.0, 0.0, response)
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
        goals=[],
        grants=[],
    )
    control = FastControl(Capabilities(), Policy())
    return control.tick(o, at, plan, 1, direct=direct, require_direct=True)


@pytest.mark.parametrize("width", [1, 8, 12, 20, 30])
def test_exposure_invariant_across_row_splits(width):
    # 30 s at 1.38 kW needs 11.5 Wh now, then 9 s in the following quarter.
    assert split(width, 3.5).current_a == 0
    assert split(width, 11.49).current_a == 0
    assert split(width, 11.51).current_a == 6
    assert split(width, 12, following=2.5).current_a == 0
    assert split(width, 12, complete=False).current_a == 0
    assert split(width, 12, response=False).current_a == 0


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
