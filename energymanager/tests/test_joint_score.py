"""Calibration cases for the single scalar on the restricted offline joint model."""

from dataclasses import replace
from datetime import timedelta
from time import monotonic

import pytest

import energymanager.planner as planner_module
from energymanager.control import FastControl
from energymanager.domain import Goal, Interval
from energymanager.execution import freeze_execution
from energymanager.ev_path import continued_service_path
from energymanager.joint_score import COST_SCALE, JointScore
from energymanager.optimization import JointModel
from energymanager.planner import Planner
from energymanager.publication import admit
from energymanager.required_work import capture_required_work
from energymanager.reserve_refill import prioritize_refill
from energymanager.store import Store
from energymanager.validation import validate
from test_first_slice import tiny


@pytest.mark.parametrize("metered_prefix", [0., 1.25])
def test_continued_service_seed_obeys_remaining_quarter_headroom(metered_prefix):
    snapshot = tiny(hours=.25, house=.5, ev=24., ess=2.8, automatic_peak_kw=4.95)
    at = snapshot.observation.at
    snapshot = replace(
        snapshot,
        observation=replace(snapshot.observation, ev_power_kw=3.68, quarter_import_kwh=metered_prefix),
        goals=(Goal("due", "SYNTHETIC active goal", snapshot.intervals[-1].end, 40.8),),
    )
    snapshot = freeze_execution(snapshot, None, {"phase": 1, "current_a": 16, "ready_at": at.isoformat()})
    commands = continued_service_path(snapshot)
    if metered_prefix:
        assert commands is None
        return
    assert commands is not None and commands[0] == (1, 16) and commands[-1] == (0, 0)
    model = JointModel(snapshot, optional=True, joint_routes=True,
                       exact_ev_deadline=monotonic() + 3, ev_commands=commands)
    result = model.run(2., objective={})
    assert result["feasible"]
    assert not validate(snapshot, result["flows"], joint_routes=True, exact_ev=True)


def test_single_objective_reports_separate_finance_and_preferences():
    snapshot = tiny(hours=.5, house=.5, ev=26., planning_budget_seconds=3)
    goal = Goal("due", "SYNTHETIC overlapping required stock", snapshot.intervals[-1].end, 44.)
    snapshot = replace(snapshot, goals=(goal, replace(goal, id="duplicate")))
    plan = Planner().plan_joint(snapshot)
    assert plan["valid"], plan.get("reason")
    assert not validate(snapshot, plan["flows"], joint_routes=True)
    assert [stage["name"] for stage in plan["stages"]] == ["joint_construction", "joint_primary", "joint_validation"]
    score = plan["joint_objective"]
    assert score["financial_eur"] == pytest.approx(plan["summary"]["comparison_eur"])
    assert 0 < score["readiness_reward_eur"] <= .001
    assert score["objective_eur"] == pytest.approx(
        score["financial_eur"] + score["interruption_eur"] - score["readiness_reward_eur"] + score["battery_care_eur"]
    )
    independent = JointScore(JointModel(replace(snapshot, goals=(goal,)), optional=True)).evaluate(plan["flows"])
    assert independent["readiness_reward_eur"] == pytest.approx(score["readiness_reward_eur"])


def test_calibrated_marginal_battery_exposure():
    snapshot = tiny(hours=.5, ev=58.)
    score = JointScore(JointModel(snapshot, optional=True))
    assert score.care_value(60., 0.) == pytest.approx(.25)
    assert score.care_value(60., 60.) == pytest.approx(.125)
    assert score.care_value(60., 54.) == pytest.approx(
        .25 - .5 * score.care_value(54., 0.)
    )


def test_primary_uses_last_checked_incumbent_when_solver_returns_no_final_candidate(monkeypatch):
    snapshot = tiny(hours=.25)
    at = snapshot.intervals[0].start
    snapshot = freeze_execution(snapshot, None, {"phase": 1, "ready_at": at.isoformat()})
    run = JointModel.run

    def missing_final(model, seconds, *, objective, warm, on_candidate, partial_warm):
        result = run(model, seconds, objective=objective, warm=warm, on_candidate=on_candidate, partial_warm=partial_warm)
        assert result["feasible"]
        on_candidate(result["values"])
        return {"feasible": False, "status": "Interrupted", "bound": None, "gap": None}

    monkeypatch.setattr(JointModel, "run", missing_final)
    plan = Planner().plan_joint(snapshot)
    assert plan["valid"], plan.get("reason")
    assert plan["status"] == "Checked joint incumbent retained"
    assert not validate(snapshot, plan["flows"], joint_routes=True, exact_ev=True)


@pytest.mark.parametrize("primary_outcome", ["unfinished", "absent", "rejected", "physics", "score", "late"])
def test_late_required_service_seed_survives_unresolved_primary(monkeypatch, primary_outcome):
    snapshot = tiny(hours=56)
    intervals = tuple(replace(i, available=t >= len(snapshot.intervals) - 12)
                      for t, i in enumerate(snapshot.intervals))
    goal = Goal("late", "SYNTHETIC late required charge", intervals[-1].end, 41)
    snapshot = replace(snapshot, intervals=intervals, goals=(goal,))
    snapshot = freeze_execution(snapshot, None, {"phase": 1, "ready_at": intervals[0].start.isoformat()})
    checked = []
    run = JointModel.run
    native_seed = None

    if primary_outcome == "absent":
        monkeypatch.setattr(JointModel, "partial_start_from", lambda *args: {})

    def interrupted_primary(model, seconds, **kwargs):
        nonlocal native_seed
        if kwargs.get("on_candidate") is None:
            result = run(model, seconds, **kwargs)
            assert result["seed_matrix_audit"]["native"]["feasible"]
            assert result["seed_matrix_audit"]["canonical"]["feasible"]
            native_seed = result["flows"]
            return result
        assert bool(kwargs["partial_warm"]) == (primary_outcome != "absent")
        assert kwargs["objective"]
        result = {"feasible": False, "status": "Time limit reached", "bound": None, "gap": None}
        if primary_outcome == "rejected":
            result["hint_submission"] = {"api_status": "kError"}
        if primary_outcome in {"physics", "score"}:
            assert native_seed is not None
            flows = {name: values.copy() for name, values in native_seed.items()}
            if primary_outcome == "physics":
                flows["grid_house"][0] += 1.
            result.update(feasible=True, flows=flows, values=[0.] * len(model.linear.lower),
                          hint_submission={"api_status": "kOk"})
        if primary_outcome == "late":
            expired = monotonic() + seconds + 10.
            monkeypatch.setattr(planner_module, "monotonic", lambda: expired)
        return result

    monkeypatch.setattr(JointModel, "run", interrupted_primary)
    plan = Planner(on_checked=checked.append).plan_default(snapshot)
    if primary_outcome == "late":
        assert not plan["valid"] and "exceeded the request budget" in plan["reason"]
        return
    assert plan["valid"], plan.get("reason")
    assert plan["planning_route"] == "v5_ordinary"
    assert plan["status"] == "Checked joint incumbent retained"
    assert checked[0]["validation"]["scope"] == "joint_feasibility_seed"
    assert checked[0]["flows"] == plan["flows"]
    assert any(stage["name"] == "joint_primary_score_check" for stage in plan["stages"]) == (primary_outcome == "score")
    assert plan["joint_objective"]["bound_eur"] is None
    assert plan["flows"]["ev_energy"][-1] >= goal.target(snapshot.capabilities, snapshot.policy)
    _, errors = admit(snapshot, plan, snapshot.observation, snapshot.observation.at)
    assert not errors, errors


def test_early_continuation_can_use_ess_when_idle_seed_is_infeasible(monkeypatch):
    snapshot = tiny(hours=56, house=.2, ess=7.)
    intervals = tuple(replace(i, available=t < 12, house_kw=5. if t == 20 else i.house_kw)
                      for t, i in enumerate(snapshot.intervals))
    goal = Goal("early", "SYNTHETIC early charge", intervals[11].end, 40.5)
    snapshot = replace(snapshot, intervals=intervals, goals=(goal,),
                       observation=replace(snapshot.observation, monthly_peak_kw=4.),
                       capabilities=replace(snapshot.capabilities, grid_connection_kw=4.))
    snapshot = freeze_execution(snapshot, None, {"phase": 1})
    checked = []
    run = JointModel.run

    def interrupted_primary(model, seconds, **kwargs):
        if kwargs.get("on_candidate") is None:
            return run(model, seconds, **kwargs)
        assert kwargs["partial_warm"]
        return {"feasible": False, "status": "Time limit reached", "bound": None, "gap": None}

    monkeypatch.setattr(JointModel, "run", interrupted_primary)
    plan = Planner(on_checked=checked.append).plan_default(snapshot)
    assert plan["valid"], plan.get("reason")
    stages = {stage["name"]: stage for stage in plan["stages"]}
    assert stages["joint_continued_service_seed"]["status"] == "Infeasible"
    assert stages["joint_continued_service_seed_with_ess"]["feasible"]
    assert checked[0]["validation"]["scope"] == "joint_feasibility_seed"
    assert plan["flows"]["solar_dis_house"][20] >= 1. - 1e-6
    assert not validate(snapshot, plan["flows"], joint_routes=True, exact_ev=True)


def test_interruptions_count_resume_once_and_do_not_penalize_a_phase_change():
    snapshot = tiny(hours=.5, ev=24.)
    model = JointModel(snapshot, optional=True)
    score = JointScore(model)
    n = len(snapshot.intervals)
    flows = {
        "one": [1., 0., 0., 1.] + [0.] * (n - 4),
        "three": [0., 1., 0., 0.] + [0.] * (n - 4),
        "ev_energy": [24.] * (n + 1),
        "ess_solar": [0.] * (n + 1),
        "ess_grid": [0.] * (n + 1),
        **{name: [0.] * n for name in ("grid_ev", "pv_ev", "solar_dis_ev", "grid_house", "grid_store", "export")},
    }
    computed = score.evaluate(flows)
    assert computed["interruptions"] == 1.
    assert computed["interruption_eur"] == pytest.approx(.05)
    assert computed["readiness_reward_eur"] == 0.
    assert score.coefficients[model.linear.variables["score_interruption"][3]] == pytest.approx(.05 * COST_SCALE)

@pytest.mark.parametrize("initial_grid_stock", [False, True])
def test_ess_can_export_stored_energy_from_either_origin(initial_grid_stock):
    snapshot = tiny(hours=.25, house=0., ev=24., ess=5., import_eur_kwh=.3, export_eur_kwh=.2, ess_value_eur_kwh=0., ev_value_eur_kwh=0.)
    if initial_grid_stock:
        snapshot = replace(snapshot, observation=replace(snapshot.observation, ess_grid_kwh=2.2))
    plan = Planner().plan_joint(snapshot)
    assert plan["valid"], plan.get("reason")
    flows = plan["flows"]
    source = "grid_dis_export" if initial_grid_stock else "solar_dis_export"
    assert sum(flows[source]) > 0.
    assert plan["summary"]["exports_kwh"] == pytest.approx(snapshot.capabilities.ac_discharge_kw * .25)
    assert plan["summary"]["imports_kwh"] == 0.
    assert not validate(snapshot, flows, joint_routes=True)

    corrupted = {**flows, source: [power + .1 for power in flows[source]]}
    assert validate(snapshot, corrupted, joint_routes=True)


def test_grid_origin_ess_stock_can_serve_required_ev_work_without_meter_import():
    snapshot = tiny(hours=.5, house=0., ev=24., ess=5., import_eur_kwh=.5, export_eur_kwh=0., ess_value_eur_kwh=0., ev_value_eur_kwh=0.)
    snapshot = replace(snapshot, observation=replace(snapshot.observation, ess_grid_kwh=2.2),
                       goals=(Goal("stored-charge", "SYNTHETIC required EV", snapshot.intervals[-1].end, 41.),))
    plan = Planner().plan_joint(snapshot)
    assert plan["valid"], plan.get("reason")
    assert sum(plan["flows"]["grid_dis_ev"]) > 0.
    assert sum(plan["flows"]["solar_dis_ev"]) == 0.
    assert plan["summary"]["imports_kwh"] == 0.
    assert not validate(snapshot, plan["flows"], joint_routes=True)


def test_flat_price_grid_store_export_loop_loses_to_idle():
    snapshot = tiny(hours=.5, house=0., ev=24., ess=2.8, import_eur_kwh=.3, export_eur_kwh=.2,
                    ess_value_eur_kwh=0., ev_value_eur_kwh=0.)
    plan = Planner().plan_joint(snapshot)
    assert plan["valid"], plan.get("reason")
    assert plan["summary"]["imports_kwh"] == plan["summary"]["exports_kwh"] == 0.

def test_phase_wait_event_audit_charges_later_than_interval_endpoint_approximation():
    snapshot = tiny(hours=.25, house=0., ev=20.)
    start = snapshot.observation.at
    end = start + timedelta(minutes=5)
    snapshot = replace(
        snapshot,
        observation=replace(snapshot.observation, monthly_peak_kw=8.),
        intervals=(Interval(start, end, 0., 0., 0.),),
        capabilities=replace(snapshot.capabilities, phases=(3,), maximum_current_a=6),
        goals=(Goal("trace", "SYNTHETIC phase wait", end, 20.12 / 60 * 100),),
    )
    snapshot = freeze_execution(snapshot, None, {"phase": 1, "ready_at": start.isoformat()})
    result = Planner().plan_joint(snapshot)
    assert result["valid"], result.get("reason")
    weighted = result["joint_objective"]
    assert weighted["readiness_reward_eur"] == pytest.approx(.0005)
    assert .0004 < weighted["event_readiness_reward_eur"] < weighted["readiness_reward_eur"]

@pytest.mark.parametrize("connection_kw, feasible", [(8., True), (3.5, False)])
def test_primary_path_carries_the_ramp_clock_and_limits_peak_power(connection_kw, feasible):
    snapshot = tiny(hours=.25, house=0., ev=20., ess=2.8)
    at = snapshot.observation.at
    points = [at + timedelta(seconds=t) for t in (0, 2, 7, 57)]
    snapshot = replace(
        snapshot,
        intervals=tuple(Interval(left, right, 0., 0., 0.) for left, right in zip(points, points[1:])),
        capabilities=replace(snapshot.capabilities, phases=(1,), grid_connection_kw=connection_kw),
        observation=replace(snapshot.observation, monthly_peak_kw=2.5, ev_power_kw=3.68),
        goals=(Goal("minimum", "SYNTHETIC short required work", points[-1], 20.019 / 60 * 100),),
    )
    snapshot = freeze_execution(snapshot, None, {"phase": 1, "ready_at": at.isoformat(), "current_a": 16,
                                               "last_downward_at": (at - timedelta(seconds=2)).isoformat()})
    model = JointModel(snapshot, optional=True, joint_routes=True, exact_ev_deadline=monotonic() + 3)
    for column in model.linear.variables["amps_one"]:
        model.linear.lower[column] = model.linear.upper[column] = 6.
    result = model.run(2., objective=JointScore(model).coefficients)
    assert result["feasible"] is feasible
    assert "repair_status" not in result
    if feasible:
        flows = result["flows"]
        assert flows["grid_ev"][:2] == pytest.approx([3.68, (16. + 15. * 4) * .23 / 5])
        assert result["bound"] is not None
        assert not validate(snapshot, flows, joint_routes=True, exact_ev=True)


@pytest.mark.parametrize("confirmed", [True, False])
def test_primary_phase_change_carries_continuous_stop_time(confirmed):
    snapshot = tiny(hours=.25, house=0., ev=20., ess=2.8)
    at = snapshot.observation.at
    switch = at if confirmed else at + timedelta(seconds=85)
    end = switch + timedelta(seconds=120)
    points = sorted({at, switch, end})
    snapshot = replace(
        snapshot,
        intervals=tuple(Interval(left, right, 0., 0., 0.) for left, right in zip(points, points[1:])),
        capabilities=replace(snapshot.capabilities, phases=(3,), maximum_current_a=6),
        observation=replace(snapshot.observation, monthly_peak_kw=8., ev_power_kw=0. if confirmed else 1.38),
        goals=(Goal("phase-work", "SYNTHETIC timed phase work", end, 20.02 / 60 * 100),),
    )
    charger = {"phase": 1, "ready_at": at.isoformat(), "current_a": 6}
    if confirmed:
        charger["stopped_since"] = (at - timedelta(seconds=55)).isoformat()
    snapshot = freeze_execution(snapshot, None, charger, carry_ev_acknowledgements=True)
    model = JointModel(snapshot, optional=True, joint_routes=True, exact_ev_deadline=monotonic() + 3)
    for t, column in enumerate(model.linear.variables["amps_three"]):
        model.linear.lower[column] = model.linear.upper[column] = 6. if t == len(points) - 2 else 0.
    result = model.run(2., objective=JointScore(model).coefficients)
    assert result["feasible"], result["status"]
    flows = result["flows"]
    delivering = 83 if confirmed else 88
    assert flows["grid_ev"][-1] == pytest.approx(3 * 6 * .23 * delivering / 120)
    assert not validate(snapshot, flows, joint_routes=True, exact_ev=True)


@pytest.mark.parametrize(("seconds", "modes", "pending", "delivering_seconds"), [
    ([45, 120], [3, 1], None, 85),  # Replaced before the old selector is sent.
    ([64, 8, 120], [3, 0, 1], None, 88),  # OFF cancels restart but the sent selector reconciles.
    ([120], [1], ("phase", 2, 20), 86),  # Reverse the in-flight change only after readback.
    ([120], [3], ("phase", 2, 20), 88),  # Continue the in-flight change without renewing waits.
    ([120], [1], ("force", 2, 10), 95),  # The response forecast includes the pending start ACK.
])
def test_primary_phase_and_force_acknowledgements_follow_new_intent(seconds, modes, pending, delivering_seconds):
    snapshot = tiny(hours=.25, house=0., ev=20., ess=2.8)
    at = snapshot.observation.at
    points = [at]
    for duration in seconds:
        points.append(points[-1] + timedelta(seconds=duration))
    snapshot = replace(
        snapshot,
        intervals=tuple(Interval(left, right, 0., 0., 0.) for left, right in zip(points, points[1:])),
        capabilities=replace(snapshot.capabilities, phases=(1, 3), maximum_current_a=6),
        observation=replace(snapshot.observation, monthly_peak_kw=8., ev_power_kw=0. if pending else 1.38),
    )
    charger = {"phase": 1, "acknowledged_phase": 1, "ready_at": at.isoformat(), "current_a": 6}
    if pending:
        key, value, age = pending
        charger["pending"] = {key: {"value": value, "requested_at": (at - timedelta(seconds=age)).isoformat()}}
        if key == "phase":
            charger["phase"] = 3
            charger["stopped_since"] = (at - timedelta(seconds=80)).isoformat()
    snapshot = freeze_execution(snapshot, None, charger, carry_ev_acknowledgements=True)
    model = JointModel(snapshot, optional=True, joint_routes=True, exact_ev_deadline=monotonic() + 3)
    for mode, name in ((1, "amps_one"), (3, "amps_three")):
        for target, column in zip(modes, model.linear.variables[name]):
            model.linear.lower[column] = model.linear.upper[column] = 6. if target == mode else 0.
    result = model.run(2., objective=JointScore(model).coefficients)
    assert result["feasible"], result["status"]
    flows = result["flows"]
    assert flows["grid_ev"][:-1] == pytest.approx([0.] * (len(modes) - 1))
    assert flows["grid_ev"][-1] == pytest.approx(modes[-1] * 6 * .23 * delivering_seconds / seconds[-1])
    assert not validate(snapshot, flows, joint_routes=True, exact_ev=True)


def test_required_work_keeps_the_original_window_and_measured_credit_across_reopen(tmp_path):
    snapshot = tiny(hours=1., house=0., ev=24., planning_budget_seconds=8)
    at = snapshot.intervals[0].start
    snapshot = replace(
        snapshot,
        goals=(Goal("original", "SYNTHETIC required", snapshot.intervals[-1].end, 42.),),
        observation=replace(snapshot.observation, connected=True,
                            ev_progress={"usable": True, "entity_id": "synthetic", "credited_kwh": 10.}),
        capabilities=replace(snapshot.capabilities, phases=(1,)),
    )
    reference = capture_required_work(snapshot, None)
    path = tmp_path / "required-work.sqlite"
    store = Store(path)
    store.save_required_work(reference)
    store.close()
    store = Store(path)
    restored = store.get("ev_required_work")
    store.close()
    later = snapshot.intervals[3].start
    replacement = replace(
        snapshot,
        intervals=snapshot.intervals[3:],
        goals=(replace(snapshot.goals[0], id="regenerated"),),
        observation=replace(snapshot.observation, at=later, ev_kwh=24.6,
                            ev_progress={"usable": True, "entity_id": "synthetic", "credited_kwh": 10.6}),
    )
    earned = capture_required_work(replacement, restored)
    assert earned["released_at"] == at.isoformat()
    assert earned["earned_kwh"] == pytest.approx(.6)
    assert capture_required_work(replacement, earned) == earned
    replacement = freeze_execution(replacement, None, {"phase": 1, "ready_at": later.isoformat()})
    replacement = replace(replacement, execution={**replacement.execution, "required_work_reference": earned})
    result = Planner().plan_joint(replacement)
    assert result["valid"], result.get("reason")
    weighted = result["joint_objective"]
    assert weighted["credited_before_snapshot_kwh"] == pytest.approx(.6)
    assert weighted["original_work_release"] == at.isoformat()
    assert 0. < weighted["readiness_reward_eur"] < .0005


def test_required_work_revisions_keep_original_windows_and_trip_return_starts_from_measured_stock():
    snapshot = tiny(hours=1., house=0., ev=24., planning_budget_seconds=8)
    at = snapshot.observation.at
    first_goal = Goal("first", "SYNTHETIC before trip", snapshot.intervals[4].start, 42.)
    later_goal = Goal("later", "SYNTHETIC after trip", snapshot.intervals[-1].end, 42.)
    intervals = tuple(replace(interval, withdrawal_kwh=1.2) if t == 4 else interval
                      for t, interval in enumerate(snapshot.intervals))
    observation = replace(snapshot.observation, connected=True,
                          ev_progress={"usable": True, "entity_id": "synthetic", "credited_kwh": 10.})
    snapshot = replace(snapshot, goals=(first_goal, later_goal), intervals=intervals, observation=observation)
    reference = capture_required_work(snapshot, None)
    assert [item["through_kwh"] for item in reference["tranches"]] == pytest.approx([1.2, 2.4])

    revised_at = snapshot.intervals[1].start
    revised = replace(snapshot, intervals=snapshot.intervals[1:], goals=(
        replace(first_goal, id="regenerated"),
        replace(later_goal, deadline=snapshot.intervals[-2].end, target_soc_percent=43., revision=2)),
        observation=replace(observation, at=revised_at, ev_kwh=24.6,
                            ev_progress={**observation.ev_progress, "credited_kwh": 10.6}))
    changed = capture_required_work(revised, reference)
    assert changed["scope_revision"] == 2
    assert changed["earned_kwh"] == pytest.approx(.6)
    tranches = changed["tranches"]
    assert [item["released_at"] for item in tranches] == [at.isoformat(), at.isoformat(), revised_at.isoformat()]
    assert tranches[1]["reference_deadline"] == later_goal.deadline.isoformat()
    assert tranches[1]["deadline"] != tranches[1]["reference_deadline"]
    assert [item["through_kwh"] for item in tranches] == pytest.approx([1.2, 2.4, 3.])
    assert capture_required_work(revised, changed) == changed
    frozen = freeze_execution(revised, None, {"phase": 1, "ready_at": revised_at.isoformat()})
    frozen = replace(frozen, execution={**frozen.execution, "required_work_reference": changed})
    plan = Planner().plan_joint(frozen)
    assert plan["valid"], plan.get("reason")
    assert plan["joint_objective"]["credited_before_snapshot_kwh"] == pytest.approx(.6)

    departure = replace(revised, observation=replace(revised.observation, connected=False, at=first_goal.deadline))
    closed = capture_required_work(departure, changed)
    assert closed["closed_at"] == first_goal.deadline.isoformat()
    returning = replace(revised, intervals=snapshot.intervals[5:], goals=(later_goal,),
                        observation=replace(observation, at=snapshot.intervals[5].start, ev_kwh=23.4,
                                            ev_state_known=False))
    assert capture_required_work(returning, closed) == closed
    returned = capture_required_work(replace(returning, observation=replace(returning.observation, ev_state_known=True)), closed)
    assert returned["initial_ev_kwh"] == pytest.approx(23.4)
    assert returned["earned_kwh"] == 0.
    assert returned["prior_segment"] == closed
    assert returned["tranches"][0]["through_kwh"] == pytest.approx(1.8)


def test_optional_meter_ev_uses_existing_peak_and_normal_stock_scope():
    snapshot = tiny(hours=.25, house=0., ev=30., ess=2.8, import_eur_kwh=.1, export_eur_kwh=0.,
                    ev_value_eur_kwh=.5, ess_value_eur_kwh=0.)
    result = Planner().plan_joint(snapshot)
    assert result["valid"], result.get("reason")
    assert sum(result["flows"]["grid_ev"]) > 0
    assert result["summary"]["peak_kw"] == snapshot.observation.monthly_peak_kw
    high = replace(snapshot, observation=replace(snapshot.observation, ev_kwh=50.))
    high_result = Planner().plan_joint(high)
    assert high_result["valid"], high_result.get("reason")
    assert sum(high_result["flows"]["grid_ev"]) == 0.
    misallocated = {**result["flows"], "ev_energy": [stock + 20. for stock in result["flows"]["ev_energy"]]}
    assert any("stock authority" in error for error in validate(high, misallocated, joint_routes=True))

def test_admitted_purposeful_ess_export_spends_measured_allowance():
    snapshot = tiny(hours=.25, house=0., ess=5., import_eur_kwh=.3, export_eur_kwh=.2,
                    ess_value_eur_kwh=0., ev_value_eur_kwh=0.)
    at = snapshot.observation.at
    snapshot = freeze_execution(snapshot, None, {"phase": 1, "ready_at": at.isoformat()})
    result = Planner().plan_joint(snapshot)
    admitted, errors = admit(snapshot, result, snapshot.observation, at)
    assert not errors
    control = FastControl(snapshot.capabilities, snapshot.policy)
    command = control.tick(snapshot.observation, at, admitted, 1)
    assert command.ess_kw == pytest.approx(snapshot.capabilities.ac_discharge_kw)
    assert control.ess_export_delivery.power_kw == 0.
    measured = replace(snapshot.observation, ess_power_kw=command.ess_kw)
    step = at + timedelta(seconds=1)
    control.tick(replace(measured, at=step), step, admitted, 1)
    assert control.ess_export_delivery.power_kw == pytest.approx(command.ess_kw)
    assert control.tick(replace(measured, at=step), step, admitted, 2, ess_valid=False).ess_kw == 0.

def reserve_case(*, mandatory_first: bool, solar: bool):
    snapshot = tiny(hours=.25, ev=20., house=1.12, ess=2.7, planning_budget_seconds=8,
                    import_eur_kwh=.3, export_eur_kwh=0., ess_value_eur_kwh=0.,
                    ev_value_eur_kwh=0., automatic_peak_kw=2.5)
    start = snapshot.intervals[0].start
    points = [start + timedelta(minutes=index * 5) for index in range(4)]
    intervals = tuple(Interval(left, right, 1.12, 0., 3. if solar and index == 1 else 0.)
                      for index, (left, right) in enumerate(zip(points, points[1:])))
    deadline = points[1] if mandatory_first else points[-1]
    snapshot = replace(snapshot, intervals=intervals,
                       observation=replace(snapshot.observation, ev_power_kw=1.38),
                       capabilities=replace(snapshot.capabilities, phases=(1,), grid_connection_kw=2.5),
                       goals=(Goal("due", "SYNTHETIC competing EV", deadline, 20.1 / 60 * 100),))
    snapshot = freeze_execution(snapshot, None, {"phase": 1, "ready_at": start.isoformat()})
    used = start - timedelta(hours=2 if solar else 3)
    return replace(snapshot, execution={**snapshot.execution, "ess_reserve_recovery": {
        "used_at": used.isoformat(), "solar_wait_until": (used + timedelta(hours=3)).isoformat(),
    }})


@pytest.mark.parametrize("mandatory_first", [False, True])
def test_due_reserve_refill_moves_flexible_ev_but_protects_an_earlier_hard_deadline(mandatory_first):
    snapshot = reserve_case(mandatory_first=mandatory_first, solar=False)
    plan = Planner().plan_joint(snapshot)
    assert plan["valid"], plan.get("reason")
    flows = plan["flows"]
    target_slot = 1 if mandatory_first else 0
    assert flows["reserve_refill_grid"][target_slot] == pytest.approx(.1, abs=2e-6)
    if mandatory_first:
        assert flows["grid_ev"][0] == pytest.approx(1.38)
        assert flows["reserve_refill_grid"][0] == pytest.approx(0.)
    else:
        assert flows["grid_ev"][0] == pytest.approx(0.)
        assert sum(flows["grid_ev"][1:]) > 0.
    assert plan["summary"]["peak_kw"] == pytest.approx(2.5)
    assert not validate(snapshot, flows, joint_routes=True, exact_ev=True)


def test_reserve_defers_to_expected_solar_and_uses_grid_if_that_pv_disappears():
    snapshot = reserve_case(mandatory_first=False, solar=True)
    solar = Planner().plan_joint(snapshot)
    assert solar["valid"], solar.get("reason")
    assert sum(solar["flows"]["reserve_refill_grid"]) == pytest.approx(0., abs=2e-6)
    assert solar["flows"]["reserve_refill_pv"][1] == pytest.approx(.1, abs=2e-6)
    revision = replace(snapshot, intervals=tuple(replace(i, pv_dc_kw=0.) for i in snapshot.intervals))
    grid = Planner().plan_joint(revision)
    assert grid["valid"], grid.get("reason")
    assert grid["flows"]["reserve_refill_grid"][0] == pytest.approx(.1, abs=2e-6)
    assert revision.execution["ess_reserve_recovery"] == snapshot.execution["ess_reserve_recovery"]

@pytest.mark.parametrize(("mandatory_first", "solar", "ev_goal_met"),
                         [(False, False, False), (True, False, False), (False, True, False), (False, False, True)])
def test_reserve_prefix_seed_requires_a_witness_without_displacing_solar_or_required_ev(
    mandatory_first, solar, ev_goal_met,
):
    snapshot = reserve_case(mandatory_first=mandatory_first, solar=solar)
    if ev_goal_met:
        snapshot = replace(snapshot, goals=(replace(snapshot.goals[0], target_soc_percent=30.),))
    deadline = monotonic() + 5.
    model = JointModel(snapshot, optional=True, joint_routes=True, exact_ev_deadline=deadline)
    stages = []
    blocker, seed = prioritize_refill(model, deadline, stages, seed_seconds=2.)
    assert blocker is None
    if mandatory_first or solar:
        assert seed is None
        assert stages[0]["name"] == ("reserve_solar_feasibility" if solar else "reserve_priority:0")
    else:
        assert seed is not None
        _, result = seed
        assert stages[0]["name"] == "reserve_grid_prefix_seed"
        assert result["flows"]["reserve_refill_grid"][0] == pytest.approx(.1)
        if ev_goal_met:
            assert not any(result["flows"]["one"] + result["flows"]["three"])
        assert not validate(snapshot, result["flows"], joint_routes=True, exact_ev=True)


def test_due_grid_refill_command_clears_when_measured_stock_reaches_automatic_minimum():
    snapshot = reserve_case(mandatory_first=False, solar=False)
    at = snapshot.observation.at
    plan = Planner().plan_joint(snapshot)
    admitted, errors = admit(snapshot, plan, snapshot.observation, at)
    assert not errors
    control = FastControl(snapshot.capabilities, snapshot.policy)
    request = control.tick(snapshot.observation, at, admitted, 1)
    assert request.ess_kw < -.5
    later = at + timedelta(seconds=1)
    restored = replace(snapshot.observation, at=later, ess_kwh=snapshot.capabilities.ess_automatic_kwh,
                       ess_power_kw=request.ess_kw)
    assert control.tick(restored, later, admitted, 1).ess_kw == pytest.approx(0., abs=2e-5)
