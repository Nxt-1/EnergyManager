"""Deterministic local EV/ESS response and P1 fixtures, never installation evidence."""

from dataclasses import replace
from datetime import timedelta

import pytest

from energymanager.control import FastControl
from energymanager.domain import Goal
from test_first_slice import tiny
from test_publication_closed_loop import result_for, scheduled_flows


def example(power=2.3, house=.5):
    s = tiny(hours=1, house=house, automatic_peak_kw=3.5)
    s = replace(s, observation=replace(s.observation, monthly_peak_kw=3.5),
                goals=(Goal("goal", "SYNTHETIC target", s.intervals[-1].end, 48),))
    return s, result_for(s, scheduled_flows(s, [power] * len(s.intervals)))


def test_soc_lead_does_not_stop_active_task_and_later_goal_does_not_extend_it():
    s, plan = example()
    control = FastControl(s.capabilities, s.policy)
    # A one-point SoC jump puts the meter ahead of this slot, below this task's endpoint.
    o = replace(s.observation, ev_kwh=24.6, ev_power_kw=2.3)
    assert o.ev_kwh > plan["flows"]["ev_energy"][1]
    command = control.tick(o, o.at, plan, 1)
    assert command.current_a == 10
    task_target = plan["flows"]["ev_energy"][-1]
    plan["goals"][0]["target_kwh"] = 60  # Later/unrelated demand cannot extend the accepted session.
    done = control.tick(replace(o, at=o.at + timedelta(seconds=1), ev_kwh=task_target),
                        o.at + timedelta(seconds=1), plan, 1)
    assert done.current_a == 0 and "target reached" in done.reason
    revoked = control.tick(o, o.at + timedelta(seconds=2), plan, 1, ev_valid=False)
    assert revoked.current_a == 0


def test_live_source_loss_and_unknown_state_remain_authoritative():
    s, plan = example()
    plan["flows"]["ev_import_kw"] = [0.0] * len(s.intervals)
    control = FastControl(s.capabilities, s.policy)
    o = replace(s.observation, pv_ac_kw=4)
    assert control.tick(o, o.at, plan, 1).current_a > 0
    later=o.at+timedelta(minutes=14)
    assert control.tick(replace(o,at=later,pv_ac_kw=0,quarter_import_kwh=.92,ess_kwh=0), later, plan, 1).current_a == 0
    assert control.tick(replace(o, ev_state_known=False), o.at, plan, 1).current_a == 0


@pytest.mark.parametrize("latency,meter_delay", [(0, 0), (3, 5), (12, 10)])
def test_exact_quarter_with_sustained_load_and_delayed_fake_reduction(latency, meter_delay):
    s, plan = example(house=.4)
    control = FastControl(s.capabilities, s.policy)
    energy = [0.0]
    actual_ev = 0.0
    requested_ev = None
    pending = []
    for second in range(900):
        at = s.observation.at + timedelta(seconds=second)
        while pending and pending[0][0] <= second:
            actual_ev = pending.pop(0)[1]
        house = .4 if second < 120 else 3.5
        o = replace(s.observation, at=at, house_kw=house, ev_power_kw=actual_ev,
                    quarter_import_kwh=energy[max(0, second - meter_delay)])
        command = control.tick(o, at, plan, 1)
        if command.ev_kw != requested_ev:
            pending.append((second + latency, command.ev_kw))
            requested_ev = command.ev_kw
        if latency == 0:
            actual_ev = command.ev_kw
        energy.append(energy[-1] + (house + actual_ev) / 3600)
    assert energy[-1] * 4 <= 3.5 + 1e-6
    assert requested_ev == 0


def test_current_quarter_can_use_a_later_peak_reserve_after_ev_curtailment():
    s, plan = example()
    plan["reservations"] = [dict(solar_house_kwh=5, solar_ev_kwh=0, grid_house_kwh=0)] * (len(s.intervals) + 1)
    at = s.observation.at + timedelta(minutes=14)
    o = replace(s.observation, at=at, house_kw=4.5, ess_kwh=7.8, quarter_import_kwh=.82)
    control = FastControl(s.capabilities, s.policy)
    command = control.tick(o, at, plan, 1)
    assert command.current_a == 0
    assert command.ess_kw > 0  # The ordinary reservation floor would prohibit this discharge.
    assert command.ess_kw <= s.capabilities.ac_discharge_kw
    assert control.peak_evidence["unavoidable_kwh"] == 0


def test_unavoidable_household_excess_is_explicit_and_quarter_reset_releases_old_prefix():
    s, plan = example()
    at = s.observation.at + timedelta(minutes=14)
    o = replace(s.observation, at=at, house_kw=8, quarter_import_kwh=.86)
    control = FastControl(s.capabilities, s.policy)
    command = control.tick(o, at, plan, 1)
    assert command.current_a == 0 and command.ess_kw == 0
    assert control.peak_evidence["unavoidable_kwh"] > 0
    later = at + timedelta(minutes=1)
    o = replace(o, at=later, house_kw=.5, quarter_import_kwh=0)
    assert control.tick(o, later, plan, 1).current_a == 10
    assert control.peak_evidence["prefix_kwh"] == 0


def test_measured_dc_can_cover_current_quarter_instead_of_a_future_store_allocation():
    s, plan = example()
    plan["flows"]["dc_store"] = [2.0] * len(s.intervals)
    at = s.observation.at + timedelta(minutes=14)
    o = replace(s.observation, at=at, house_kw=4.5, pv_dc_kw=2, quarter_import_kwh=.82)
    control = FastControl(s.capabilities, s.policy)
    command = control.tick(o, at, plan, 1)
    assert command.current_a == 0 and command.ess_kw > 0
    assert control.peak_evidence["unavoidable_kwh"] == 0


def test_curtailable_grid_precharge_is_not_labelled_unavoidable_household_demand():
    s, plan = example()
    plan["flows"]["grid_store"] = [3.5] * len(s.intervals)
    at = s.observation.at + timedelta(minutes=14)
    control = FastControl(s.capabilities, s.policy)
    command = control.tick(replace(s.observation, at=at, quarter_import_kwh=.82), at, plan, 1)
    assert command.current_a == 0
    assert control.peak_evidence["unavoidable_kwh"] == 0


async def test_real_full_recalculation_keeps_the_running_command_with_a_soc_lead(tmp_path):
    import asyncio
    from time import monotonic
    from energymanager.service import Application
    from pg_fixture import archived, open_store

    s, plan = example()
    target = plan["flows"]["ev_energy"][-1]
    s = replace(s, goals=(replace(s.goals[0], target_soc_percent=target / s.capabilities.ev_capacity_kwh * 100),),
                policy=replace(s.policy, planning_budget_seconds=4, daily_soc_percent=0),
                observation=replace(s.observation, ev_kwh=24.6, ev_power_kw=2.3))
    store = open_store(tmp_path / "synthetic-recalculation")
    s = replace(s,intervals=(*s.intervals,replace(s.intervals[-1], start=s.intervals[-1].end,end=s.observation.at+timedelta(days=7))))
    app = Application(store, snapshot=s, policy=s.policy,demo=False)
    origin = monotonic()
    app.now = lambda: s.observation.at + timedelta(seconds=monotonic() - origin)
    app.accepted = plan
    app.ev_valid = app.ess_valid = app.conditional_valid = True
    try:
        await app.start()
        async with asyncio.timeout(15):
            while not app.accepted or app.accepted["id"] == plan["id"]:
                if app.current_command is not None:
                    assert app.current_command.current_a == 10
                await asyncio.sleep(.05)
        before_replacement = [event["body"] for event in archived(store).events(1000)
                              if event["kind"] == "commanded_dry_run" and event["body"]["plan_id"] == plan["id"]]
        assert before_replacement and all(row["current_a"] == 10 for row in before_replacement)
        assert app.accepted["input_digest"]
    finally:
        await app.close()
        store.close()


def test_stop_prepares_for_a_known_next_quarter_load_increase_without_blocking_safe_pulses():
    from energymanager.domain import instant

    s, plan = example(house=.5)
    boundary = s.observation.at + timedelta(minutes=15)
    for interval in plan["intervals"]:
        if instant(interval["start"]) >= boundary:
            interval["house_kw"] = 3.5
    at = boundary - timedelta(seconds=20)
    o = replace(s.observation, at=at, ev_power_kw=2.3, quarter_import_kwh=.6)
    command = FastControl(s.capabilities, s.policy).tick(o, at, plan, 1)
    assert command.current_a == 0
    for interval in plan["intervals"]:
        interval["house_kw"] = .5
    permitted = FastControl(s.capabilities, s.policy).tick(o, at, plan, 1)
    assert permitted.current_a == 10
