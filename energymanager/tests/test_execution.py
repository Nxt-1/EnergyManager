"""Frozen accepted trajectories and physically interrupted phase delivery, offline only."""

from dataclasses import replace
from datetime import timedelta

import pytest

from energymanager.domain import Goal, Interval
from energymanager.ev_timing import CURRENT_EXECUTION_PROTOCOL, PHASE_SWITCH_SECONDS
from energymanager.execution import freeze_execution, requested_mode
from energymanager.optimization import JointModel
from energymanager.validation import validate
from test_first_slice import tiny


def transition_model():
    s = tiny()
    s = replace(s, observation=replace(s.observation, ev_power_kw=1.38, monthly_peak_kw=8),
                goals=(Goal("g", "SYNTHETIC top-up", s.intervals[-1].end, target_soc_percent=44),))
    s = freeze_execution(s, None, {"phase": 1})
    m = JointModel(s)
    for t, phase in ((0, "one"), (1, "three")):
        for name in ("one", "three"):
            for key, value in ((name, float(name == phase)), ("amps_" + name, 6 if name == phase else 0)):
                index = m.linear.variables[key][t]
                m.linear.lower[index] = m.linear.upper[index] = value
    return s, m


def test_phase_change_has_real_energy_gap_and_independent_audit():
    s, m = transition_model()
    result = m.run(10)
    assert result["feasible"], result
    f = result["flows"]
    seconds = s.intervals[1].hours * 3600
    expected = 4.14 * (seconds - PHASE_SWITCH_SECONDS) / seconds
    assert f["grid_ev"][1] == pytest.approx(expected)
    assert f["ev_energy"][2] - f["ev_energy"][1] == pytest.approx(expected * s.intervals[1].hours * .9)
    assert validate(s, f) == []
    f["three"][1] = 0
    assert any("EV requested mode/current" in e for e in validate(s, f))
    f["three"][1] = 1
    f["grid_ev"][1] = 4.14
    assert any("EV mode power" in e for e in validate(s, f))


def test_replacement_snapshot_starts_now_without_committing_the_previous_schedule():
    from test_publication_closed_loop import result_for, scheduled_flows
    s = tiny(planning_budget_seconds=120)
    start = s.intervals[0].start
    old = result_for(s, scheduled_flows(s, [2.3] * len(s.intervals)))
    s = replace(s, observation=replace(s.observation, ev_power_kw=2.3))
    snapshot = freeze_execution(s, old, {"phase": 1})
    assert snapshot.intervals[0].start == start
    assert snapshot.execution["commitment_until"] == start.isoformat()
    assert all(snapshot.ev_commitment(t) is None for t in range(len(snapshot.intervals)))
    assert snapshot.execution["running_task"]["plan_id"] == old["id"]
    retired = {**old, "execution": {"protocol": 2, "phase_switch_seconds": 180.}}
    assert freeze_execution(s, retired, {"phase": 1}).execution["running_task"] is None

def test_necessary_phase_can_begin_in_first_partial_interval_and_cross_later_split():
    s = tiny(hours=.25, ev=20., ess=2.8, house=0.)
    at = s.observation.at
    boundaries = [at + timedelta(seconds=seconds) for seconds in (0, 10, 30, 310)]
    s = replace(
        s,
        intervals=tuple(Interval(left, right, 0., 0., 0.) for left, right in zip(boundaries, boundaries[1:])),
        observation=replace(s.observation, monthly_peak_kw=8.),
        goals=(Goal("synthetic-phase", "SYNTHETIC boundary goal", boundaries[-1], 20.282 / 60 * 100),),
        capabilities=replace(s.capabilities, phases=(3,), maximum_current_a=6),
    )
    s = freeze_execution(s, None, {"phase": 1, "current_a": 6,
                                   "stopped_since": (at - timedelta(seconds=60)).isoformat()})
    result = JointModel(s).run(4.)
    assert result["feasible"], result["status"]
    flows = result["flows"]
    assert flows["amps_three"] == [6., 6., 6.]
    assert flows["grid_ev"][:2] == [0., 0.]
    assert flows["ev_energy"][-1] - s.observation.ev_kwh == pytest.approx(4.14 * 278 / 3600 * .9)
    assert not validate(s, flows)


def test_initial_pending_phase_readiness_is_zero_delivery_commitment():
    s = tiny()
    at = s.intervals[0].start
    ready = at + timedelta(seconds=32)
    snapshot = freeze_execution(s, None, {"phase": 3, "acknowledged_phase": 1, "current_a": 6,
                                         "stopped_since": (at - timedelta(seconds=60)).isoformat(),
                                         "pending": {"phase": {"value": 2, "requested_at": at.isoformat()}}},
                                guarded_prefix=True)
    assert all(snapshot.ev_commitment(t) == (0, 3) for t, i in enumerate(snapshot.intervals) if i.start < ready)
    assert next(i for i in snapshot.intervals if i.start == ready)


def test_v5_supersedable_phase_path_reaches_dispatch_without_legacy_rewrite():
    snapshot = tiny(hours=.25)
    at = snapshot.intervals[0].start
    plan = {
        "planning_model": "v5_joint",
        "intervals": [{"start": at.isoformat()}, {"start": (at + timedelta(seconds=45)).isoformat()}],
        "flows": {"one": [0., 1.], "three": [1., 0.], "amps_one": [0., 6.], "amps_three": [6., 0.]},
    }
    power, phase = requested_mode(plan, 0, at, 1, snapshot.capabilities)
    assert phase == 3
    assert power == pytest.approx(4.14)


def test_instruction_identity_and_persisted_endpoint_survive_publication_ids():
    from copy import deepcopy
    from energymanager.control import FastControl
    from energymanager.domain import json_data
    from energymanager.execution import execution_identity
    from test_publication_closed_loop import result_for, scheduled_flows
    s = tiny()
    rates = [2.3, 2.3] + [0.0] * (len(s.intervals) - 2)
    target = 24 + sum(i.hours * power * .9 for i, power in zip(s.intervals, rates))
    s = replace(s, goals=(Goal("g", "SYNTHETIC late response", s.intervals[-1].end,
                               target_soc_percent=target / 60 * 100),))
    plan = result_for(s, scheduled_flows(s, rates))
    plan["execution_id"] = execution_identity(plan)
    control = FastControl(s.capabilities, s.policy)
    assert control.tick(s.observation, s.observation.at, plan, 1).current_a > 0
    restored = FastControl(s.capabilities, s.policy, json_data(control.ev_task))
    replacement = deepcopy(plan)
    replacement["id"] = "SYNTHETIC-new-publication-ID"
    assert execution_identity(replacement) == plan["execution_id"]
    at = s.observation.at + timedelta(minutes=10)
    behind = replace(s.observation, at=at, ev_kwh=target - .05)
    assert restored.tick(behind, at, replacement, 2).current_a > 0
    assert restored.ev_task["target"] == target
    assert restored.tick(behind, at, replacement, 2, ev_valid=False).current_a == 0
    assert restored.ev_task["target"] == target
    changed = deepcopy(replacement)
    changed["goals"][0]["revision"] += 1
    changed["execution_id"] = execution_identity(changed)
    assert changed["execution_id"] != replacement["execution_id"]
    assert restored.tick(behind, at, changed, 3).current_a == 0


def test_live_ramp_template_integrates_extra_energy_and_joint_reallocation_is_audited():
    from energymanager.execution import transition_power

    s = tiny(hours=1 / 6)
    s = replace(s, observation=replace(s.observation, ev_power_kw=3.68, monthly_peak_kw=8),
                goals=(Goal("g", "SYNTHETIC ramp", s.intervals[-1].end, target_soc_percent=40.6),))
    s = freeze_execution(s, None, {"phase": 1, "current_a": 16})
    model = JointModel(s)
    for t, amps in enumerate((16, 6)):
        for name, value in (("one", 1), ("three", 0), ("amps_one", amps), ("amps_three", 0)):
            index = model.linear.variables[name][t]
            model.linear.lower[index] = model.linear.upper[index] = value
    result = model.run(10)
    assert result["feasible"], result
    flows = result["flows"]
    expected = 1.38 + .23 * 5 * sum(range(1, 10)) / (s.intervals[1].hours * 3600)
    assert transition_power(s, [16, 6], [0, 0])[1] == pytest.approx((expected, 15 * .23))
    assert sum(flows[k][1] for k in ("grid_ev", "pv_ev", "solar_dis_ev")) == pytest.approx(expected)
    assert validate(s, flows) == [] and model.linear.accepts(result["values"])
    assert result["status"] == "Transition candidate checked" and result["gap"] is None
    assert result["transition_scope"].startswith("fixed integer profile")
    broken = {k: list(v) for k, v in flows.items()}
    broken["grid_ev"][1] -= expected - 1.38
    assert any("EV mode power 1" in e for e in validate(s, broken))


def test_ramp_events_coalesce_across_short_boundaries_and_off_is_immediate():
    from energymanager.domain import Interval
    from energymanager.execution import transition_power

    s = tiny()
    at = s.intervals[0].start
    ends = [at + timedelta(seconds=x) for x in (3, 7, 20)]
    s = replace(s, observation=replace(s.observation, ev_power_kw=3.68),
                intervals=tuple(Interval(a, b, .4, 0, 0) for a, b in zip([at] + ends, ends)),
                execution={"protocol": CURRENT_EXECUTION_PROTOCOL, "phase_switch_seconds": PHASE_SWITCH_SECONDS,
                           "initial_phase": 1, "charger": {"current_a": 16}})
    trace = transition_power(s, [6, 8, 0], [0, 0, 0])
    assert trace[0][0] == pytest.approx(15 * .23)
    assert trace[1][0] == pytest.approx((15 * 2 + 14 * 2) * .23 / 4)
    assert trace[2] == (0, 0)


def test_guarded_manual_phase_target_preserves_existing_power():
    from types import SimpleNamespace
    from energymanager.control import Command
    from energymanager.service import Application

    s = tiny()
    owner = SimpleNamespace(snapshot=s)
    command = Command(1, "synthetic", s.observation.at, 3.68, 0, 1, 16, 4, "synthetic")
    target = Application.phase_target(owner, command, 3)
    assert target.ev_kw == 0 and target.current_a == 0 and target.prepare_phase
    target = Application.phase_target(owner, replace(command, ev_kw=4.14, phases=3, current_a=6), 1)
    assert target.current_a == 16 and target.ev_kw <= 4.14


def test_phase_stop_straddles_five_minute_boundary_and_stop_from_sixteen_is_immediate():
    from energymanager.domain import Interval
    from energymanager.execution import transition_power

    s = tiny()
    at = s.intervals[0].start
    boundaries = [at, at + timedelta(seconds=290), at + timedelta(seconds=300), at + timedelta(seconds=600)]
    s = replace(s, intervals=tuple(Interval(a, b, .4, 0, 0) for a, b in zip(boundaries, boundaries[1:])),
                observation=replace(s.observation, ev_power_kw=1.38, monthly_peak_kw=8),
                goals=(Goal("g", "SYNTHETIC phase boundary", boundaries[-1], target_soc_percent=40.45),),
                execution={"protocol": CURRENT_EXECUTION_PROTOCOL, "phase_switch_seconds": PHASE_SWITCH_SECONDS,
                           "initial_phase": 1, "charger": {"current_a": 6}, "commitments": []})
    trace = transition_power(s, [6, 0, 0], [0, 6, 6])
    assert trace[1] == (0, 0)
    assert trace[2][0] == pytest.approx(4.14 * 215 / 300)
    model = JointModel(s)
    for t, (one, three) in enumerate(((6, 0), (0, 6), (0, 6))):
        for name, value in (("amps_one", one), ("amps_three", three)):
            index = model.linear.variables[name][t]
            model.linear.lower[index] = model.linear.upper[index] = value
    result = model.run(10)
    assert result["feasible"], result
    assert validate(s, result["flows"]) == []
    assert sum(result["flows"][name][2] for name in ("grid_ev", "pv_ev", "solar_dis_ev")) == pytest.approx(trace[2][0])
    stopped = transition_power(replace(s, observation=replace(s.observation, ev_power_kw=3.68),
                                       execution={"protocol": CURRENT_EXECUTION_PROTOCOL, "phase_switch_seconds": PHASE_SWITCH_SECONDS,
                           "initial_phase": 1, "charger": {"current_a": 16}}),
                               [16, 0, 0], [0, 0, 0])
    assert stopped[0][0] == pytest.approx(3.68) and stopped[1:] == [(0, 0), (0, 0)]


@pytest.mark.parametrize(("protocol", "seconds"), [(1, 130.), (2, 180.), (99, 95.), (None, 95.)])
def test_obsolete_execution_rejected_before_solving_refreezing_and_admitting(protocol, seconds):
    from energymanager.publication import admit
    from test_publication_closed_loop import result_for

    current, model = transition_model()
    current_flows = model.run(5)["flows"]
    retired = replace(current, execution={**current.execution, "protocol": protocol, "phase_switch_seconds": seconds})
    original_digest = retired.digest
    for snapshot in (current, retired):
        candidate = result_for(snapshot, current_flows)
        refused, errors = admit(snapshot, candidate, snapshot.observation, snapshot.observation.at,
                                original_snapshot=retired)
        assert not refused["admission"]["passed"]
        assert any("Retired or unsupported EV execution protocol" in error for error in errors)

    assert validate(retired, current_flows)
    with pytest.raises(ValueError, match="Retired or unsupported EV execution protocol"):
        JointModel(retired)
    with pytest.raises(ValueError, match="Retired or unsupported EV execution protocol"):
        freeze_execution(retired, None, {"phase": 1})
    fresh, errors = admit(current, result_for(current, current_flows), current.observation, current.observation.at)
    assert fresh["admission"]["passed"] and not errors
    assert retired.digest == original_digest


def test_revised_protocol_requires_matching_frozen_timing():
    from energymanager.domain import json_data
    from energymanager.publication import admit
    from test_publication_closed_loop import result_for

    current, model = transition_model()
    flows = model.run(5)["flows"]
    obsolete = replace(current, execution={**current.execution, "protocol": 2, "phase_switch_seconds": 180.})
    result = result_for(current, flows)
    result["effective_snapshot"] = json_data(obsolete)
    assert "Retired" in admit(current, result, current.observation, current.observation.at)[1][0]
    invalid = replace(current, execution={**current.execution, "phase_switch_seconds": 180.})
    assert "Invalid EV forecast timing" in validate(invalid, flows)[0]


@pytest.mark.parametrize("from_phase,to_phase", [(1, 3), (3, 1), (1, 1), (3, 3)])
@pytest.mark.parametrize("with_sequencer", [False, True])
def test_fresh_wait_and_delivery_boundary_across_planning_representations(from_phase, to_phase, with_sequencer):
    from energymanager.execution import transition_trace

    s = tiny()
    at = s.observation.at
    s = replace(s, observation=replace(s.observation, ev_phases=from_phase))
    charger = {"phase": from_phase}
    if with_sequencer:
        # A fresh frame with unknown force state gives the same evidence as the fallback.
        charger.update(acknowledged_phase=from_phase, force=0, current_a=6, stopped=False)
    expected = 68 if from_phase == to_phase else 95
    for ordinary in (True, False):
        frozen = freeze_execution(s, None, charger, carry_ev_acknowledgements=ordinary)
        amps = [6] * len(frozen.intervals)
        off = [0] * len(frozen.intervals)
        trace = transition_trace(frozen, amps if to_phase == 1 else off, amps if to_phase == 3 else off)
        segments = [segment for interval in trace for segment in interval]
        delivery = at + timedelta(seconds=expected)
        assert sum((right - left).total_seconds() for left, right, power in segments if power == 0.) == expected
        first_delivery = next(segment for segment in segments if segment[2] > 0.)
        assert first_delivery[0] == delivery
        assert first_delivery[2] == pytest.approx(to_phase * 1.38)


@pytest.mark.parametrize("stage,expected", [
    ("stopping", 94), ("overdue_stop", 95), ("early_dwell", 47), ("pending_six_amps", 37),
    ("selector_write", 31), ("selector_read_back", 31), ("selector_ready", 30),
    ("start_pending", 20), ("start_acknowledged", 20), ("overdue_delivery", 30),
])
def test_phase_stages_freeze_one_remaining_delivery_boundary(stage, expected):
    from energymanager.execution import transition_trace

    s = tiny()
    at = s.observation.at
    charger = {"phase": 3, "acknowledged_phase": 1, "current_a": 6, "phase_committed": True}

    def ago(seconds):
        return (at - timedelta(seconds=seconds)).isoformat()

    def pending(key, value, age):
        charger["pending"] = {key: {"value": value, "requested_at": ago(age)}}

    if stage in ("stopping", "overdue_stop"):
        pending("force", 1, 1 if stage == "stopping" else 10)
    elif stage in ("early_dwell", "pending_six_amps"):
        charger["stopped_since"] = ago(45 if stage == "early_dwell" else 58)
        if stage == "pending_six_amps":
            charger["current_a"] = 16
            pending("current", 6, 0)
    elif stage == "selector_write":
        charger["stopped_since"] = ago(60)
        pending("phase", 2, 1)
    else:
        charger.update(acknowledged_phase=3, phase_restart=3, stopped_since=ago(60))
        if stage == "selector_read_back":
            charger.update(selector_transitioning=True, selector_requested_at=ago(1))
        elif stage == "start_pending":
            charger.pop("stopped_since")
            pending("force", 2, 10)
        elif stage != "selector_ready":
            charger.pop("stopped_since")
            charger.update(force=2, start_requested_at=ago(10 if stage == "start_acknowledged" else 45))

    delivery = at + timedelta(seconds=expected)
    for ordinary in (True, False):
        frozen = freeze_execution(s, None, charger, carry_ev_acknowledgements=ordinary, guarded_prefix=not ordinary)
        assert frozen.execution["ready_at"] == delivery.isoformat()
        three = [0 if frozen.ev_commitment(t) else 6 for t in range(len(frozen.intervals))]
        trace = transition_trace(frozen, [0] * len(three), three)
        assert next(left for segments in trace for left, _, power in segments if power > 0) == delivery
        assert [left for segments in trace for left, _, power in segments if power > 0 and left < delivery] == []


def test_live_pending_current_readback_preserves_measured_power_until_forecast_readback():
    from energymanager.execution import transition_trace

    s = tiny()
    at = s.observation.at
    s = replace(s, observation=replace(s.observation, ev_power_kw=3.68))
    frozen = freeze_execution(s, None, {"phase": 1, "current_a": 16, "last_downward_at": at.isoformat(),
                                      "pending": {"current": {"value": 15, "requested_at": at.isoformat()}}})
    trace = transition_trace(frozen, [6] * len(frozen.intervals), [0] * len(frozen.intervals))
    assert trace[0][0] == (at, at + timedelta(seconds=5), 3.68)
    assert trace[0][1][:2] == (at + timedelta(seconds=5), at + timedelta(seconds=10))
    assert trace[0][1][2] == pytest.approx(14 * .23)
