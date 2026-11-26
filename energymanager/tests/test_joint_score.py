"""Calibration cases for the single scalar on the restricted offline joint model."""

from dataclasses import replace
from datetime import timedelta

import pytest

from datetime import timedelta

from energymanager.domain import Goal, Interval
from energymanager.execution import freeze_execution
from energymanager.joint_score import COST_SCALE, JointScore
from energymanager.optimization import JointModel
from energymanager.planner import Planner
from energymanager.validation import validate
from test_first_slice import tiny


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
    snapshot = tiny(hours=.5, house=0., ev=24., ess=5., import_eur_kwh=.5, export_eur_kwh=0., ess_value_eur_kwh=0.)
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
    assert weighted["event_readiness_reward_eur"] < .00021
    assert weighted["event_readiness_reward_eur"] > 0.
