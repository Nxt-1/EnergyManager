"""Puma calibration data from 27 December 2026 with synthetic schedules and charger state."""

from dataclasses import replace

import pytest
from test_first_slice import tiny
from test_publication_closed_loop import result_for, scheduled_flows
from test_v6_authority import mixed
from test_v6_economics import active_tariff, compare, setup
from test_v6_joint import prices
from test_v6_replay import MIN, SEC, START, inputs
from test_v6_service import search, short, split

from energymanager.control import FastControl
from energymanager.domain import Capabilities, Snapshot, json_data
from energymanager.ev_power import PUMA_PROFILE, bracket_amps, expected_kw, exposure_kw
from energymanager.live_peak import LivePeak
from energymanager.v6.chronology import Order
from energymanager.v6.evaluation import evaluate
from energymanager.v6.joint import Joint
from energymanager.v6.proposals import bracket, options
from energymanager.v6.replay import Command, _check_power, _waveform
from energymanager.v6.request import Request
from energymanager.v6.transfers import Delivery
from energymanager.v6.transport import pack, unpack


@pytest.mark.parametrize("phase, watts", [
    (1, [1165.7, 1336.4, 1577.6, 1813.4, 2030.7, 2264.8, 2483.8, 2697.3, 2924.8, 3144.4, 3358.7]),
    (3, [4014.9, 4502.2, 5187.2, 5875.3, 6516.7, 7200.7, 7882.3, 8507.3, 9195.9, 9883.4, 10522.1]),
])
def test_measured_levels_and_rated_exposure(phase, watts):
    c = Capabilities(ev_power_profile=PUMA_PROFILE)
    assert expected_kw(c, phase, 0) == 0
    assert bracket_amps(c, phase, 0.1) == (0, 6)
    assert bracket_amps(c, phase, 11.1) == (16, 16)
    for amps, measured in enumerate(watts, 6):
        kw = expected_kw(c, phase, amps)
        assert kw * 1000 == pytest.approx(measured)
        assert bracket_amps(c, phase, kw) == (amps, amps)
        assert exposure_kw(c, kw) == 230 * phase * amps / 1000
        if amps > 6:
            assert bracket_amps(c, phase, kw - .001) == (amps - 1, amps)
    assert expected_kw(replace(c, maximum_current_a=32), phase, 17) == 230 * phase * 17 / 1000


def test_frozen_profile_and_nominal_history():
    old = tiny()
    assert "ev_power_profile" not in json_data(old)["capabilities"]
    assert expected_kw(old.capabilities, 1, 6) == 1.38
    new = replace(old, capabilities=replace(old.capabilities, ev_power_profile=PUMA_PROFILE))
    assert new.digest != old.digest
    for s in (old, new):
        assert Snapshot.from_dict(json_data(s)).digest == s.digest
    with pytest.raises(ValueError, match="calibration"):
        replace(new.capabilities, ev_power_profile="unrecognized")
    with pytest.raises(ValueError, match="calibration"):
        replace(new.capabilities, voltage=240)
    assert expected_kw(Capabilities(voltage=240), 3, 10) == 7.2


def active(amps, phase=1):
    caps = Capabilities(ev_power_profile=PUMA_PROFILE)
    a = prices(inputs(monthly_peak_kw=12., ev_power_kw=expected_kw(caps, phase, amps), ev_phases=phase,
                      charger={"phase": phase, "current_a": amps, "force": 2}))
    a["execution"]["initial_phase"] = phase
    a["caps"] = caps
    return Request.capture(**a)


def test_adjacent_commands_preserve_actual_energy_through_worker_and_replay():
    req = active(6)
    order = Order((Command("a", START, 1, 6), Command("b", START + 4 * MIN, 1, 7), Command("c", START + 10 * MIN, 0, 0)))
    kept = evaluate(Joint(req, order=order), req.deadline)
    measured = (1.1657 * 4 + 1.3364 * 6) / 60 * req.caps.ev_efficiency
    assert kept.audit.charged == pytest.approx(measured)
    original, effective, candidate = unpack(pack(req, req, kept.candidate), req.deadline)
    assert original.digest == effective.digest == req.digest
    assert options(req, 1.25)[:3] == [(0, 0), (1, 6), (1, 7)]
    siblings = list(bracket(effective, candidate, START, START + 10 * MIN, 1.25))
    assert [s.commands[1].at for s in siblings] == [START + 4 * MIN, START + 6 * MIN]
    for child in siblings:
        result = evaluate(Joint(req, order=child), req.deadline)
        assert result.audit.charged == pytest.approx(measured)
        exact = Delivery(req, child.commands)
        assert float(exact.unit * exact.total) == pytest.approx(measured)


@pytest.mark.parametrize("phase, levels", [(1, [1.5776, 1.3364, 1.1657]), (3, [5.1872, 4.5022, 4.0149])])
def test_each_step_of_a_ramp_has_its_own_power(phase, levels):
    req = active(9, phase)
    rows = _waveform(req, (Command("reduce", START, phase, 6), Command("off", START + 15 * SEC, 0, 0)), [])
    assert [(a - START, kw) for a, _, kw in rows] == [
        (0 * SEC, levels[0]), (5 * SEC, levels[1]), (10 * SEC, levels[2]), (15 * SEC, 0)
    ]


def test_calibrated_six_amp_ceiling_cannot_claim_nominal_delivery():
    a = setup(amount=.207, minutes=11)
    a["caps"] = replace(a["caps"], ev_power_profile=PUMA_PROFILE, maximum_current_a=6, phases=(1,))
    result = search(a)
    assert result.disposition() == "partial"
    goal = result.best.audit.goals[0]
    assert goal.status == "shortfall"
    assert goal.shortfall == pytest.approx(.207 - 625 * 1.1657 * .9 / 3600)


def test_connection_limit_still_applies_after_startup_and_during_independent_audit():
    a = short(1.75)
    a["caps"] = replace(a["caps"], ev_power_profile=PUMA_PROFILE)
    plan = search(a).best
    # 300 W of house load leaves room for 6 A. 7 A looks feasible at
    # 1.3364 kW but its rating is 1.61 kW.
    assert max(x.amps for x in plan.candidate.commands) == 6
    row = next(r for r in plan.candidate.dispatch if r.ev_kw)
    with pytest.raises(ValueError, match="rated EV power"):
        _check_power(replace(row, ev_kw=1.3364 + 1e-12, import_kw=1.6364), a["caps"])
    _check_power(replace(row, ev_kw=1.3364, import_kw=0., export_kw=.5), a["caps"])


def test_calibrated_deadline_needs_a_higher_setting_when_available():
    a = setup(amount=.207, minutes=11)
    a["caps"] = replace(a["caps"], ev_power_profile=PUMA_PROFILE, maximum_current_a=7, phases=(1,))
    plan = search(a).best
    assert plan.audit.goals[0].status == "met"
    assert max(x.amps for x in plan.candidate.commands) == 7
    assert max(x.ev_kw for x in plan.candidate.dispatch) == 1.3364


@pytest.mark.parametrize("lead,winner", [(0, 1), (20, 0)])
def test_calibrated_plans_can_favour_price_or_readiness(lead, winner):
    # Two ten-minute deliveries with the same battery gain. The earlier one costs 0.3 cents more.
    ac = 1.1657 / 6
    amount = ac * .9
    a = split(setup(lead, amount), {"purchase": (.2 + .003 / ac, .2)}, 40)
    a["caps"] = replace(a["caps"], ev_power_profile=PUMA_PROFILE)
    s, pair = compare(a, [[(1765, 1, 6)], [(2365, 1, 6)]], amount)
    early, late = pair
    assert early.audit.charged == pytest.approx(amount)
    assert late.audit.charged == pytest.approx(amount)
    assert early.audit.bill.cash - late.audit.bill.cash == pytest.approx(.003)
    assert s.best == pair[winner]


@pytest.mark.parametrize("premium,pauses", [(.001, 0), (.55, 1)])
def test_measured_delivery_on_both_sides_of_a_price_change(premium, pauses):
    a = active_tariff("pause", premium)
    a["caps"] = replace(a["caps"], ev_power_profile=PUMA_PROFILE)
    s = search(a)
    assert s.best.audit.charged == pytest.approx(.414, abs=1e-9)
    assert s.best.audit.preferences.interruptions == pauses
    assert s.continuity_trials <= 3


def test_calibrated_ev_and_appliance_share_only_until_joint_completion():
    a = mixed()
    a["caps"] = replace(a["caps"], ev_power_profile=PUMA_PROFILE)
    s = search(a)
    assert s.disposition() == "automatic"
    assert s.best.audit.charged == pytest.approx(.298425)
    assert s.certificate.expires == s.best.audit.runs[0].tail == a["goals"][0].deadline
    assert s.best.audit.goals[0].status == "met"
    assert max(x for _, x in s.best.audit.imports) * 4 <= a["policy"].automatic_peak_kw
    assert max(c.amps for c in s.best.candidate.commands) == 8


def test_six_amp_plan_keeps_its_command_and_full_quarter_exposure():
    s = tiny(hours=.5, house=.4)
    c = replace(s.capabilities, ev_power_profile=PUMA_PROFILE)
    s = replace(s, capabilities=c)
    n = len(s.intervals)
    flows = scheduled_flows(s, [1.1657] * n)
    flows.update(amps_one=[6] * n, ess_energy=[s.observation.ess_kwh] * (n + 1))
    plan = result_for(s, flows)
    o = s.observation
    cmd = FastControl(c, s.policy).tick(o, o.at, plan, 1)
    assert (cmd.phases, cmd.current_a, cmd.ev_kw) == (1, 6, 1.38)
    assert cmd.target_kwh == pytest.approx(o.ev_kwh + 1.1657 * .5 * .9)
    # 1.1657 + 0.4 would fit. The full 1.38 + 0.4 must be reserved.
    budget = LivePeak(c, s.policy).project(o, o.at, plan, 0, 1.7, 1.38)
    assert budget.ev_kw == pytest.approx(1.3)
