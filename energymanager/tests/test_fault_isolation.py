"""Synthetic device faults and household admission, without live HA or hardware."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from time import monotonic

from test_ev_faults import installation
from test_first_slice import tiny
from test_goe import ChargerFixture

from energymanager.control import Command
from energymanager.domain import Goal
from energymanager.goe import GoEControl
from energymanager.publication import admit, check_execution_context
from energymanager.v6.capture import capture


async def test_fault_replaces_calculation_and_admits_independent_schedule(tmp_path):
    app, _, manager, clock = installation(tmp_path, reboot="")
    at = tiny().observation.at
    goal = Goal("morning", "SYNTHETIC deadline", at + timedelta(minutes=45), 50.)
    snap = tiny(hours=168, goals=(goal,), planning_budget_seconds=20)
    clock[0] = at
    app.snapshot, app.policy, app.goals = snap, snap.policy, snap.goals
    app.observation = replace(snap.observation, ev_power_kw=1.38)
    f = ChargerFixture()
    f.at = at
    f.set("heartbeat", 12)
    f.refresh(0, heartbeat=False)
    app.actuator.charger = f.readings
    control = app.actuator.goe_control = GoEControl(app.actuator, f.readings)
    app.actuator.clock = app.now
    app.ev_valid = app.ess_valid = True
    task = dict(id="synthetic-wash", revision=1, program="synthetic", idle_w=5,
                ready_at=(at + timedelta(minutes=5)).isoformat(),
                deadline=(at + timedelta(minutes=20)).isoformat(), started_at=None,
                mean_duration_seconds=300, points=[dict(seconds=0, power_w=400), dict(seconds=300, power_w=0)])
    app.appliance_runs.saved["run"] = dict(task, phase="queued")
    app.appliance_runs.context = lambda: task
    before = app.build_snapshot()
    old_id = app.planning_request_id

    command = Command(app.revision, None, at, 0, 0, 1, 0, 0, "SYNTHETIC")
    control.fault(command, app.observation, "SYNTHETIC Ford fault")
    control.pending["force"] = 1, at - timedelta(seconds=4)
    request = app.planning_request_id
    assert request != old_id and not app.admission_current(before, None)
    assert app.control_permissions(at)[:2] == (False, True)
    await manager.step()
    assert manager.current["status"] == "unresolved" and request == app.planning_request_id
    app.requested.clear()
    isolated = app.build_snapshot()
    assert isolated.goals == (goal,) and isolated.observation.ev_state_known
    frozen = capture(isolated, request, monotonic())
    assert not frozen.observation.ev_state_known and frozen.observation.ev_power_kw == 1.38
    assert not isolated.execution["charger"].get("pending")
    try:
        result = await app.engine.calculate(isolated, request, monotonic() + 20, lambda _: None)
        assert result["valid"], result.get("reason")
        check_execution_context(isolated, isolated, result)
        assert result["goals"][0]["id"] == goal.id and result["goals"][0]["shortfall_kwh"] is None
        assert not any(result["flows"]["ev_kw"]) and not any(c["amps"] for c in result["commands"])
        assert result["flows"]["ess_energy"]
        assert result["appliance"]["id"] == task["id"]
        assert max(row["dishwasher_kw"] for row in result["intervals"]) > .3
        control.pending["force"] = 1, at
        plan, errors = admit(isolated, result, app.observation, at, charger=app.charger_at(at))
        assert not errors and not app.transition_errors(isolated, plan, at)
        app.update_issues(plan)
        assert app.store.get("issues")[f"{goal.id}:{goal.revision}"]["progress_cause"] == "ev_fault"
        assert admit(isolated, result, replace(app.observation, quality="stale"), at)[1]
        bad = dict(result, commands=[dict(result["commands"][0], amps=6)])
        assert "EV work during charging fault" in admit(isolated, bad, app.observation, at, checked=True)[1]
        assert await app.record_admission(isolated, plan, monotonic()+20, None)
        manager.acknowledge(manager.current["id"])
        assert not app.admission_current(isolated, None)
        assert app.planning_request_id != request
        assert capture(app.build_snapshot(), app.planning_request_id, monotonic()).observation.ev_state_known
        assert app.goals == (goal,)
    finally:
        await asyncio.gather(*app.protective_tasks)
        await app.worker.close()
        app.store.close()
