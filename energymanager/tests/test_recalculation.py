"""Synthetic workers and local HTTP only; never installation inputs or actuators."""

import asyncio
import os
from contextlib import contextmanager
from multiprocessing import active_children
from time import sleep
from energymanager.store import StorageUnavailable
from energymanager.worker import PlanningWorker
from test_first_slice import week
from test_plan_recovery import fixture_plan
from dataclasses import replace
from datetime import timedelta
from threading import Event
from time import monotonic

import pytest
from aiohttp.test_utils import TestClient, TestServer

from energymanager import __version__, service as service_module, store as store_module
from energymanager.execution import freeze_execution
from energymanager.service import Application
from pg_fixture import archived, open_store
from energymanager.web import create_web
from test_first_slice import tiny


def seed_previous(store, snapshot):
    previous = {"id": "synthetic-previous", "format": 6, "request_id": "prior-request"}
    candidate = dict(previous, id="prior-candidate", candidate_for=previous["id"])
    store.record(snapshot, candidate, "adoption_candidate")
    previous["activation"] = {"candidate_id": candidate["id"], "request_id": previous["request_id"]}
    store.record(snapshot, previous, "accepted")
    return previous


@pytest.mark.parametrize(
    "budget, expiry",
    [
        (45, "snapshot"),
        (45, None),
        (180, None),
        (600, None),
        (180, "validation"),
        (600, "archive"),
        (180, "activation"),
    ],
)
async def test_one_request_budget_controls_admission_and_reporting(tmp_path, monkeypatch, budget, expiry):
    started = 1000.0
    clock = [started]
    monkeypatch.setattr(service_module, "monotonic", lambda: clock[0])
    monkeypatch.setattr(store_module, "monotonic", lambda: clock[0])
    store = open_store(tmp_path / "synthetic-budget")
    snapshot = tiny(hours=0.25, planning_budget_seconds=budget)
    previous = seed_previous(store, snapshot)
    app = Application(store, policy=snapshot.policy, snapshot=snapshot, demo=False)
    request = app.request_plan("synthetic_budget")["planning_activity"]
    request_id = request["request_id"]
    assert request["budget_seconds"] == budget
    deadline = started + budget

    def build_snapshot():
        assert app.planning_activity["state"] == "calculating"
        clock[0] = deadline if expiry == "snapshot" else started + 7.0
        return snapshot

    async def calculate(frozen, identity, cutoff):
        assert frozen.policy.planning_budget_seconds == budget
        assert identity == request_id and cutoff == deadline
        # A subsequent runtime policy change cannot relabel a running request.
        app.policy = replace(app.policy, planning_budget_seconds=23)
        assert app.state()["planning_activity"]["budget_seconds"] == budget
        clock[0] = deadline - 5.0
        return {
            "id": "synthetic-new",
            "valid": True,
            "format": 6,
            "request_id": identity,
            "status": "verified",
            "flows": {},
            "goals": [],
            "reasons": [],
        }

    checks = []

    def admit(frozen, result, *_args, **_kwargs):
        assert frozen == snapshot
        checks.append(clock[0])
        clock[0] = deadline if expiry == "validation" and len(checks) == 2 else clock[0] + 1.0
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
    monkeypatch.setattr(service_module, "check_execution_context", lambda *a: None)
    monkeypatch.setattr(service_module, "admit", admit)
    monkeypatch.setattr(store, "record_admission", archive)
    monkeypatch.setattr(store, "activate_admission", activate)
    monkeypatch.setattr(app, "notify_permission_issues", stop)
    monkeypatch.setattr(app, "planning_retry_failed", stop)
    try:
        await asyncio.wait_for(app.planning_loop(), 2)
        assert app.planning_activity["budget_seconds"] == budget
        events = {event["kind"]: event["body"] for event in archived(store).events()}
        assert events["planning_requested"]["request_id"] == request_id
        assert events["planning_requested"]["budget_seconds"] == budget
        if expiry:
            assert app.status == "planning_overrun"
            assert app.state()["plan_accepted_at"] is None
            assert app.accepted == store.get("accepted") == previous
            assert store.decision("synthetic-new") is None
            assert events["planning_overrun"]["request_id"] == request_id
            assert events["planning_overrun"]["budget_seconds"] == budget
        else:
            assert app.status == "ready"
            assert app.accepted == store.get("accepted")
            accepted_at = app.state()["plan_accepted_at"]
            assert accepted_at and accepted_at <= app.planning_activity["finished_at"].isoformat()
            app.request_plan("synthetic_next")
            assert app.state()["plan_accepted_at"] == accepted_at
            saved = store.decision("synthetic-new")
            assert saved["result"]["planning_request"] == {"request_id": request_id, "budget_seconds": budget}
            assert saved["snapshot"]["policy"]["planning_budget_seconds"] == budget
    finally:
        store.close()


async def test_superseding_pending_archive_keeps_replacement_and_prior_authority(tmp_path, monkeypatch):
    store = open_store(tmp_path / "synthetic-superseded-archive")
    snapshot = tiny(hours=0.25, planning_budget_seconds=600)
    previous = seed_previous(store, snapshot)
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
    monkeypatch.setattr(service_module, "check_execution_context", lambda *a: None)
    candidate = {"id": "synthetic-new", "flows": {}, "request_id": app.planning_request_id}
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


@pytest.mark.parametrize("mode", ["unavailable", "stuck", "bosch", "bosch_conflict"])
async def test_default_worker_publishes_joint_results(tmp_path, monkeypatch, mode):
    from test_appliance_planning import task
    from test_ev_feedback import goal, missing
    from test_ev_progress import C, P, update
    from energymanager.ev_progress import EVProgress

    if mode in ("unavailable", "stuck"):
        store = open_store(tmp_path / "feedback")
        progress = EVProgress(store)
        update(progress, 0, 100)
        if mode == "stuck":
            update(progress, 5, 101.56)
            observation = update(progress, 905, 101.56)
        else:
            observation = missing(progress, 5, 100)
        assert observation.ev_state_known and observation.ev_progress["feedback_incident"]
        requirement = goal(4505, target=55)
        base = tiny(hours=1)
        shift = observation.at - base.observation.at
        snapshot = replace(
            base,
            observation=replace(observation, ev_phases=3),
            capabilities=replace(C, phases=(3,)),
            policy=replace(P, planning_budget_seconds=6),
            goals=(requirement,),
            forecast_at=observation.at,
            intervals=tuple(replace(i, start=i.start + shift, end=i.end + shift) for i in base.intervals),
        )
    else:
        store = open_store(tmp_path / "bosch")
        snapshot = tiny(
            hours=2,
            house=2 if mode == "bosch_conflict" else 0.4,
            planning_budget_seconds=10,
            automatic_peak_kw=2.5,
        )
        if mode == "bosch_conflict":
            snapshot = replace(
                snapshot,
                appliance=task(
                    snapshot,
                    deadline=(snapshot.observation.at + timedelta(minutes=30)).isoformat(),
                    points=[{"seconds": 0, "power_w": 2000}, {"seconds": 1800, "power_w": 0}],
                    mean_duration_seconds=1800,
                ),
                intervals=tuple(
                    replace(i, pv_ac_kw=3 if i.start >= snapshot.observation.at + timedelta(hours=1) else 0)
                    for i in snapshot.intervals
                ),
            )
        else:
            snapshot = replace(snapshot, appliance=task(snapshot))
    at = snapshot.intervals[0].start
    snapshot = replace(
        snapshot,
        intervals=(
            *snapshot.intervals,
            replace(snapshot.intervals[-1], start=snapshot.intervals[-1].end, end=at + timedelta(days=7)),
        ),
    )
    snapshot = freeze_execution(
        snapshot,
        None,
        {"phase": snapshot.observation.ev_phases, "ready_at": at.isoformat()},
        carry_ev_acknowledgements=mode.startswith("bosch"),
    )
    app = Application(store, policy=snapshot.policy, snapshot=snapshot, demo=False)
    if snapshot.appliance:
        app.appliance_runs.saved["run"] = {
            "id": snapshot.appliance["id"],
            "revision": snapshot.appliance["revision"],
            "phase": "queued",
            "approved_peak_kw": None,
        }
    monkeypatch.setattr(app, "build_snapshot", lambda: snapshot)
    monkeypatch.setattr(app, "now", lambda: at)
    app.planning = asyncio.create_task(app.planning_loop())
    app.request_plan("synthetic_default")
    try:
        async with asyncio.timeout(15):
            while (
                app.accepted is None
                and app.error is None
                and app.status not in ("review", "conflict", "unresolved", "refused")
            ):
                await asyncio.sleep(0.02)
        plan = app.accepted
        if mode == "bosch_conflict" and not plan:
            assert app.status == "review", app.status
            assert app.current_choices(at)
            return
        assert plan and plan["admission"]["passed"], app.error
        assert store.decision(plan["id"])["disposition"] == "accepted"
        assert plan["input_digest"] == snapshot.digest
        assert plan["format"] == 6
        if mode.startswith("bosch"):
            assert plan["appliance"]["planned_start"]
        else:
            assert plan["goals"][0]["status"] == "met"
            assert max(plan["flows"]["ev_energy"]) >= C.ev_capacity_kwh * .55 - 1e-8
            assert "manual_advisory" not in plan
    finally:
        await app.close()
        store.close()


async def test_manual_http_replaces_work_coalesces_clicks_and_retains_valid_control(tmp_path, monkeypatch):
    snapshot = tiny()
    store = open_store(tmp_path / "synthetic")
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
        assert len([e for e in archived(store).events() if e["kind"] == "planning_cancelled"]) == 2
    store.close()


async def test_crashed_worker_retains_automatic_recovery(tmp_path, monkeypatch):
    from energymanager.worker import WorkerExited

    store = open_store(tmp_path / "synthetic")
    app = Application(store, snapshot=tiny())
    calls = []

    async def calculate(snapshot, request_id, deadline):
        calls.append(request_id)
        if len(calls) == 1:
            raise WorkerExited("SYNTHETIC process crash")
        app.shutdown = True
        return None

    monkeypatch.setattr(
        app,
        "run_calculation",
        lambda snapshot, deadline: calculate(snapshot, app.planning_request_id, deadline),
    )
    app.request_plan("synthetic")
    await asyncio.wait_for(app.planning_loop(), 5)
    assert len(calls) == 2 and calls[0] != calls[1]
    assert any(e["kind"] == "worker_restarted" for e in archived(store).events())
    store.close()


def synthetic_calculation(data, progress, *, wall_deadline=None, on_checked=None):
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


async def prior_activation(store, snapshot, checked):
    app = Application(store, snapshot=snapshot)
    app.planning_request_id = checked["request_id"]
    app.now = lambda: snapshot.observation.at
    prior = dict(checked, id="previous")
    assert await app.record_admission(snapshot, prior, monotonic() + 3, None)
    return prior


@pytest.mark.parametrize("after_commit", [False, True])
async def test_late_candidate_archive_keeps_previous_durable_authority(tmp_path, monkeypatch, after_commit):
    path = tmp_path / "deadline-archive"
    store = open_store(path)
    snapshot = week(tiny(hours=0.25))
    at = snapshot.intervals[0].start
    snapshot = freeze_execution(snapshot, None, {"phase": 1, "ready_at": at.isoformat()})
    checked = fixture_plan(snapshot, "synthetic")
    assert checked["valid"]
    previous = await prior_activation(store, snapshot, checked)
    app = Application(store, snapshot=snapshot)
    app.planning_request_id = checked["request_id"]
    app.now = lambda: at
    loop = asyncio.get_running_loop()
    inserted, finished = asyncio.Event(), asyncio.Event()
    release = Event()
    original_writer = store.decision_writer
    original_admission = store.record_admission
    candidate_ids = []

    @contextmanager
    def stalled_writer(timeout):
        with original_writer(timeout) as connection:

            execute = connection.execute

            def stall_after_insert(operation, *params):
                result = execute(operation, *params)
                if (
                    not after_commit
                    and operation.startswith("INSERT INTO decisions")
                    and not release.is_set()
                ):
                    loop.call_soon_threadsafe(inserted.set)
                    assert release.wait(4)
                return result

            connection.execute = stall_after_insert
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
    task = asyncio.create_task(app.record_admission(snapshot, checked, monotonic() + 0.4, None))
    try:
        await asyncio.wait_for(inserted.wait(), 1.0)
        assert not await asyncio.wait_for(task, 1.0)
        assert app.status == "planning_overrun"
        assert not finished.is_set()
        assert app.accepted["id"] == previous["id"]
        assert store.get("accepted")["id"] == previous["id"]
    finally:
        release.set()
        await asyncio.wait_for(finished.wait(), 4.0)
    store.close()
    reopened = open_store(path)
    assert reopened.get("accepted")["id"] == previous["id"]
    expired = reopened.decision(candidate_ids[0])
    assert expired["disposition"] == ("adoption_candidate" if after_commit else "expired")
    assert expired["result"] == {**checked, "id": candidate_ids[0], "candidate_for": checked["id"]}
    reopened.close()


@pytest.mark.parametrize("commits", [False, True])
async def test_lost_activation_acknowledgement_can_recover_durable_authority(tmp_path, monkeypatch, commits):
    path = tmp_path / "activation-ack"
    store = open_store(path)
    snapshot = week(tiny(hours=0.25))
    at = snapshot.intervals[0].start
    snapshot = freeze_execution(
        snapshot, None, {"phase": 1, "ready_at": at.isoformat()}, carry_ev_acknowledgements=True
    )
    checked = fixture_plan(snapshot, "synthetic")
    assert checked["valid"]
    previous = await prior_activation(store, snapshot, checked)
    app = Application(store, snapshot=snapshot)
    app.planning_request_id = checked["request_id"]
    app.now = lambda: at
    activate = store.activate_admission
    activity = []

    def lost_ack(*args):
        activity.append(args[1]["activation"])
        if commits:
            assert activate(*args)
        raise StorageUnavailable("SYNTHETIC lost activation acknowledgement")

    monkeypatch.setattr(store, "activate_admission", lost_ack)
    assert await app.record_admission(snapshot, checked, monotonic() + 2.0, None) is commits
    store.close()
    reopened = open_store(path)
    accepted = reopened.get("accepted")
    assert accepted == (checked if commits else previous)
    staged = reopened.decision(activity[0]["candidate_id"])
    assert staged["disposition"] == "adoption_candidate"
    assert staged["result"]["candidate_for"] == checked["id"]
    assert bool(reopened.decision(checked["id"])) is commits
    if commits:
        assert accepted["admission"]["passed"] and accepted["activation"] == activity[0]
    reopened.close()


async def test_superseded_generation_cannot_commit_activation(tmp_path, monkeypatch):
    store = open_store(tmp_path / "superseded-activation")
    snapshot = week(tiny(hours=0.25))
    at = snapshot.intervals[0].start
    snapshot = freeze_execution(snapshot, None, {"phase": 1, "ready_at": at.isoformat()})
    checked = fixture_plan(snapshot, "synthetic")
    assert checked["valid"]
    await prior_activation(store, snapshot, checked)
    app = Application(store, snapshot=snapshot)
    app.planning_request_id = checked["request_id"]
    app.now = lambda: at
    loop = asyncio.get_running_loop()
    authorizing = asyncio.Event()
    release = Event()
    activate = store.activate_admission

    def stalled_activation(*args):
        loop.call_soon_threadsafe(authorizing.set)
        assert release.wait(4)
        return activate(*args)

    monkeypatch.setattr(store, "activate_admission", stalled_activation)
    pending = asyncio.create_task(app.record_admission(snapshot, checked, monotonic() + 2.0, None))
    try:
        await asyncio.wait_for(authorizing.wait(), 1.0)
        app.request_plan("synthetic-replacement")
    finally:
        release.set()
    assert not await asyncio.wait_for(pending, 2.0)
    assert store.get("accepted")["id"] == "previous"
    assert store.decision(checked["id"]) is None
    assert any(row["disposition"] == "adoption_candidate" for row in store.decisions())
    store.close()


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
        sleep(0.15)  # Simulate slow host process launch, outside the event loop.
        real_start(process)

    monkeypatch.setattr(real_context("spawn").Process, "start", delayed_start)
    worker = PlanningWorker(synthetic_calculation)
    before = {child.pid for child in active_children()}
    work = asyncio.create_task(worker.run({"seconds": 30}, lambda _: None))
    await asyncio.sleep(0.02)
    work.cancel()
    ticks = 0
    while not work.done():
        ticks += 1
        await asyncio.sleep(0.01)
    with pytest.raises(asyncio.CancelledError):
        await work
    assert ticks >= 5  # Spawn/join did not stall the event loop.
    await worker.close()
    assert worker.process is None
    assert {child.pid for child in active_children()} == before


async def test_shutdown_cancels_active_spawned_solver(tmp_path):
    store = open_store(tmp_path / "synthetic")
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


async def test_shutdown_during_spawn_drains_repeated_cancellation(tmp_path, monkeypatch):
    """Both runtime supersession and the application loop can cancel the same launch."""
    import energymanager.worker as module

    store = open_store(tmp_path / "synthetic")
    app = Application(store, snapshot=tiny())
    worker = PlanningWorker(synthetic_calculation)
    app.worker = worker
    entered, release = asyncio.Event(), Event()
    loop = asyncio.get_running_loop()
    process_type = module.get_context("spawn").Process
    real_start = process_type.start
    before = {child.pid for child in active_children()}
    order = []

    def delayed_start(process):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)
        real_start(process)
        order.append(("started", process.pid))

    stop = module.stop_process

    def observed_stop(process, receiver):
        pid = process.pid
        stop(process, receiver)
        order.append(("stopped", pid))

    async def calculate(snapshot, request_id, deadline):
        app.engine.runtime.active = asyncio.current_task()
        try:
            return await worker.run({"seconds": 30}, lambda _: None)
        finally:
            app.engine.runtime.active = None

    monkeypatch.setattr(process_type, "start", delayed_start)
    monkeypatch.setattr(module, "stop_process", observed_stop)
    app.calculate_plan = calculate
    app.planning = asyncio.create_task(app.run_calculation(app.snapshot))
    await asyncio.wait_for(entered.wait(), 5)
    work = app.active_calculation
    assert work and worker.process and worker.receiver
    receiver = worker.receiver
    try:
        app.engine.runtime.supersede()
        await asyncio.sleep(0)
        work.cancel()
        await asyncio.sleep(0)
        closing = asyncio.create_task(app.close())
        await asyncio.sleep(0)
        premature = work.done() or closing.done() or receiver.closed
    finally:
        release.set()
    await asyncio.wait_for(closing, 10)
    assert not premature
    assert work.cancelled() and receiver.closed
    assert len(order) == 2
    pid = order[0][1]
    assert pid and order == [("started", pid), ("stopped", pid)]
    assert worker.process is worker.receiver is worker.launch is worker.cleanup is None
    assert {child.pid for child in active_children()} == before
    reply = await asyncio.wait_for(worker.run({}, lambda _: None), 10)
    assert reply["synthetic"] and {child.pid for child in active_children()} == before
    store.close()


async def test_spawn_failure_closes_pipes_and_allows_next_worker(monkeypatch):
    import energymanager.worker as module

    worker = PlanningWorker(synthetic_calculation)
    process_type = module.get_context("spawn").Process

    def fail_start(process):
        raise OSError("synthetic start failure")

    with monkeypatch.context() as patch:
        patch.setattr(process_type, "start", fail_start)
        with pytest.raises(OSError, match="synthetic start failure"):
            await worker.run({}, lambda _: None)
    assert worker.process is worker.receiver is worker.launch is worker.cleanup is None
    assert (await asyncio.wait_for(worker.run({}, lambda _: None), 10))["synthetic"]
