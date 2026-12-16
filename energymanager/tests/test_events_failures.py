import asyncio
from dataclasses import replace
from time import monotonic

import pytest

from energymanager.control import Command, FakeActuator
from energymanager.domain import Goal, Observation
from energymanager.forecasts import demo_snapshot
from energymanager.planner import Planner
from energymanager.service import Application
from energymanager.store import Store
from test_first_slice import tiny,week


class ProtectiveActuator(FakeActuator):
    """Signal delivery of the revocation command through the real control path."""

    def __init__(self) -> None:
        super().__init__()
        self.dispatched = asyncio.Event()

    async def apply(self, command: Command, generation: int, observation: Observation) -> None:
        await super().apply(command, generation, observation)
        if command.generation == generation and command.reason.startswith("Affected instruction revoked:"):
            self.dispatched.set()


def test_timeout_and_malformed_solution_are_not_infeasibility(monkeypatch):
    from energymanager.v6.planning import Outcome
    from energymanager.publication import check_execution_context
    s=week(tiny())
    planner=Planner()
    async def timeout(*args,**kwargs):
        return Outcome("cutoff",None,{})
    monkeypatch.setattr(planner.runtime,"plan",timeout)
    result=planner.plan(s)
    assert not result["valid"] and result["status"]=="cutoff" and not result.get("proposal")
    result.update(valid=True,status="verified")
    with pytest.raises((KeyError,ValueError)):
        check_execution_context(s,s,result)


async def test_real_solve_does_not_block_control_and_disconnect_cannot_be_resurrected(tmp_path):
    # This first solve only supplies the prior plan. Its search must not
    # depend on fitting worker startup and verification into three seconds.
    short = tiny(hours=2, ev=24, house=0.4)
    goal = Goal("charge", "Charge", short.intervals[-1].end, 45)
    prior = week(replace(short, goals=(goal,)))
    accepted = await asyncio.to_thread(Planner().plan, prior)
    assert accepted["valid"], (accepted["status"], accepted["seconds"], accepted["stages"][-3:])
    assert accepted["status"] == "verified"
    assert any(power > 0 for power in accepted["flows"]["ev_kw"])
    accepted["adopted_at"] = short.observation.at.isoformat()
    full = demo_snapshot(
        start=short.observation.at,
        policy=replace(short.policy, planning_budget_seconds=4, control_period_seconds=0.02),
        goals=(),
    )
    store = Store(tmp_path / "events.sqlite")
    app = Application(store, policy=full.policy, snapshot=full)
    actuator = ProtectiveActuator()
    app.actuator = actuator
    app.accepted = accepted
    app.ev_valid = app.ess_valid = True
    await app.start()
    try:
        end = monotonic() + 2
        while app.status != "planning" and monotonic() < end:
            await asyncio.sleep(0.01)
        assert app.status == "planning"
        await asyncio.sleep(0.05)
        app.observe(replace(app.observation, connected=False, at=app.now()))
        disconnect_revision = app.revision
        # Observe dispatch itself; an unrelated sleep also measures shared-runner scheduling delays.
        await asyncio.wait_for(actuator.dispatched.wait(), timeout=2)
        assert app.status == "planning"
        assert not store.decisions(), "Protective control must precede completion of the real solve"
        assert not app.ev_valid
        assert app.ess_valid
        assert app.last_command["ev_kw"] == 0
        assert app.last_command["generation"] == disconnect_revision
        assert app.response_seconds
        end = monotonic() + 8
        while monotonic() < end and not any(e["kind"] == "planning_cancelled" for e in store.events()):
            await asyncio.sleep(0.05)
        assert any(e["kind"] == "planning_cancelled" for e in store.events())
        assert not app.ev_valid
    finally:
        await app.close()
        store.close()


def test_oversized_trip_keeps_post_return_state_unknown():
    s = tiny(hours=4, ev=60, house=0, planning_budget_seconds=10)
    trip = Goal(
        "external",
        "Long trip",
        s.intervals[11].end,
        kind="trip",
        distance_km=450,
        return_at=s.intervals[23].end,
    )
    after = Goal("after", "Goal after external charging", s.intervals[-1].end, 70)
    from energymanager.forecasts import apply_requirements

    goals = (trip, after)
    s = replace(
        s,
        goals=goals,
        intervals=apply_requirements(s.intervals, goals, s.observation, s.capabilities, s.policy),
    )
    result = Planner().plan(week(s))
    assert result["valid"], result
    assert result["goals"][0]["external_charging_required"]
    assert result["goals"][1]["stock_kwh"] is None
    assert result["goals"][1]["status"] == "unknown"
    assert not result["flows"]["ev_energy"][-1]
    assert sum(result["flows"]["ev_import_kw"]) == pytest.approx(0)
    assert all(i["available"] is False for i in result["intervals"] if i["start"]>=trip.deadline.isoformat())
