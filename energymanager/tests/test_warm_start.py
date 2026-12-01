from dataclasses import replace
from datetime import timedelta
from time import monotonic

import pytest

from energymanager.domain import Goal
from energymanager.execution import freeze_execution
from energymanager.joint_score import JointScore
from energymanager.optimization import JointModel, LinearModel
from energymanager.validation import validate
from test_first_slice import tiny


def purchase_case(kind, prefix=.2):
    house = 6. if kind == "house_only" else 4.5 if kind == "scoped_grant" else .5
    snapshot = tiny(hours=.25, house=house, pv=3. if kind == "ev_induced" else 0., automatic_peak_kw=3.5)
    start = snapshot.intervals[0].start + timedelta(minutes=2)
    intervals = (replace(snapshot.intervals[1], start=start), *snapshot.intervals[2:])
    observation = replace(snapshot.observation, at=start, quarter_import_kwh=prefix)
    goals = ()
    if kind == "scoped_grant":
        goals = tuple(
            Goal(name, f"SYNTHETIC {name} peak grant", intervals[-1].end, 40.05,
                 approval_state="granted", approval_revision=1, revision=1, approved_peak_kw=ceiling)
            for name, ceiling in (("lower", 4.), ("higher", 7.))
        )
    snapshot = freeze_execution(
        replace(snapshot, observation=observation, intervals=intervals, goals=goals), None, {"phase": 1},
    )
    ev = kind in {"ev_induced", "ev_direct", "scoped_grant"}
    commands = [(1, 6) if ev else (0, 0), *[(0, 0)] * (len(intervals) - 1)]
    model = JointModel(snapshot, optional=True, joint_routes=True,
                       exact_ev_deadline=monotonic() + 3, ev_commands=commands)
    fixed = {"grid_house": house, "pv_store": 0., "pv_store_mode": float(kind == "ess_induced")}
    if kind == "ev_induced":
        fixed["grid_ev"] = 0.
    for t in range(len(intervals)):
        for name, value in fixed.items():
            model.linear.equality([(model.linear.variables[name][t], 1.)], value)
        if kind != "ess_direct" or t != 0:
            model.linear.equality([(model.linear.variables["grid_store"][t], 1.)], 0.)
    if kind == "ess_direct":
        model.linear.equality([(model.linear.variables["grid_store"][0], 1.)], .5)
    return model


@pytest.mark.parametrize(
    ("kind", "ev_control", "ess_control"),
    [("ev_induced", 1., 0.), ("ess_induced", 0., 1.), ("ev_direct", 1., 0.), ("ess_direct", 0., 1.),
     ("house_only", 0., 0.), ("scoped_grant", 1., 0.)],
)
def test_quarter_controls_preserve_effective_seed_feasibility(kind, ev_control, ess_control):
    model = purchase_case(kind)
    result = model.run(3., objective={}, capture_seed=True)
    assert result["feasible"], result
    native, canonical = result["native_values"], result["values"]
    audit = result["seed_matrix_audit"]
    assert audit["native"]["feasible"] and audit["canonical"]["feasible"], audit
    assert not validate(model.snapshot, result["flows"], joint_routes=True, exact_ev=True)
    v = model.linear.variables
    quarter = next(iter(model.quarters))
    ev = v[f"quarter_control_grid_ev_{quarter}"][0]
    ess = v[f"quarter_control_grid_store_{quarter}"][0]
    assert (canonical[ev], canonical[ess]) == (ev_control, ess_control)
    if kind in {"ev_induced", "ess_induced", "scoped_grant"}:
        old = canonical.copy()
        if kind == "ev_induced":
            assert not any(native[i] for i in v["grid_ev"])
            assert native[v["induced_grid_ev"][0]] > 0.
            old[ev] = 0.
        elif kind == "ess_induced":
            assert not any(native[i] for i in (*v["grid_store"], *v["pv_store"]))
            assert native[v["pv_store_mode"][0]] == 1.
            old[ess] = 0.
        else:
            lower = v[f"quarter_grant_{quarter}_lower"][0]
            higher = v[f"quarter_grant_{quarter}_higher"][0]
            assert (native[lower], native[higher]) == (canonical[lower], canonical[higher]) == (0., 1.)
            old[lower], old[higher] = 1., 0.
        rejected = model.linear.audit_seed(native, old)["canonical"]
        assert rejected["failing_rows"] and not rejected["failing_bounds"] and not rejected["failing_integers"]


@pytest.mark.parametrize("kind", ["ev_induced", "ess_induced", "ev_direct", "ess_direct"])
def test_controlled_purchases_respect_measured_quarter_prefix(kind):
    model = purchase_case(kind, prefix=.8)
    result = model.run(3., objective={}, capture_seed=True)
    assert not result["feasible"] and result["status"] == "Infeasible"


def test_native_start_matches_semantics_and_highs_completes_it(monkeypatch, tmp_path):
    seed = purchase_case("ev_induced")
    primary = JointModel(seed.snapshot, optional=True, joint_routes=True, exact_ev_deadline=monotonic() + 3)
    seed_vars, primary_vars = seed.linear, primary.linear
    first = seed_vars.variable("repeated", 1, upper=4., scope=("first",))[0]
    second = seed_vars.variable("repeated", 1, upper=3., scope=("second",))[0]
    primary_second = primary_vars.variable("repeated", 1, upper=3., scope=("second",))[0]
    primary_first = primary_vars.variable("repeated", 1, upper=4., scope=("first",))[0]
    seed_vars.variable("ambiguous", 1)
    seed_vars.variable("ambiguous", 1)
    ambiguous = primary_vars.variable("ambiguous", 1)[0]
    variation = seed_vars.variables["variation"][0]
    seed_result = seed.run(3., objective={variation: -1., first: -1., second: -1.}, capture_seed=True)
    assert seed_result["feasible"] and seed_result["seed_matrix_audit"]["canonical"]["feasible"]
    native = seed_result["native_values"]
    assert variation in seed_result["seed_matrix_audit"]["changed_columns"]
    hint = primary.partial_start_from(seed, native)
    target_variation = primary_vars.variables["variation"][0]
    assert hint[target_variation] == native[variation] != seed_result["values"][variation]
    assert hint[primary_first] == 4. and hint[primary_second] == 3.
    assert ambiguous not in hint
    command = ("_ev_command", 0, 1, 6)
    seed_command, = seed_vars.hint_groups[command]
    primary_command, = primary_vars.hint_groups[command]
    assert hint[primary_command] == native[seed_command] == 1.
    unmatched, = primary_vars.hint_groups[("_ev_command", 0, 0, 0)]
    assert unmatched not in hint
    assert "_ev_arc" not in {key[0] for key in seed_vars.hint_groups}

    log_path = tmp_path / "highs.log"
    solver = LinearModel.solver

    def log_solver(linear):
        highs = solver(linear)
        highs.setOptionValue("log_to_console", False)
        highs.setOptionValue("log_file", str(log_path))
        highs.setOptionValue("output_flag", True)
        return highs

    monkeypatch.setattr(LinearModel, "solver", log_solver)
    score = JointScore(primary)
    result = primary.run(3., objective=score.coefficients, partial_warm=hint)
    assert result["hint_submission"] == {"columns": len(hint), "api_status": "kOk"}
    assert "MIP start solution is feasible" in log_path.read_text(encoding="utf-8")
    assert result["feasible"]
    assert not validate(primary.snapshot, result["flows"], joint_routes=True, exact_ev=True)


def test_seed_audit_includes_effective_extra_rows_and_keeps_native_witness():
    model = purchase_case("ev_induced")
    variation = model.linear.variables["variation"][0]
    result = model.run(3., objective={}, bounds=[({variation: -1.}, -4.)], capture_seed=True)
    audit = result["seed_matrix_audit"]
    assert audit["native"]["feasible"] and not audit["canonical"]["feasible"]
    assert audit["canonical"]["failing_rows"] == [len(model.linear.row_lower) - 1]
    assert result["values"] == result["native_values"]


def test_compatibility_witness_keeps_rounding_for_positive_submicro_kwh_deficit():
    snapshot = tiny(hours=.25, pv=4., house=0.)
    target = snapshot.observation.ev_kwh + 5e-7
    goal = Goal("tiny-deficit", "SYNTHETIC tiny deficit", snapshot.intervals[-1].end, target * 100 / 60)
    model = JointModel(replace(snapshot, goals=(goal,)), relaxed_service=True)
    linear, columns = model.linear, model.linear.variables
    linear.equality([(model.goal_slack[goal.id], 1.)], 0.)
    linear.equality([(columns["amps_one"][0], 1.)], 6.)
    result = model.run(3., objective={})
    assert result["feasible"] and linear.accepts(result["values"], tolerance=1e-7)
    zero, goal_witness = columns["service_energy_witness"]
    assert (result["values"][zero], result["values"][goal_witness]) == (0., 1.)


def test_compatibility_start_indicator_uses_modeled_observation_boundary():
    snapshot = tiny(hours=.25, pv=4., house=0.)
    snapshot = replace(snapshot, observation=replace(snapshot.observation, ev_power_kw=.1))
    model = JointModel(snapshot, optional=True)
    linear, columns = model.linear, model.linear.variables
    for t, column in enumerate(columns["amps_one"]):
        linear.equality([(column, 1.)], 6. if t == 0 else 0.)
        linear.equality([(columns["amps_three"][t], 1.)], 0.)
    result = model.run(3., objective={})
    assert result["feasible"] and linear.accepts(result["values"], tolerance=1e-7)
    assert result["values"][columns["start"][0]] == 0.


def test_compatibility_keeps_or_reconstructs_a_sufficient_scoped_grant():
    snapshot = replace(purchase_case("scoped_grant").snapshot, execution=None, hold_until=None)
    model = JointModel(snapshot, optional=True)
    linear, columns = model.linear, model.linear.variables
    for t, column in enumerate(columns["amps_one"]):
        linear.equality([(column, 1.)], 6. if t == 0 else 0.)
        linear.equality([(columns["amps_three"][t], 1.)], 0.)
        linear.equality([(columns["grid_house"][t], 1.)], 4.5)
        linear.equality([(columns["grid_store"][t], 1.)], 0.)
    result = model.run(3., objective={})
    assert result["feasible"] and linear.accepts(result["values"], tolerance=1e-7)
    restored = model.warm_from(result["flows"])
    assert linear.accepts(restored, tolerance=1e-7)
    quarter = next(iter(model.quarters))
    lower = columns[f"quarter_grant_{quarter}_lower"][0]
    higher = columns[f"quarter_grant_{quarter}_higher"][0]
    assert (restored[lower], restored[higher]) == (0., 1.)
