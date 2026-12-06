"""Synthetic workers and local HTTP only; never installation inputs or actuators."""

import asyncio
import os
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from multiprocessing import active_children
from threading import Event
from time import monotonic, sleep

import pytest
from aiohttp.test_utils import TestClient, TestServer

from energymanager import __version__, planner as planner_module, service as service_module, store as store_module
from energymanager.domain import Snapshot, json_data
from energymanager.execution import freeze_execution
from energymanager.planner import Planner, plan_default_snapshot, plan_joint_snapshot, plan_snapshot
from energymanager.service import Application
from energymanager.store import StorageUnavailable, Store
from energymanager.validation import validate
from energymanager.web import create_web
from energymanager.worker import PlanningOverrun, PlanningWorker
from test_first_slice import tiny


@pytest.mark.parametrize("budget", [45, 180, 600])
def test_configured_budget_reaches_joint_model_and_primary_search(monkeypatch, budget):
    clock = [1000.]
    monkeypatch.setattr(planner_module, "monotonic", lambda: clock[0])
    snapshot = tiny(hours=.25, planning_budget_seconds=budget)
    deadline = clock[0] + budget
    clock[0] += 5.  # Snapshot and worker startup have already consumed time.

    class Model:
        exact_ev = False
        months = [1]

        def __init__(self, _snapshot, *, optional, joint_routes, exact_ev_deadline):
            assert optional and joint_routes
            assert exact_ev_deadline == deadline
            clock[0] += 4.

        def run(self, allowance, **options):
            assert allowance == pytest.approx(budget - 9.25)
            return {"status": "Synthetic timeout", "feasible": False}

    score = type("SyntheticScore", (), {"coefficients": {}, "readiness_offset_eur": 0.})
    monkeypatch.setattr(planner_module, "JointModel", Model)
    monkeypatch.setattr(planner_module, "JointScore", lambda _: score)
    result = plan_default_snapshot(json_data(snapshot), wall_deadline=deadline)
    assert result["status"] == "unresolved" and result["planning_route"] == "v5_ordinary"


@pytest.mark.parametrize("budget, expiry", [(45, "snapshot"), (45, None), (180, None), (600, None),
                                           (180, "validation"), (600, "archive"), (180, "activation")])
async def test_one_request_budget_controls_admission_and_reporting(tmp_path, monkeypatch, budget, expiry):
    started = 1000.
    clock = [started]
    monkeypatch.setattr(service_module, "monotonic", lambda: clock[0])
    monkeypatch.setattr(store_module, "monotonic", lambda: clock[0])
    store = Store(tmp_path / "synthetic-budget.sqlite")
    snapshot = tiny(hours=.25, planning_budget_seconds=budget)
    previous = {"id": "synthetic-previous"}
    store.record(snapshot, previous, "accepted")
    app = Application(store, policy=snapshot.policy, snapshot=snapshot, demo=False)
    request = app.request_plan("synthetic_budget")["planning_activity"]
    request_id = request["request_id"]
    assert request["budget_seconds"] == budget
    deadline = started + budget

    def build_snapshot():
        assert app.planning_activity["state"] == "calculating"
        clock[0] = deadline if expiry == "snapshot" else started + 7.
        return snapshot

    async def calculate(frozen, identity, cutoff):
        assert frozen.policy.planning_budget_seconds == budget
        assert identity == request_id and cutoff == deadline
        # A subsequent runtime policy change cannot relabel a running request.
        app.policy = replace(app.policy, planning_budget_seconds=23)
        assert app.state()["planning_activity"]["budget_seconds"] == budget
        clock[0] = deadline - 5.
        return {"id": "synthetic-new", "valid": True, "planning_route": "v5_ordinary", "flows": {},
                "goals": [], "reasons": []}

    checks = []

    def admit(frozen, result, *_args, **_kwargs):
        assert frozen == snapshot
        checks.append(clock[0])
        clock[0] = deadline if expiry == "validation" and len(checks) == 2 else clock[0] + 1.
        return {**result, "admission": {"passed": True}}, []

    record_admission = store.record_admission

    def archive(frozen, result, cutoff, current):
        assert cutoff == deadline and len(checks) == 1
        disposition = record_admission(frozen, result, cutoff, current)
        assert disposition == "adoption_candidate"
        if expiry == "archive":
            clock[0] = deadline  # The application buffers a durable archive acknowledgement.
        return disposition

    activate_admission = store.activate_admission

    def activate(frozen, result, current):
        assert len(checks) == 2
        if expiry == "activation":
            clock[0] = deadline
        return activate_admission(frozen, result, current)

    async def stop(_reason=None):
        app.shutdown = True

    monkeypatch.setattr(app, "build_snapshot", build_snapshot)
    monkeypatch.setattr(app, "calculate_plan", calculate)
    monkeypatch.setattr(service_module, "admit", admit)
    monkeypatch.setattr(store, "record_admission", archive)
    monkeypatch.setattr(store, "activate_admission", activate)
    monkeypatch.setattr(app, "notify_permission_issues", stop)
    monkeypatch.setattr(app, "planning_retry_failed", stop)
    try:
        await asyncio.wait_for(app.planning_loop(), 2)
        assert app.planning_activity["budget_seconds"] == budget
        events = {event["kind"]: event["body"] for event in store.events()}
        assert events["planning_requested"]["request_id"] == request_id
        assert events["planning_requested"]["budget_seconds"] == budget
        if expiry:
            assert app.status == "planning_overrun"
            assert app.accepted == store.get("accepted") == previous
            assert store.decision("synthetic-new") is None
            assert events["planning_overrun"]["request_id"] == request_id
            assert events["planning_overrun"]["budget_seconds"] == budget
        else:
            assert app.status == "ready"
            assert app.accepted == store.get("accepted")
            saved = store.decision("synthetic-new")
            assert saved["result"]["planning_request"] == {"request_id": request_id, "budget_seconds": budget}
            assert saved["snapshot"]["policy"]["planning_budget_seconds"] == budget
    finally:
        store.close()


def synthetic_calculation(data, progress, *, wall_deadline=None, on_checked=None):
    if data.get("stall_after_checked"):
        assert on_checked is not None

        def stall(witness):
            on_checked(witness)
            progress("checked_before_stall")
            sleep(30)

        plan = plan_joint_snapshot if data.get("v5") else plan_snapshot
        return plan(data["snapshot"], progress, wall_deadline=wall_deadline, on_checked=stall)
    progress("synthetic_started")
    if data.get("crash"):
        os._exit(7)  # Deliberately crash only this synthetic child process.
    if data.get("error"):
        raise ValueError("SYNTHETIC solver failure")
    sleep(data.get("seconds", 0))
    return {"synthetic": True, "pid": os.getpid()}


async def test_real_spawn_cancellation_reaps_child_and_allows_fresh_work():
    worker = PlanningWorker(synthetic_calculation)
    started = asyncio.Event()
    work = asyncio.create_task(worker.run({"seconds": 30}, lambda _: started.set()))
    await asyncio.wait_for(started.wait(), 10)
    pid = worker.process.pid
    work.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(work, 5)
    assert pid not in {child.pid for child in active_children()}
    assert worker.process is None
    result = await asyncio.wait_for(worker.run({}, lambda _: None), 10)
    assert result["synthetic"] and result["pid"] != pid
    assert worker.process is None


@pytest.mark.parametrize("v5", [False, True])
async def test_request_deadline_reaps_overrunning_worker_and_retains_accepted_plan(tmp_path, monkeypatch, v5):
    snapshot = tiny(hours=.25 if v5 else 1.)
    if v5:
        at = snapshot.intervals[0].start
        snapshot = freeze_execution(snapshot, None, {"phase": 1, "ready_at": at.isoformat()})
    app = Application(Store(tmp_path / "synthetic.sqlite"), snapshot=snapshot)
    app.accepted = {"id": "synthetic-existing"}
    worker = app.worker = PlanningWorker(synthetic_calculation)
    worker_started = asyncio.Event()
    children_before = {child.pid for child in active_children()}

    async def calculate(current, request_id, deadline):
        return await worker.run({"stall_after_checked": True, "snapshot": json_data(current), "v5": v5},
                                lambda stage: worker_started.set() if stage == "checked_before_stall" else None,
                                deadline=deadline)

    monkeypatch.setattr(app, "calculate_plan", calculate)
    with pytest.raises(PlanningOverrun):
        await app.run_calculation(snapshot, monotonic() + 5)
    assert worker_started.is_set()
    assert worker.process is None
    assert {child.pid for child in active_children()} == children_before
    assert app.accepted == {"id": "synthetic-existing"}
    witness = worker.checked_candidate
    assert witness and witness["validation"]["passed"]
    if v5:
        assert witness["validation"]["scope"] == "joint_primary_incumbent"
    await app.planning_overrun(snapshot, "Synthetic overrun")
    archive = app.store.decision(witness["id"])
    assert archive["disposition"] == "expired_candidate"
    assert archive["result"] == witness
    assert not validate(Snapshot.from_dict(archive["snapshot"]), archive["result"]["flows"],
                        joint_routes=v5, exact_ev=v5)
    assert not app.store.get("accepted")
    assert (await worker.run({}, lambda _: None))["synthetic"]
    assert worker.checked_candidate is None


@pytest.mark.parametrize("after_commit", [False, True])
async def test_late_candidate_archive_keeps_previous_durable_authority(tmp_path, monkeypatch, after_commit):
    path = tmp_path / "deadline-archive.sqlite"
    store = Store(path)
    snapshot = tiny(hours=.25)
    at = snapshot.intervals[0].start
    snapshot = freeze_execution(snapshot, None, {"phase": 1, "ready_at": at.isoformat()})
    checked = plan_joint_snapshot(json_data(snapshot))
    assert checked["valid"]
    previous = {**checked, "id": "previous"}
    store.record(snapshot, previous, "accepted")
    app = Application(store, snapshot=snapshot)
    loop = asyncio.get_running_loop()
    inserted, finished = asyncio.Event(), asyncio.Event()
    release = Event()
    original_writer = store.decision_writer
    original_admission = store.record_admission
    candidate_ids = []

    @contextmanager
    def stalled_writer(timeout):
        with original_writer(timeout) as connection:
            def stall_after_insert(operation):
                if not after_commit and operation.startswith("INSERT INTO decisions") and not release.is_set():
                    loop.call_soon_threadsafe(inserted.set)
                    assert release.wait(4)
            connection.set_trace_callback(stall_after_insert)
            yield connection

    def record(*args):
        candidate_ids.append(args[1]["id"])
        try:
            disposition = original_admission(*args)
            if after_commit:
                assert disposition == "adoption_candidate"
                loop.call_soon_threadsafe(inserted.set)
                assert release.wait(4)
            return disposition
        finally:
            loop.call_soon_threadsafe(finished.set)

    monkeypatch.setattr(store, "decision_writer", stalled_writer)
    monkeypatch.setattr(store, "record_admission", record)
    task = asyncio.create_task(app.record_admission(snapshot, checked, monotonic() + .4, None))
    try:
        await asyncio.wait_for(inserted.wait(), 1.)
        assert not await asyncio.wait_for(task, 1.)
        assert app.status == "planning_overrun"
        assert not finished.is_set()
        assert app.accepted["id"] == previous["id"]
        assert store.get("accepted")["id"] == previous["id"]
    finally:
        release.set()
        await asyncio.wait_for(finished.wait(), 4.)
    store.close()
    reopened = Store(path)
    assert reopened.get("accepted")["id"] == previous["id"]
    expired = reopened.decision(candidate_ids[0])
    assert expired["disposition"] == ("adoption_candidate" if after_commit else "expired")
    assert expired["result"] == {**checked, "id": candidate_ids[0], "candidate_for": checked["id"]}
    reopened.close()


@pytest.mark.parametrize("commits", [False, True])
async def test_lost_activation_acknowledgement_can_recover_durable_authority(tmp_path, monkeypatch, commits):
    path = tmp_path / "activation-ack.sqlite"
    store = Store(path)
    snapshot = tiny(hours=.25)
    at = snapshot.intervals[0].start
    snapshot = freeze_execution(snapshot, None, {"phase": 1, "ready_at": at.isoformat()},
                                carry_ev_acknowledgements=True)
    checked = plan_joint_snapshot(json_data(snapshot))
    assert checked["valid"]
    previous = {**checked, "id": "previous"}
    store.record(snapshot, previous, "accepted")
    app = Application(store, snapshot=snapshot)
    activate = store.activate_admission
    activity = []

    def lost_ack(*args):
        activity.append(args[1]["activation"])
        if commits:
            assert activate(*args)
        raise StorageUnavailable("SYNTHETIC lost activation acknowledgement")

    monkeypatch.setattr(store, "activate_admission", lost_ack)
    assert await app.record_admission(snapshot, checked, monotonic() + 2., None) is commits
    store.close()
    reopened = Store(path)
    accepted = reopened.get("accepted")
    assert accepted == (checked if commits else previous)
    staged = reopened.decision(activity[0]["candidate_id"])
    assert staged["disposition"] == "adoption_candidate"
    assert staged["result"]["candidate_for"] == checked["id"]
    assert bool(reopened.decision(checked["id"])) is commits
    if commits:
        assert accepted["admission"]["passed"] and accepted["activation"] == activity[0]
    reopened.close()


async def test_superseding_pending_archive_keeps_replacement_and_prior_authority(tmp_path, monkeypatch):
    store = Store(tmp_path / "synthetic-superseded-archive.sqlite")
    snapshot = tiny(hours=.25, planning_budget_seconds=600)
    previous = {"id": "synthetic-previous"}
    store.record(snapshot, previous, "accepted")
    app = Application(store, policy=snapshot.policy, snapshot=snapshot)
    loop = asyncio.get_running_loop()
    archiving, finished = asyncio.Event(), asyncio.Event()
    release = Event()
    original_archive = store.record_admission
    staged = []

    def pending_archive(frozen, candidate, deadline, current):
        loop.call_soon_threadsafe(archiving.set)
        try:
            assert release.wait(5)
            staged.append(candidate["id"])
            return original_archive(frozen, candidate, deadline, current)
        finally:
            loop.call_soon_threadsafe(finished.set)

    monkeypatch.setattr(store, "record_admission", pending_archive)
    candidate = {"id": "synthetic-new", "flows": {}}
    pending = asyncio.create_task(app.record_admission(snapshot, candidate, monotonic() + 600, None))
    try:
        try:
            await asyncio.wait_for(archiving.wait(), 2)
            replacement = app.request_plan("synthetic_manual", restart=True)["planning_activity"]
            assert not await asyncio.wait_for(pending, 2)
            assert not finished.is_set()
            assert app.planning_activity["request_id"] == replacement["request_id"]
            assert app.planning_activity["budget_seconds"] == 600
        finally:
            release.set()
            await asyncio.wait_for(finished.wait(), 5)
        assert store.decision(staged[0])["disposition"] == "rejected_stale"
        assert store.decision(candidate["id"]) is None
        assert app.accepted == store.get("accepted") == previous
    finally:
        store.close()


async def test_superseded_generation_cannot_commit_activation(tmp_path, monkeypatch):
    store = Store(tmp_path / "superseded-activation.sqlite")
    snapshot = tiny(hours=.25)
    at = snapshot.intervals[0].start
    snapshot = freeze_execution(snapshot, None, {"phase": 1, "ready_at": at.isoformat()})
    checked = plan_joint_snapshot(json_data(snapshot))
    assert checked["valid"]
    store.record(snapshot, {**checked, "id": "previous"}, "accepted")
    app = Application(store, snapshot=snapshot)
    loop = asyncio.get_running_loop()
    authorizing = asyncio.Event()
    release = Event()
    activate = store.activate_admission

    def stalled_activation(*args):
        loop.call_soon_threadsafe(authorizing.set)
        assert release.wait(4)
        return activate(*args)

    monkeypatch.setattr(store, "activate_admission", stalled_activation)
    pending = asyncio.create_task(app.record_admission(snapshot, checked, monotonic() + 2., None))
    try:
        await asyncio.wait_for(authorizing.wait(), 1.)
        app.request_plan("synthetic-replacement")
    finally:
        release.set()
    assert not await asyncio.wait_for(pending, 2.)
    assert store.get("accepted")["id"] == "previous"
    assert store.decision(checked["id"]) is None
    assert any(row["disposition"] == "adoption_candidate" for row in store.decisions())
    store.close()


@pytest.mark.parametrize("mode", ["manual", "manual_advisory", "bosch", "bosch_conflict"])
async def test_default_worker_publishes_ordinary_and_guarded_routes(tmp_path, monkeypatch, mode):
    from datetime import timedelta
    from test_appliance_planning import task
    from test_ev_feedback import confirm, goal, manual_update
    from test_ev_progress import C, P, update
    from test_manual_planning import context
    from energymanager.ev_progress import EVProgress

    if mode == "manual_advisory":
        store, _, snapshot = context(tmp_path)
        # This worker test requires a checked advisory. The planner tests cover exhausted budgets.
        snapshot = replace(snapshot, policy=replace(snapshot.policy, planning_budget_seconds=10))
    elif mode == "manual":
        store = Store(tmp_path / "manual.sqlite")
        progress = EVProgress(store)
        update(progress, 0, 100)
        requirement = confirm(progress, soc=49.9, g=goal(3600))
        observation = manual_update(progress, 0, 100, requirement)
        base = tiny(hours=1)
        shift = observation.at - base.observation.at
        snapshot = replace(base, observation=observation, capabilities=replace(C, phases=(3,)),
                           policy=replace(P, planning_budget_seconds=6), goals=(requirement,),
                           forecast_at=observation.at,
                           intervals=tuple(replace(i, start=i.start+shift, end=i.end+shift) for i in base.intervals))
    else:
        store = Store(tmp_path / "bosch.sqlite")
        snapshot = tiny(hours=2, house=2 if mode == "bosch_conflict" else .4,
                        planning_budget_seconds=10, automatic_peak_kw=2.5)
        if mode == "bosch_conflict":
            snapshot = replace(snapshot, appliance=task(snapshot,
                deadline=(snapshot.observation.at+timedelta(minutes=30)).isoformat(), points=[{"seconds":0,"power_w":2000},
                {"seconds":1800,"power_w":0}], mean_duration_seconds=1800),
                intervals=tuple(replace(i,pv_ac_kw=3 if i.start>=snapshot.observation.at+timedelta(hours=1) else 0)
                                for i in snapshot.intervals))
        else:
            snapshot = replace(snapshot, appliance=task(snapshot))
    at = snapshot.intervals[0].start
    snapshot = freeze_execution(snapshot, None, {"phase": 1, "ready_at": at.isoformat()},
                                carry_ev_acknowledgements=mode.startswith("bosch"))
    app = Application(store, policy=snapshot.policy, snapshot=snapshot, demo=False)
    if snapshot.appliance:
        app.appliance_runs.saved["run"] = {
            "id": snapshot.appliance["id"], "revision": snapshot.appliance["revision"],
            "phase": "queued", "approved_peak_kw": None,
        }
    monkeypatch.setattr(app, "build_snapshot", lambda: snapshot)
    monkeypatch.setattr(app, "now", lambda: at)
    app.planning = asyncio.create_task(app.planning_loop())
    app.request_plan("synthetic_default")
    try:
        async with asyncio.timeout(15):
            while app.accepted is None and app.error is None:
                await asyncio.sleep(.02)
        plan = app.accepted
        assert plan and plan["admission"]["passed"], app.error
        assert store.decision(plan["id"])["disposition"] == "accepted"
        assert plan["input_digest"] == snapshot.digest
        if mode == "bosch":
            assert plan["planning_route"] == "v5_ordinary"
            assert plan["planning_model"] == "v5_joint" and plan["appliance"]["planned_start"]
        elif mode == "bosch_conflict":
            assert plan["planning_route"] == "guarded_appliance_conflict"
            assert plan["appliance_conflict"]["on_time"] and plan["appliance_conflict"]["later"]
            assert plan["appliance"]["planned_start"] is None
            assert app.appliance_runs.run["phase"] == "queued"
            assert app.appliance_runs.run["planned_start"] is None
            assert app.appliance_runs.run["approved_peak_kw"] is None
        else:
            assert plan["planning_route"] == "manual_completion_and_advisory"
            if mode == "manual":
                assert plan["manual_refinement"]["status"] == "checked"
                assert max(plan["flows"]["ev_energy"]) == pytest.approx(snapshot.ev_ceiling_kwh)
            else:
                advisory = plan["manual_advisory"]
                assert advisory["status"] == "checked", (advisory.get("reason"), advisory.get("errors"))
                assert not plan["manual_advisory"]["executable"]
                assert plan["manual_advisory"]["context"]["execution"]["charger"] == snapshot.execution["charger"]
    finally:
        await app.close()
        store.close()


def test_default_required_peak_proposal_keeps_original_authority():
    from energymanager.domain import Goal
    from energymanager.publication import admit

    snapshot = tiny(hours=1, ev=24., house=.4, planning_budget_seconds=12, automatic_peak_kw=4.)
    at = snapshot.intervals[0].start
    snapshot = replace(snapshot, capabilities=replace(snapshot.capabilities, phases=(3,)),
                       observation=replace(snapshot.observation, ev_phases=3),
                       goals=(Goal("urgent", "SYNTHETIC urgent", snapshot.intervals[-1].end, 47.),))
    snapshot = freeze_execution(snapshot, None, {"phase": 3, "current_a": 6,
                                "pending": {"force": {"value": 2, "requested_at": (at-timedelta(seconds=10)).isoformat()}}},
                                carry_ev_acknowledgements=True)
    plan = Planner().plan_default(snapshot)
    assert plan["planning_route"] == "guarded_required_peak"
    assert plan["valid"] and plan["permission_proposals"]
    assert plan["goals"][0]["shortfall_kwh"] > .1
    assert plan["peak_permissions"] == []
    effective = Snapshot.from_dict(plan["effective_snapshot"])
    assert effective.execution["ready_at"] == snapshot.execution["ready_at"] == (at + timedelta(seconds=25)).isoformat()
    assert effective.ev_commitment(0) == (0.0, 3)
    assert not admit(effective, plan, snapshot.observation, at)[1]


def test_ordinary_timeout_does_not_trigger_guarded_paths(monkeypatch):
    def timed_out(self, snapshot):
        return {"status": "unresolved", "valid": False, "stages": []}
    monkeypatch.setattr(Planner, "plan_joint", timed_out)
    result = Planner().plan_default(tiny())
    assert result == {"status": "unresolved", "valid": False, "stages": [], "planning_route": "v5_ordinary"}


@pytest.mark.parametrize("failure", ["error", "crash"])
async def test_failed_child_surfaces_error_and_does_not_poison_next_calculation(failure):
    worker = PlanningWorker(synthetic_calculation)
    with pytest.raises(RuntimeError, match="SYNTHETIC solver failure|without a result"):
        await asyncio.wait_for(worker.run({failure: True}, lambda _: None), 10)
    assert worker.process is None
    assert (await worker.run({}, lambda _: None))["synthetic"]


async def test_cancel_during_spawn_reaps_worker_without_blocking_event_loop(monkeypatch):
    import energymanager.worker as module

    real_context = module.get_context
    real_start = real_context("spawn").Process.start

    def delayed_start(process):
        sleep(.15)  # Simulate slow host process launch, outside the event loop.
        real_start(process)

    monkeypatch.setattr(real_context("spawn").Process, "start", delayed_start)
    worker = PlanningWorker(synthetic_calculation)
    before = {child.pid for child in active_children()}
    work = asyncio.create_task(worker.run({"seconds": 30}, lambda _: None))
    await asyncio.sleep(.02)
    work.cancel()
    ticks = 0
    while not work.done():
        ticks += 1
        await asyncio.sleep(.01)
    with pytest.raises(asyncio.CancelledError):
        await work
    assert ticks >= 5  # Spawn/join did not stall the event loop.
    await worker.close()
    assert worker.process is None
    assert {child.pid for child in active_children()} == before


async def test_manual_http_replaces_work_coalesces_clicks_and_retains_valid_control(tmp_path, monkeypatch):
    snapshot = tiny()
    store = Store(tmp_path / "synthetic.sqlite")
    app = Application(store, snapshot=snapshot)
    app.accepted = {"id": "synthetic-previous"}
    app.ev_valid = app.ess_valid = app.conditional_valid = True
    started = asyncio.Event()
    calls = []
    finished = []

    async def calculate(current, request_id, deadline):
        calls.append(request_id)
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            finished.append(request_id)

    monkeypatch.setattr(app, "calculate_plan", calculate)
    # No application start/cleanup hooks: exercise the HTTP route and parent cancellation directly.
    web = create_web(app)
    web.on_startup.clear()
    web.on_cleanup.clear()
    async with TestClient(TestServer(web)) as client:
        for path in ("/planning-activity.js", f"/frontend/{__version__}/planning-activity.js"):
            asset = await client.get(path)
            assert asset.status == 200 and "PlanningActivity" in await asset.text()
        first = app.request_plan("synthetic")
        app.requested.clear()
        work = asyncio.create_task(app.run_calculation(snapshot))
        await started.wait()
        assert app.request_plan("control_deviation")["requested"] is False
        assert not app.requested.is_set()  # Busy same-revision work must not queue a second solve.
        ids = []
        for _ in range(3):
            response = await client.post("/api/replan", json={}, headers={"X-EnergyManager": "1"})
            assert response.status == 202
            reply = await response.json()
            assert reply["requested"]
            ids.append(reply["planning_activity"]["request_id"])
        assert len(set(ids)) == 3
        assert await asyncio.wait_for(work, 2) is None
        assert finished == [first["planning_activity"]["request_id"]]
        assert len(calls) == 1
        assert app.accepted["id"] == "synthetic-previous"
        assert app.ev_valid and app.ess_valid and app.conditional_valid
        assert app.revision == snapshot.revision
        state = await (await client.get("/api/state?compact=1")).json()
        assert state["planning_activity"]["request_id"] == ids[-1]
        app.requested.clear()
        started.clear()
        replacement = asyncio.create_task(app.run_calculation(snapshot))
        await started.wait()
        assert calls == [first["planning_activity"]["request_id"], ids[-1]]
        app.revision += 1
        assert app.request_plan("goal_changed")["requested"]
        assert await asyncio.wait_for(replacement, 2) is None
        assert len([e for e in store.events() if e["kind"] == "planning_cancelled"]) == 2
    store.close()


async def test_shutdown_cancels_active_spawned_solver(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    app = Application(store, snapshot=tiny())
    app.worker = PlanningWorker(synthetic_calculation)
    started = asyncio.Event()
    # Run through the parent's actual worker ownership, but replace the fixture payload.
    async def calculate(snapshot, request_id, deadline):
        return await app.worker.run({"seconds": 30}, lambda _: started.set())
    app.calculate_plan = calculate
    app.planning = asyncio.create_task(app.run_calculation(app.snapshot))
    await asyncio.wait_for(started.wait(), 10)
    pid = app.worker.process.pid
    await asyncio.wait_for(app.close(), 5)
    assert app.worker.process is None
    assert pid not in {child.pid for child in active_children()}
    store.close()


async def test_real_planning_loop_only_publishes_latest_request(tmp_path, monkeypatch):
    from energymanager.planner import Planner

    snapshot = tiny(planning_budget_seconds=3)
    valid = Planner().plan(snapshot)
    store = Store(tmp_path / "synthetic.sqlite")
    app = Application(store, snapshot=snapshot, policy=snapshot.policy)
    monkeypatch.setattr(app, "build_snapshot", lambda: replace(snapshot, revision=app.revision))
    monkeypatch.setattr(app, "now", lambda: snapshot.observation.at)
    from copy import deepcopy
    from datetime import timedelta
    from test_goe import ChargerFixture

    fixture = ChargerFixture()
    fixture.at = snapshot.observation.at
    fixture.set("heartbeat", 6)
    fixture.readings.update(deepcopy(fixture.rows), fixture.at)
    await fixture.tick(amps=0, phases=3, prepare=True)
    app.actuator = fixture.actuator
    app.ev_phase_request = (3, app.revision, app.actuator.ev_epoch)
    manual = app.ev_phase_request
    stopped_since = app.actuator.zero_since
    target_epoch = app.actuator.target_epoch
    started = asyncio.Event()
    calls = []

    async def calculate(current, request_id, deadline):
        calls.append(request_id)
        if len(calls) == 1:
            started.set()
            await asyncio.Event().wait()
        return {**valid, "id": request_id}

    async def accepted():
        app.shutdown = True

    monkeypatch.setattr(app, "calculate_plan", calculate)
    monkeypatch.setattr(app, "notify_permission_issues", accepted)
    app.request_plan("synthetic")
    loop = asyncio.create_task(app.planning_loop())
    await started.wait()
    assert app.ev_phase_request == manual  # Starting a calculation does not transfer ownership.
    for _ in range(5):
        newest = app.request_plan("manual", restart=True)["planning_activity"]["request_id"]
    await asyncio.wait_for(loop, 5)
    assert len(calls) == 2 and calls[-1] == newest
    assert app.accepted["id"] == newest and app.status == "ready"
    assert len(store.decisions()) == 1
    assert app.ev_phase_request is None
    assert app.actuator.target_epoch > target_epoch
    assert app.actuator.zero_since == stopped_since  # Equivalent readback clocks are never reset on acceptance.
    assert app.state()["planning_activity"]["state"] == "ready"
    fixture.at += timedelta(seconds=61)
    fixture.set("heartbeat", 7)
    fixture.readings.update(deepcopy(fixture.rows), fixture.at)
    observation = replace(snapshot.observation, at=fixture.at)
    command = app.controller.tick(observation, fixture.at, app.accepted, app.revision)
    assert command.current_a == 0 and not command.prepare_phase
    await app.actuator.apply(command, app.revision, observation)
    assert app.actuator.goe_control.phase_started is None
    assert not any(c[2]["entity_id"] == fixture.actuators["phase"] or c[2].get("option") == "2" for c in fixture.calls)
    store.close()


async def test_crashed_worker_retains_automatic_recovery(tmp_path, monkeypatch):
    from energymanager.worker import WorkerExited

    store = Store(tmp_path / "synthetic.sqlite")
    app = Application(store, snapshot=tiny())
    calls = []

    async def calculate(snapshot, request_id, deadline):
        calls.append(request_id)
        if len(calls) == 1:
            raise WorkerExited("SYNTHETIC process crash")
        app.shutdown = True
        return None

    monkeypatch.setattr(app, "run_calculation", lambda snapshot, deadline: calculate(snapshot, app.planning_request_id, deadline))
    app.request_plan("synthetic")
    await asyncio.wait_for(app.planning_loop(), 5)
    assert len(calls) == 2 and calls[0] != calls[1]
    assert any(e["kind"] == "worker_restarted" for e in store.events())
    store.close()
