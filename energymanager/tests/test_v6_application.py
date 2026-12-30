"""Offline application boundary. All data synthetic, local stores, no HA calls."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
import json
from time import monotonic
import pytest
from test_v6_authority import mixed
from test_v6_service import search
from energymanager.domain import Policy, Snapshot, encode, json_data
from energymanager.forecasts import demo_snapshot
from energymanager.service import Application
from energymanager.store import StorageUnavailable
from pg_fixture import archived, open_store
from energymanager.publication import admit, check_execution_context
from energymanager.ess_delivery import EssDelivery, windows
from energymanager.v6.archive import pack, unpack
from energymanager.v6.decisions import offer, response
from energymanager.v6.capture import capture
from energymanager.v6.authority import grant
from energymanager.v6.request import Request
from energymanager.diagnostics import safe_content, supported_snapshot


@pytest.fixture
def app(tmp_path):
    store = open_store(tmp_path / "local")
    try:
        yield Application(store, policy=Policy(planning_budget_seconds=40))
    finally:
        store.close()


@pytest.mark.asyncio
async def test_strategy_pending_tracks_task_lifetime_even_on_failure_or_cancellation(app):
    async def fail():
        raise TimeoutError("synthetic review timeout")

    assert not app.state()["strategic_pending"]
    app.explanation = asyncio.create_task(fail())
    assert app.state()["strategic_pending"]
    with pytest.raises(TimeoutError):
        await app.explanation
    assert not app.state()["strategic_pending"]
    app.explanation = asyncio.create_task(asyncio.sleep(0))
    app.explanation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await app.explanation
    assert not app.state()["strategic_pending"]


@pytest.mark.asyncio
async def test_07_08_18_19_20_whole_application(app, monkeypatch):
    done = asyncio.Event()
    real = app.store.activate_admission

    def lost(*args):
        assert real(*args)
        raise StorageUnavailable("lost reply")

    monkeypatch.setattr(app.store, "activate_admission", lost)
    previous = app.plan_recovery.accepted

    def accepted(plan):
        previous(plan)
        done.set()

    monkeypatch.setattr(app.plan_recovery, "accepted", accepted)
    await app.start()
    try:
        await asyncio.wait_for(done.wait(), 42)
        plan = app.accepted
        assert plan["format"] == 6 and plan["valid"] and plan["admission"]["passed"]
        assert app.state()["accepted"]["id"] == plan["id"]
        saved = app.store.decision(plan["id"])
        assert saved["result"] == plan == app.store.get("accepted")
        assert safe_content(saved["result"]) and supported_snapshot(saved["snapshot"])
        candidate = app.store.decision(plan["activation"]["candidate_id"])
        assert candidate["disposition"] == "adoption_candidate"
        snap = Snapshot.from_dict(saved["snapshot"])
        assert snap.digest == app.snapshot.digest
        check_execution_context(snap, snap, plan)
        assert any(row["ev_state_known"] for row in plan["intervals"])
        print("demo", plan["seconds"], len(plan["intervals"]), len(encode(plan)), plan["summary"])
        for field in ("intervals", "flows", "grants", "windows", "summary"):
            broken = dict(plan, **{field: None})
            with pytest.raises(ValueError):
                check_execution_context(snap, snap, broken)
        with pytest.raises(ValueError):
            app.store.activate_admission(snap, dict(plan, grants=[{}]), lambda: True)
        at = app.now()
        assert admit(snap, plan, replace(app.observation, connected=False), at, checked=True)[1]
        assert not app.control_task.done()
        if app.explanation:
            await app.explanation
        assert not app.state()["strategic_pending"]
        diagnostics = app.store.get("v6.strategic")
        assert diagnostics["status"] in ("incomplete", "complete")
        assert diagnostics["plan_id"] == plan["id"]
        assert app.store.get("accepted") == plan
    finally:
        await app.close()


def test_first_snapshot_captures_low_soc_before_control_tick(app):
    app.observation = replace(app.observation, at=app.now(), quality="measured", ess_kwh=2.38)
    s = app.build_snapshot()
    event = s.execution["ess_reserve_recovery"]
    assert event["measured_deficit_kwh"] == pytest.approx(.42)
    restarted = Application(archived(app.store), policy=app.policy)
    restarted.demo_origin = s.intervals[0].start + timedelta(hours=1)
    restarted.observation = replace(app.observation, at=restarted.now(), ess_kwh=2.73)
    resumed = restarted.build_snapshot().execution["ess_reserve_recovery"]
    assert resumed["used_at"] == event["used_at"]
    assert resumed["solar_wait_until"] == event["solar_wait_until"]
    assert resumed["measured_deficit_kwh"] == pytest.approx(.07)
    restarted.observation = replace(restarted.observation, ess_kwh=2.8)
    assert "ess_reserve_recovery" not in restarted.build_snapshot().execution
    assert archived(app.store).get("ess_reserve_used_at") is None


def test_01_02_freeze(app):
    s = app.build_snapshot()
    r = capture(s, "request", monotonic())
    assert r.canonical == capture(Snapshot.from_dict(json_data(s)), "request", r.started).canonical
    assert r.end - r.start == timedelta(days=7)
    assert r.epoch == "offline"
    import json

    context = json.loads(r.context_bytes)
    assert context["curtail_dc"] and not context["curtail_ac"]
    assert not app.accepted
    bad = deepcopy(s)
    bad.execution["capture"]["readings"][0]["value"] += 1
    with pytest.raises(ValueError):
        capture(bad, "request", r.started)


def test_08_variable_direction_replacement_and_gap():
    t = demo_snapshot().observation.at
    minute = timedelta(minutes=1)

    def plan(identity, edges, adopt):
        rows = [dict(start=t + x * minute, end=t + y * minute) for x, y in zip(edges, edges[1:])]
        return dict(
            id=identity,
            adopted_at=t + adopt * minute,
            windows=windows(rows, dict(ess_kw=[-2.0] * len(rows), export_kw=[0.0] * len(rows))),
        )

    a = EssDelivery()

    def observe(i, kw):
        a.observe(t + i * minute, kw, 1000)

    observe(0, -2.01)
    observe(10, -2.0)
    first = plan("a", [0, 10, 12, 20], 10)
    assert a.remaining(first, t + 10 * minute) == pytest.approx(2 / 3 - 0.335)
    observe(13, 1.0)
    assert a.remaining(first, t + 13 * minute) == pytest.approx(2 / 3 - 0.435)
    second = plan("b", [0, 15, 20], 13)
    assert a.remaining(second, t + 13 * minute) == pytest.approx(2 / 3 - 0.435)
    observe(14, -2.0)
    assert a.remaining(second, t + 14 * minute) == pytest.approx(2 / 3 - 0.435)
    b = EssDelivery()
    b.restore(json.loads(encode(a.state())))
    b.observe(t + 15 * minute, -2.0, 1000)
    assert b.remaining(second, t + 15 * minute) == 0
    assert a.remaining(second, t + 20 * minute) == 0


def test_16_18_residual_proof_and_scope():
    args = mixed(2.6)
    initial = search(args)
    cert = initial.certificate
    assert cert.need.review
    assert unpack(json.loads(encode(pack(cert)))) == cert
    approval = dict(offer(initial.request, cert), state="granted")
    args["execution"] = dict(args["execution"], capture=dict(answer=approval))
    updated = search(args)
    assert updated.disposition() == "consented"
    assert updated.certificate.identity != cert.identity
    assert grant(updated.request, updated.certificate, updated.decision).expiry <= cert.expires
    for changes in (
        dict(revision=0),
        dict(members=[]),
        dict(expiry=args["start"].isoformat()),
        dict(caps=[]),
    ):
        args["execution"]["capture"]["answer"] = dict(approval, **changes)
        assert response(Request.capture(**args), cert) is None


@pytest.mark.asyncio
async def test_10_16_20_response_and_retry(app):
    s = app.build_snapshot()
    proposal = dict(
        id="p",
        revision=1,
        members=["ev"],
        limit_kw=4.5,
        expiry=(app.now() + timedelta(minutes=5)).isoformat(),
        state="review",
    )
    await app.publish_choices(s, dict(proposal=proposal, id="one"))
    with pytest.raises(ValueError):
        app.approve("p", "granted", 5.0, 1)
    app.approve("p", "rejected", 4.5, 1)
    assert app.store.get("v6.answer")["state"] == "rejected"
    with pytest.raises(ValueError):
        app.approve("p", "granted", 4.5, 1)
    assert not app.accepted
    await app.reject_plan(dict(id="bad"), ["rejected"])
    restart = Application(app.store)
    issue = app.store.get("planning_issue")
    assert issue["attempts"] == 1
    await restart.planning_retry_failed("failed")
    assert app.store.get("planning_issue")["state"] == "attention_required"
    assert not restart.requested.is_set()
    restart.resolve_planning_issue("resolved")
    assert not app.store.get("planning_issue")


@pytest.mark.asyncio
async def test_18_20_superseded_stage(app, monkeypatch):
    monkeypatch.setattr("energymanager.service.check_execution_context", lambda *a: None)
    s = app.build_snapshot()
    app.requested.clear()

    def stale(*args):
        app.revision += 1
        return "rejected_stale"

    app.store.record_admission = stale
    assert not await app.record_admission(
        s, dict(id="stale", request_id=app.planning_request_id), monotonic() + 2, None
    )
    assert not app.store.get("accepted")


def test_20_legacy_archive_read_only(app):
    s = app.build_snapshot()
    app.store.record(s, dict(id="old", valid=True, planning_model="v5_joint"), "accepted")
    restart = Application(app.store)
    assert not restart.accepted
    assert restart.store.decision("old")["result"]["valid"]


def test_10_17_18_verified_conflict_is_never_permission():
    from test_v6_service import short, MIN
    from energymanager.domain import Goal
    from energymanager.v6.request import Appliance
    from energymanager.v6.decisions import alternatives, compatible

    args = short()
    t = args["start"]
    args["goals"] = (Goal("d", "Daily", t + 15 * MIN, 100 * 10.30 / 60, "daily"),)
    args["appliances"] = (Appliance("flex", t, t + 15 * MIN, 900.0, ((0.0, 900.0), (900.0, 0.0)), 0.0),)
    s = search(args)
    options = alternatives(s.request, dict(proof=s.proof, options=s.resolutions))
    assert {x["change"] for x in options} == {"flex", "d"}
    candidate = options[0]["opening"]
    from energymanager.domain import instant

    end = instant(candidate["end"])
    q = candidate["phases"]
    flows = dict(
        amps_one=[candidate["amps"] if q == 1 else 0],
        amps_three=[candidate["amps"] if q == 3 else 0],
        one=[int(q == 1)],
        three=[int(q == 3)],
    )
    flows.update(
        {k: [candidate[k]] for k in ("ev_kw", "ess_kw", "import_kw", "charge", "discharge", "dc_store")}
    )
    plan = dict(
        format=6, flows=flows, intervals=[dict(start=t, end=end, dishwasher_kw=candidate["appliance_kw"])]
    )
    identical = [options[0], options[0]]
    assert not compatible(plan, identical, t)
    plan.update(activation=dict(request_id="prior"), admission=dict(passed=True))
    assert compatible(plan, identical, t)
    assert not compatible(plan, options, t)
    assert not compatible(plan, identical, end)
    assert not compatible(dict(plan, grants=[{}]), identical, t)
    # A verified independent plan can span several subdivisions before a decision.
    from energymanager.v6.decisions import continuation_rows
    from energymanager.v6.transport import _request
    from energymanager.domain import json_data

    verified = s.resolutions[0]
    revised = _request(verified["effective"])
    rows = json_data(continuation_rows(revised, verified["candidate"], revised.end))
    assert len(rows) >= 2
    repeated = [dict(options[0], continuation=rows)] * 2
    plan["intervals"] = [dict(start=r["start"], end=r["end"], dishwasher_kw=r["appliance_kw"]) for r in rows]
    flows.update(
        amps_one=[r["amps"] if r["phases"] == 1 else 0 for r in rows],
        amps_three=[r["amps"] if r["phases"] == 3 else 0 for r in rows],
        one=[int(r["phases"] == 1) for r in rows],
        three=[int(r["phases"] == 3) for r in rows],
    )
    flows.update(
        {k: [r[k] for r in rows] for k in ("ev_kw", "ess_kw", "import_kw", "charge", "discharge", "dc_store")}
    )
    later = instant(rows[1]["start"])
    assert compatible(plan, repeated, later)
    flows["dc_store"][0] += 1
    assert not compatible(plan, repeated, later)
    flows["dc_store"][0] = rows[0]["dc_store"]
    flows["ess_kw"][0] += 1
    assert not compatible(plan, repeated, later)
    with pytest.raises(ValueError):
        alternatives(s.request, dict(proof=s.proof, options=[dict(s.resolutions[0], change="unknown")]))


async def test_10_16_20_changed_evidence_withdraws_offer(app):
    s = app.build_snapshot()
    proposal = dict(
        id="p",
        revision=1,
        members=["ev"],
        limit_kw=4.5,
        expiry=(app.now() + timedelta(minutes=5)).isoformat(),
        state="review",
    )
    await app.publish_choices(s, dict(proposal=proposal, id="one"))
    assert app.current_choices(app.now())
    await app.notifications.send_pending(app)
    app.observation = replace(app.observation, quarter_import_kwh=0.1)
    app.refresh_decisions(app.now())
    assert not app.current_choices(app.now())
    with pytest.raises(ValueError):
        app.approve("p", "granted", 4.5, 1)
    assert not app.store.get("v6.answer")
    assert app.planning_activity["reason"] == "options_changed"
    assert app.visible_choices(app.now())[0]["state"] == "rechecking"
    assert app.state()["display_issues"][0]["state"] == "rechecking"
    # A new proof of the same terms is a single question. Never accept the old proof ID.
    question = app.visible_choices(app.now())[0]["question"]
    app.requested.clear()
    await app.publish_choices(replace(s, observation=app.observation),
                              dict(proposal=dict(proposal, id="p2"), id="two"))
    assert app.visible_choices(app.now())[0]["question"] == question
    assert app.visible_choices(app.now())[0]["state"] == "pending"
    await app.notifications.send_pending(app)
    assert len([e for e in archived(app.store).events() if e["kind"] == "local_notification"]) == 1
    with pytest.raises(ValueError):
        app.approve("p", "granted", 4.5, 1)
    app.approve("p2", "granted", 4.5, 1)
    assert app.store.get("v6.answer")["id"] == "p2"
    assert not app.visible_choices(app.now()) and app.requested.is_set()


async def test_moving_meter_at_publication_coalesces_recheck_and_expires(app):
    s = app.build_snapshot()
    at = app.now()
    expiry = at + timedelta(minutes=5)
    offer = dict(id="first", members=["ev"], state="review", limit_kw=4.5, expiry=expiry.isoformat())
    app.observation = replace(s.observation, quarter_import_kwh=s.observation.quarter_import_kwh + .001)
    await app.publish_choices(s, dict(proposal=offer, id="one"))
    assert app.requested.is_set() and app.planning_activity["reason"] == "options_changed"
    first = app.visible_choices(at)[0]
    assert first["state"] == "rechecking" and not app.current_choices(at)
    app.requested.clear()
    second = replace(s, observation=app.observation)
    for i in range(10):
        app.observation = replace(app.observation, quarter_import_kwh=.1+i*.001)
        app.refresh_decisions(at)
        assert not app.requested.is_set()
    await app.publish_choices(second, dict(proposal=dict(offer, id="second"), id="two"))
    assert app.visible_choices(at)[0]["question"] == first["question"]
    assert not app.requested.is_set() and not app.current_choices(at)
    assert not app.visible_choices(expiry)
    with pytest.raises(ValueError):
        app.approve("second", "granted", 4.5, app.revision)
    assert not app.store.get("v6.answer")
    app.changed("goal_cancelled", ev=True)
    assert not app.visible_choices(at)


async def test_review_restart_replacement_and_withdrawal(app):
    s = app.build_snapshot()
    at = app.now()
    offer = dict(id="first", members=["ev"], state="review", limit_kw=4.5,
                 expiry=(at+timedelta(minutes=5)).isoformat())
    await app.publish_choices(s, dict(proposal=offer, id="one"))
    question = app.visible_choices(at)[0]["question"]
    restored = Application(app.store, snapshot=s, policy=app.policy)
    assert not restored.current_choices(at)
    assert restored.visible_choices(at)[0]["state"] == "rechecking"
    with pytest.raises(ValueError):
        restored.approve("first", "granted", 4.5, restored.revision)
    await restored.publish_choices(s, dict(proposal=dict(offer, id="second", limit_kw=5), id="two"))
    assert restored.visible_choices(at)[0]["question"] != question
    assert restored.current_choices(at)[0]["proposed_peak_kw"] == 5
    await restored.publish_choices(s, dict(id="resolved", status="verified"))
    assert not restored.visible_choices(at) and not restored.store.get("v6.pending")


def test_08_truncated_replacement_caps_future_and_does_not_restore_measured():
    t = demo_snapshot().observation.at
    minute = timedelta(minutes=1)

    def plan(identity, start, adopt):
        rows = [dict(start=t + start * minute, end=t + 20 * minute)]
        return dict(
            id=identity,
            adopted_at=t + adopt * minute,
            windows=windows(rows, dict(ess_kw=[-2.0], export_kw=[0.0])),
        )

    meter = EssDelivery()
    meter.observe(t, -2.02, 1000)
    meter.observe(t + 10 * minute, -2.0, 1000)
    assert meter.remaining(plan("first", 0, 10), t + 10 * minute) == pytest.approx(0.33)
    meter.observe(t + 13 * minute, -2.0, 1000)
    assert meter.remaining(plan("next", 10, 13), t + 13 * minute) == pytest.approx(0.23)
    assert meter.remaining(plan("again", 13, 13), t + 13 * minute) == pytest.approx(0.23)
    assert meter.limit.start == t


def test_07_08_17_elapsed_starts_excluded_only_from_proposals(app):
    from test_appliance_planning import task
    from energymanager.v6.proposals import placements

    s = app.build_snapshot()
    a = task(s)
    r = capture(replace(s, appliance=a), "queued", monotonic())
    assert next(placements(r))[0][1] == r.start
    assert next(placements(r, executable=True))[0][1] > r.start
    asap = capture(replace(s, appliance=dict(a, asap=True)), "asap", monotonic())
    assert list(placements(asap)) == [(("SYNTHETIC-cycle", r.opportunities[1]),)]


def test_08_18_previous_is_a_proposal_with_measured_history(app):
    from energymanager.v6.capture import continuation

    at = app.now()
    app.controller.ess_delivery.observe(at - timedelta(seconds=2), -1.0, 30)
    app.controller.ess_delivery.observe(at, -1.0, 30)
    app.accepted = dict(
        format=6,
        revision=app.revision,
        id="first",
        execution_id="identity",
        intervals=[dict(start=at, end=at + timedelta(minutes=5))],
        commands=[dict(identity="old", at=at, phases=1, amps=6)],
        flows=dict(ev_kw=[1.38], ess_kw=[-1.0]),
    )
    app.ev_valid = app.ess_valid = True
    snapshot = app.build_snapshot()
    r = capture(snapshot, "next", monotonic())
    assert r.measured_ac[0].kw == -1.0
    assert snapshot.execution["capture"]["previous_execution"] == "identity"
    assert snapshot.execution["capture"]["expected"][0]["ev"] == 1.38
    assert continuation(r).commands[0].amps == 6
    assert not json.loads(r.context_bytes)["permissions"]
    assert r.observation.ev_kwh == app.observation.ev_kwh


@pytest.mark.asyncio
async def test_05_17_18_concurrent_application(app):
    from test_v6_service import concurrent
    from test_first_slice import tiny
    from energymanager.domain import Interval

    args = concurrent(42.0)
    t = args["start"]
    progress = dict(
        feedback_incident=dict(id="SYNTHETIC", cause="vehicle_unavailable"),
        entity_id="energy",
        usable=True,
        valid_until=(t + timedelta(seconds=30)).isoformat(),
        credited_kwh=2.0,
    )
    obs = replace(args["observation"], ev_progress=progress)
    caps = args["caps"]
    reserve = args["reserve"].snapshot(t, obs.ess_kwh, caps.ess_automatic_kwh)
    appliance = dict(
        id="SYNTHETIC-cycle",
        revision=1,
        ready_at=t + timedelta(minutes=1),
        deadline=t + timedelta(minutes=6),
        idle_w=0.0,
        mean_duration_seconds=300,
        points=[dict(seconds=0, power_w=500), dict(seconds=300, power_w=0)],
    )
    s = replace(
        tiny(),
        policy=replace(args["policy"], planning_budget_seconds=20),
        capabilities=caps,
        observation=obs,
        forecast_at=t,
        intervals=(Interval(t, t + timedelta(hours=168), 0.4, 0.0, 0.0),),
        goals=args["goals"],
        execution=dict(args["execution"], ess_reserve_recovery=reserve, capture=dict(application=True)),
        appliance=appliance,
    )
    plan = await app.calculate_plan(s, "concurrent", monotonic() + 20)
    assert plan["valid"], plan["status"]
    check_execution_context(s, s, plan)
    assert plan["appliance"]["planned_start"] == appliance["ready_at"].isoformat()
    assert reserve and all(g["status"] == "met" for g in plan["goals"])
    assert max(plan["flows"]["ev_energy"]) >= 42 - 1e-8
    current, errors = admit(s, plan, obs, t)
    assert not errors and current["admission"]["ev_progress_kwh"] == 2
    reset = replace(obs, ev_progress=dict(progress, credited_kwh=0.0))
    assert admit(s, plan, reset, t)[1]
    stale = replace(obs, ev_progress=dict(progress, valid_until=(t - timedelta(seconds=1)).isoformat()))
    assert admit(s, plan, stale, t, checked=True)[1]
    other = replace(obs, ev_progress=dict(progress, entity_id="wrong"))
    assert admit(s, plan, other, t, checked=True)[1]


@pytest.mark.parametrize("with_grant", [False, True])
def test_scheduled_start_checks_live_capacity_and_deadline_without_ev_load(app, with_grant):
    q = app.now().replace(minute=0, second=0, microsecond=0)
    at = q + timedelta(minutes=14)
    end = q + timedelta(minutes=15)
    task = dict(id="run", revision=1, planned_start=at, accounting_end=end, deadline=end,
                mean_duration_seconds=60, idle_w=0.,
                points=[dict(seconds=0, power_w=2000.), dict(seconds=60, power_w=0.)])
    run = dict(task, phase="queued")
    app.appliance_runs.saved["run"] = run
    grant = dict(revision=app.revision, members=["appliance/run"], expiry=end, caps=[(q, .75)])
    app.accepted = dict(
        revision=app.revision, activation=dict(request_id="prior"), appliance=task,
        intervals=[dict(start=at, end=end, dishwasher_kw=2., withdrawal_kwh=0.),
                   dict(start=end, end=end + timedelta(minutes=15), dishwasher_kw=0., withdrawal_kwh=0.)],
        flows=dict(import_kw=[2., 0.]), goals=[], grants=[grant] if with_grant else [],
    )
    app.ess_valid = app.conditional_valid = True
    cap = .75 if with_grant else .625
    app.observation = replace(app.observation, at=at, ev_power_kw=0., monthly_peak_kw=2.5,
                              quarter_import_kwh=cap - .005)
    assert app.applicable_grants(at) == app.accepted["grants"]
    assert not app.start_permitted(run, at)  # 5 Wh left, 33 Wh needed.
    app.observation = replace(app.observation, quarter_import_kwh=cap - .075)
    assert app.start_permitted(run, at)
    assert not app.start_permitted(dict(run, revision=2), at)
    assert not app.start_permitted(run, at + timedelta(seconds=5))
    task["asap"] = True
    assert app.start_permitted(run, at + timedelta(seconds=5))
    app.accepted["flows"]["import_kw"][0] = app.controller.c.grid_connection_kw + .01
    app.observation = replace(app.observation, quarter_import_kwh=0.)
    assert not app.start_permitted(run, at)


def test_16_18_mixed_early_completion_removes_shared_permission(app):
    t = app.now().replace(minute=0, second=0, microsecond=0)
    expiry = t + timedelta(minutes=5)
    app.ev_valid = app.ess_valid = app.conditional_valid = True
    app.observation = replace(
        app.observation, at=t, ev_kwh=30.0, connected=True, ev_state_known=True, ev_progress=None,
        monthly_peak_kw=2.5, quarter_import_kwh=0., ev_power_kw=0.
    )
    app.appliance_runs.saved["run"] = dict(id="run", revision=1, phase="queued", planned_start=t)
    end = t + timedelta(minutes=15)
    app.accepted = dict(
        format=6,
        revision=app.revision,
        activation=dict(request_id="prior"),
        goals=[dict(target_kwh=33.0, deadline=expiry)],
        intervals=[dict(start=t, end=expiry, withdrawal_kwh=0), dict(start=expiry, end=end, withdrawal_kwh=0)],
        flows=dict(import_kw=[9., 0.]),
        grants=[dict(revision=app.revision, members=["ev", "appliance/run"], expiry=expiry, caps=[(t, 1.)])],
        appliance=dict(id="run", revision=1, planned_start=t, accounting_end=expiry,
                       deadline=expiry, mean_duration_seconds=300),
    )
    run = app.appliance_runs.run
    assert app.start_permitted(run, t)
    app.observation = replace(app.observation, ev_kwh=33.0)
    assert app.control_permissions(t) == (True, True, False)
    assert not app.start_permitted(run, t)
    app.observation = replace(app.observation, ev_kwh=30.0)
    assert not app.start_permitted(run, expiry)
    run["phase"] = "cancelled"
    assert not app.control_permissions(t)[2]


@pytest.mark.asyncio
async def test_10_17_phone_change_uses_only_future_verified_option(app, monkeypatch):
    from test_v6_service import short, MIN
    from energymanager.domain import Goal, instant
    from energymanager.v6.request import Appliance
    from energymanager.v6.decisions import alternatives

    args = short()
    t = args["start"]
    args["execution"] = dict(args["execution"], capture=dict(application=True))
    args["goals"] = (Goal("d", "Daily", t + 15 * MIN, 100 * 10.30 / 60, "daily"),)
    args["appliances"] = (Appliance("flex", t, t + 15 * MIN, 900.0, ((0.0, 900.0), (900.0, 0.0)), 0.0),)
    result = search(args)
    options = alternatives(result.request, dict(proof=result.proof, options=result.resolutions))
    opt = next(x for x in options if x["change"] == "flex")
    assert instant(opt["first_action"]) > t
    snapshot = app.build_snapshot()
    monkeypatch.setattr(app, "now", lambda: t)
    app.appliance_runs.saved["run"] = dict(id="flex", phase="queued", revision=1)
    await app.publish_choices(snapshot, dict(status="conflict", id="pending", options=options))
    assert app.current_choices(t)
    keys = {"decision:" + row["question"] for row in app.current_choices(t)}
    assert set(app.notifications.pending) == keys
    await app.notifications.send_pending(app)
    assert not app.notifications.pending and set(app.store.get("notices")) == keys
    original = app.observation
    app.observation = replace(original, quarter_import_kwh=original.quarter_import_kwh+.001)
    await app.publish_choices(snapshot, dict(status="conflict", id="pending", options=options))
    assert not app.notifications.pending and not app.current_choices(t)
    assert all(row["state"] == "rechecking" for row in app.visible_choices(t))
    app.observation = original
    await app.publish_choices(snapshot, dict(status="conflict", id="new", options=options))
    old = app.revision
    app.approve(opt["id"], "granted", None, old)
    assert app.appliance_runs.run["deadline"] == opt["deadline"]
    assert not app.accepted and app.requested.is_set()
    with pytest.raises(ValueError):
        app.approve(opt["id"], "granted", None, old)


@pytest.mark.asyncio
@pytest.mark.parametrize("progressing", [False, True])
async def test_10_16_18_20_review_to_durable_mixed_authority(app, monkeypatch, progressing):
    from test_first_slice import tiny
    from energymanager.domain import Interval

    args = mixed(2.6)
    t = args["start"]
    appliance = dict(
        id="flex",
        revision=1,
        ready_at=t + timedelta(seconds=15),
        deadline=t + timedelta(seconds=915),
        mean_duration_seconds=900,
        idle_w=0.0,
        points=[dict(seconds=0, power_w=1620.0), dict(seconds=900, power_w=0.0)],
    )
    s = replace(
        tiny(),
        policy=replace(args["policy"], planning_budget_seconds=25),
        capabilities=args["caps"],
        observation=args["observation"],
        forecast_at=t,
        intervals=(Interval(t, t + timedelta(hours=168), 0.3, 0.0, 0.0),),
        goals=(replace(args["goals"][0], target_soc_percent=100 * (10 + 1.38 * 0.9 * 853 / 3600) / 60),)
        if progressing
        else args["goals"],
        hold_until=t + timedelta(seconds=12) if progressing else None,
        execution=dict(args["execution"], capture=dict(application=True)),
        appliance=appliance,
    )
    monkeypatch.setattr(app, "now", lambda: t)
    app.observation = s.observation
    app.appliance_runs.saved["run"] = dict(appliance, phase="queued")
    first = await app.calculate_plan(s, app.planning_request_id, monotonic() + 25)
    assert first.get("proposal"), first["status"]
    await app.publish_choices(s, first)
    choice = app.current_choices(t)[0]
    app.approve(choice["goal_id"], "granted", choice["proposed_peak_kw"], s.revision)
    assert not app.accepted
    app.requested.clear()
    fresh = replace(
        s, execution=dict(s.execution, capture=dict(application=True, answer=app.store.get("v6.answer")))
    )
    deadline = monotonic() + 25
    accepted = await app.calculate_plan(fresh, app.planning_request_id, deadline)
    assert accepted["status"] == "consented" and accepted["grants"]
    changed = replace(s.observation, quarter_import_kwh=0.01)
    assert admit(fresh, accepted, changed, t)[1]
    if not progressing:
        assert await app.record_admission(fresh, accepted, deadline, None)
        assert app.store.get("accepted")["grants"] == accepted["grants"]
        return
    # Prefix consumed during calculation. A lower actual import narrows
    # the conditional cap, without changing the consent or expiry.
    at = t + timedelta(seconds=10)
    app.observation = replace(s.observation, at=at, quarter_import_kwh=0.0007, ess_kwh=1.002)
    monkeypatch.setattr(app, "now", lambda: at)
    for observation in (
        replace(app.observation, monthly_peak_kw=4.0),
        replace(app.observation, ev_kwh=10.05),
        replace(app.observation, quarter_import_kwh=0.01),
    ):
        assert admit(fresh, accepted, observation, at, checked=True)[1]
    proposal = deepcopy(accepted["grants"][0])
    assert await app.record_admission(fresh, accepted, deadline, None), app.store.get("issues")
    residual = accepted["execution_admission"]["residual"]
    assert residual["attained"] == pytest.approx(residual["lower"])
    assert residual["lower"] > residual["comparison"]
    assert residual["caps"][0][1] < proposal["caps"][0][1]
    app.accepted = accepted
    app.ev_valid = app.ess_valid = app.conditional_valid = True
    assert app.control_plan(at)["grants"][0]["caps"] == residual["caps"]
    assert accepted["grants"][0] == proposal
    assert app.store.get("accepted")["grants"] == accepted["grants"]


@pytest.mark.parametrize("event", ["expiry", "fulfilled", "cancelled", "collective", "too_high"])
def test_16_18_20_independent_grants_at_application_boundary(app, event):
    from test_first_slice import tiny
    from test_publication_closed_loop import result_for, scheduled_flows
    from energymanager.domain import Goal
    from energymanager.live_peak import DirectPeak

    s = tiny(hours=1, house=3.0)
    q = s.observation.at
    at = q + timedelta(minutes=5)
    end = q + timedelta(minutes=15)
    s = replace(s, goals=(Goal("required", "SYNTHETIC", end, 60.0),))
    plan = result_for(s, scheduled_flows(s, [0.0] * len(s.intervals)))
    ev = dict(
        revision=app.revision, members=["ev"], expiry=at if event != "fulfilled" else end, caps=[(q, 1.25)]
    )
    cycle = dict(revision=app.revision, members=["appliance/run"], expiry=end, caps=[(q, 1.0)])
    if event == "collective":
        cycle["members"].append("ev")
    if event == "cancelled":
        ev["expiry"] = end
    run = dict(id="run", revision=2, phase="queued", planned_start=at, accounting_end=end)
    plan.update(
        revision=app.revision, grants=[ev, cycle], appliance=run.copy(), activation=dict(request_id="prior")
    )
    app.appliance_runs.saved["run"] = run
    app.accepted = plan
    app.ev_valid = app.ess_valid = app.conditional_valid = True
    app.observation = replace(s.observation, at=at, ev_kwh=24.0, quarter_import_kwh=0.35, monthly_peak_kw=3.1)

    def tick(t):
        o = replace(app.observation, at=t)
        direct = DirectPeak(3.0, o.quarter_import_kwh, o.monthly_peak_kw, 0.0, o.ess_kwh, 0.0, True)
        return app.controller.tick(
            o, t, app.control_plan(t), app.revision, *app.control_permissions(t), direct=direct
        )

    initial = tick(at - timedelta(seconds=1))
    assert initial.peak_limit_kw == 5.0
    if event == "fulfilled":
        app.observation = replace(app.observation, ev_kwh=40.0)
    if event == "collective":
        app.observation = replace(app.observation, ev_kwh=40.0)
    if event == "cancelled":
        app.changed("goal_cancelled", ev=True)
    if event == "too_high":
        app.observation = replace(app.observation, quarter_import_kwh=0.65)
    remaining = tick(at)
    assert remaining.peak_limit_kw == (3.1 if event == "collective" else 4.0)
    assert app.controller.peak_evidence["prefix_kwh"] >= app.observation.quarter_import_kwh
    assert app.start_permitted(run, at) == (event not in ("collective", "too_high"))
    if event == "collective":
        app.observation = replace(app.observation, quarter_import_kwh=0.20)
        assert not app.applicable_grants(at)
        assert app.start_permitted(run, at)
        # A late send must account for the displaced tail and mean deadline.
        task = plan["appliance"]
        for row in plan["intervals"]:
            row["dishwasher_kw"] = 0.3 if at.isoformat() <= row["start"] < end.isoformat() else 0.0
        task.update(
            deadline=end + timedelta(seconds=5),
            mean_duration_seconds=600,
            idle_w=0.0,
            points=[dict(seconds=0, power_w=300.0), dict(seconds=600, power_w=0.0)],
        )
        late = at + timedelta(seconds=2)
        assert app.start_permitted(run, late)
        task.update(deadline=end)
        assert not app.start_permitted(run, late)
        app.observation = replace(app.observation, quarter_import_kwh=0.28)
        assert not app.start_permitted(run, at)
    assert app.accepted["grants"] == [ev, cycle]
    app.observation = replace(app.observation, monthly_peak_kw=4.4)
    assert tick(end).peak_limit_kw == 4.4
    assert app.policy.automatic_peak_kw == s.policy.automatic_peak_kw


@pytest.mark.asyncio
async def test_18_20_lost_reply_after_newer_commit(app, monkeypatch):
    from test_plan_recovery import fixture_plan
    from test_first_slice import tiny, week
    from energymanager.execution import freeze_execution

    s = week(tiny())
    at = s.observation.at
    s = freeze_execution(s, None, {"phase": 1, "ready_at": at.isoformat()}, carry_ev_acknowledgements=True)
    app.observation = s.observation
    monkeypatch.setattr(app, "now", lambda: at)
    plan = fixture_plan(s, app.planning_request_id)
    newer = fixture_plan(s, "SYNTHETIC-newer")
    activate = app.store.activate_admission

    def lost(snapshot, result, current):
        assert activate(snapshot, result, current)
        assert app.store.activation_matches(s.digest, result)
        assert (
            app.store.record_admission(
                s, dict(newer, id="stage-next", candidate_for=newer["id"]), monotonic() + 5, lambda: True
            )
            == "adoption_candidate"
        )
        other, errors = admit(s, newer, s.observation, at)
        assert not errors
        other["activation"] = dict(
            candidate_id="stage-next", request_id=newer["request_id"], authorized_at=at.isoformat()
        )
        assert activate(s, other, lambda: True)
        assert not app.store.activation_matches(s.digest, result)
        raise StorageUnavailable("SYNTHETIC lost reply")

    monkeypatch.setattr(app.store, "activate_admission", lost)
    assert not await app.record_admission(s, plan, monotonic() + 10, None)
    assert app.store.decision(plan["id"])["disposition"] == "accepted"
    assert app.store.get("accepted")["id"] == newer["id"]
    assert app.accepted is None


def test_idle_total_cannot_disqualify_handover_or_supply_active_evidence():
    from test_ev_live_protection import example
    from energymanager.v6.handover import intervening

    s, plan = example(0.)
    for row in plan["intervals"]:
        row["dishwasher_kw"] = 0.
    at = s.observation.at + timedelta(seconds=10)
    progress = dict(usable=True, counter_at=at, counter_received_at=at - timedelta(hours=5),
                    delivery_bound_at=at, delivery_bound_kwh=303.)
    idle = replace(s.observation, at=at, ev_progress=progress)
    later = at + timedelta(seconds=1)
    gap = intervening(s, plan, idle, later, {}, None)
    assert gap and gap["ev_max_kwh"] == gap["forecast_ev_kwh"] == 0
    assert gap["import_max_kwh"] == pytest.approx(s.capabilities.grid_connection_kw / 3600)
    assert intervening(s, plan, idle, later, {}, (at - timedelta(minutes=5), at)) is None
    assert intervening(s, plan, replace(idle, ev_power_kw=1.38), later, {}, None) is None
    for issue in (dict(counter_stalled=True), dict(counter_issue="unavailable")):
        missing = replace(idle, ev_progress=dict(progress, **issue))
        assert intervening(s, plan, missing, later, {}, None) is None


@pytest.mark.asyncio
async def test_08_16_18_progress_before_conditional_activation(app, monkeypatch):
    from test_first_slice import tiny
    from energymanager.domain import Interval, Goal

    a = mixed(3.5, job=False)
    t = a["start"]
    clock = t + timedelta(seconds=10)
    progress = dict(
        entity_id="synthetic",
        usable=True,
        credited_kwh=0.0,
        valid_until=(t + timedelta(seconds=60)).isoformat(),
    )
    o = replace(a["observation"], ev_power_kw=2.76, ev_progress=progress)
    s = replace(
        tiny(),
        policy=replace(a["policy"], planning_budget_seconds=25),
        capabilities=replace(a["caps"], maximum_current_a=12, phases=(1,)),
        observation=o,
        forecast_at=t,
        intervals=(Interval(t, t + timedelta(hours=168), 0.3, 0.0, 0.0),),
        goals=(Goal("required", "SYNTHETIC", t + timedelta(minutes=15), 100 * 10.621 / 60),),
        execution=dict(
            a["execution"], charger=dict(force=2, phase=1, current_a=12), capture=dict(application=True)
        ),
    )
    monkeypatch.setattr(app, "now", lambda: clock)
    app.observation = o
    deadline = monotonic() + 25
    plan = await app.calculate_plan(s, app.planning_request_id, deadline)
    assert plan["status"] == "automatic", plan["status"]
    credit = 2.76 * 0.9 * 10 / 3600
    app.observation = replace(
        o,
        at=clock,
        quarter_import_kwh=3.06 * 10 / 3600,
        ev_kwh=10 + credit,
        ev_progress=dict(progress, credited_kwh=credit),
        ess_kwh=1.003,
    )
    assert not admit(s, plan, app.observation, clock, checked=True)[1]
    assert await app.record_admission(s, plan, deadline, None)
    proof = app.store.get("accepted")["execution_admission"]["residual"]
    assert proof["remaining_kwh"] == pytest.approx(0.621 - credit)
    assert proof["attained"] == pytest.approx(0.765)
    assert plan["goals"][0]["deadline"] == s.goals[0].deadline.isoformat()
    state = dict(s.execution["charger"], read_at=clock.isoformat())
    for delta in (0.5, 1.25):
        later = clock + timedelta(seconds=delta)
        hand, errors = admit(s, plan, app.observation, later, charger=state, checked=True)
        assert not errors, errors
        proof = hand["admission"]["residual"]
        assert proof["remaining_kwh"] == pytest.approx(0.621 - credit)
        assert proof["forecast_remaining_kwh"] == pytest.approx(0.621 - credit - 0.00069 * delta)
        assert hand["admission"]["ev_progress_kwh"] == credit
        assert proof["intervening"]["import_max_kwh"] == pytest.approx(6 * delta / 3600)
        assert proof["conservative_lower"] > proof["comparison"]
        assert admit(s, plan, app.observation, later, charger=dict(state, current_a=7), checked=True)[1]
    # Exercise the residual gate directly with already authenticated descriptors.
    # An opening sample from the previous quarter cannot carry its import debit
    # forward or replace a missing new-quarter reading.
    from energymanager.v6.handover import residual

    before = t - timedelta(milliseconds=500)
    older = replace(
        s,
        observation=replace(o, at=before, quarter_import_kwh=0.5),
        forecast_at=before,
        execution=dict(s.execution, commitment_until=before.isoformat()),
        intervals=(replace(s.intervals[0], start=before, end=before + timedelta(days=7)),),
    )
    (grant,) = plan["grants"]
    other = dict(grant, proposal="other", expiry=(t + timedelta(minutes=14)).isoformat())
    both = dict(plan, grants=[other, grant])
    current = residual(older, both, app.observation, later, state, None)
    assert current and current["prefix"] == app.observation.quarter_import_kwh
    assert grant["proposal"] in current["by_proposal"]
    assert residual(older, both, app.observation, later, state, (older.observation.at, clock)) is None
    other["expiry"] = grant["expiry"]
    both_live = residual(s, both, app.observation, later, state, None)
    assert both_live and set(both_live["by_proposal"]) == {grant["proposal"], "other"}
    assert both_live["caps"] == current["caps"]
    other["expiry"] = clock.isoformat()
    single = residual(s, both, app.observation, later, state, None)
    assert single and list(single["by_proposal"]) == [grant["proposal"]]
    # Advancing the clock alone must never skip the same checks.
    later = t + timedelta(seconds=0.5)
    assert admit(s, plan, o, later, charger=dict(state, force=1), checked=True)[1]
    assert admit(
        s,
        plan,
        o,
        later,
        charger=dict(state, pending={"phase": dict(value=2, requested_at=t.isoformat())}),
        checked=True,
    )[1]
    first, errors = admit(s, plan, o, later, charger=s.execution["charger"], checked=True)
    assert not errors and first["admission"]["residual"]["intervening"]["forecast_ev_kwh"] > 0
    assert first["admission"]["ev_progress_kwh"] == 0
    assert admit(s, plan, app.observation, t + timedelta(minutes=15), checked=True)[1]
    for change in (dict(ev_kwh=10.0), dict(quarter_import_kwh=0.02), dict(ev_progress=progress)):
        assert admit(s, plan, replace(app.observation, **change), clock, checked=True)[1]


@pytest.mark.asyncio
async def test_start_guard_uses_issued_stopped_limit_and_rechecks_coverage(app):
    from test_goe import ChargerFixture

    f = ChargerFixture()
    f.set("current", 16)
    f.refresh()
    f.ignore.add(f.actuators["current"])
    app.actuator = f.actuator
    app.now = lambda: f.at
    plan = dict(id="SYNTHETIC", grants=[], intervals=[dict(start=f.at, end=f.at + timedelta(minutes=5))])
    app.control_plan = lambda at: plan
    app.live_peak_inputs = lambda at: (None, False)
    app.control_permissions = lambda at: (True, True, True)
    covered = []
    app.controller.covered = lambda o, at, plan, index, kw, grants, direct: covered.append(kw) or len(covered) > 1
    f.actuator.start_guard = app.ev_start_covered
    command, app.observation = await f.tick(amps=6)
    assert app.charger_at(f.at)["current_a"] == 16 and not f.actuator.goe_control.pending
    f.refresh(2)
    await f.tick(amps=6)
    assert not any(data.get("option") == "2" for _, _, data in f.calls)
    await f.tick(amps=6)
    assert covered == [command.ev_kw, command.ev_kw]
    assert [data.get("option") for _, _, data in f.calls if "option" in data] == ["2"]
    assert not f.incidents


@pytest.mark.asyncio
async def test_phase_restart_rechecks_readiness_and_full_exposure_after_current_write(app):
    from test_goe import ChargerFixture

    f = ChargerFixture()
    app.actuator = f.actuator
    app.now = lambda: f.at
    plan = dict(id="SYNTHETIC", grants=[], intervals=[dict(start=f.at, end=f.at + timedelta(minutes=5))])
    app.control_plan = lambda at: plan
    app.live_peak_inputs = lambda at: (None, False)
    app.control_permissions = lambda at: (True, True, True)
    covered = []
    app.controller.covered = lambda o, at, plan, index, kw, grants, direct: covered.append(kw) or len(covered) > 1
    f.actuator.start_guard = app.ev_start_covered
    await f.tick(phases=3, amps=10)
    await f.advance(60, phases=3, amps=10)
    f.refresh()
    original = f.service

    async def transition_during_write(domain, service, data):
        await original(domain, service, data)
        if data["entity_id"] == f.actuators["current"]:
            app.observation = f.actuator.active_observation
            f.set("charger_status", 22)
            f.refresh(.1)

    f.service = transition_during_write
    command, app.observation = await f.tick(phases=3, amps=10)
    assert f.actuator.goe_control.current_limit == 10
    assert not covered and f.rows[f.actuators["force"]]["state"] == "1"
    f.set("charger_status", 4)
    f.refresh()
    await f.tick(phases=3, amps=10)
    assert f.rows[f.actuators["force"]]["state"] == "1"
    await f.tick(phases=3, amps=10)
    assert command.ev_kw == pytest.approx(6.9)
    assert covered == [command.ev_kw, command.ev_kw]
    assert f.rows[f.actuators["force"]]["state"] == "2"


@pytest.mark.asyncio
async def test_08_issued_ramp_legacy_pending_write_and_phase_readback(app):
    from test_goe import ChargerFixture
    from test_first_slice import tiny, week
    from test_plan_recovery import fixture_plan
    from energymanager.v6.handover import acknowledged

    f = ChargerFixture()
    f.set("force", 2)
    f.set("current", 8)
    f.refresh()
    await f.tick(amps=6, power=1.84)
    f.refresh()
    _, old = await f.tick(amps=6, power=1.61)
    app.actuator = f.actuator
    app.observation = old
    oldstate = app.charger_at(f.at)
    assert oldstate["current_a"] == 7 and oldstate["issued_current_a"] == 6 and not oldstate["pending"]
    base = week(tiny())
    shift = f.at - base.intervals[0].start
    from energymanager.execution import freeze_execution

    base = replace(
        base,
        intervals=tuple(replace(i, start=i.start + shift, end=i.end + shift) for i in base.intervals),
        forecast_at=f.at,
        observation=old,
    )
    snap = freeze_execution(base, None, oldstate, carry_ev_acknowledgements=True)
    plan = fixture_plan(snap, "ramp")
    f.refresh()
    _, app.observation = await f.tick(amps=6, power=1.38, generation=2)
    actual = app.charger_at(f.at)
    assert not actual["pending"] and actual["current_a"] == 6
    assert not app.transition_errors(snap, plan, f.at)

    # A calculation captured under protocol 4 before 6.2.5 may still carry a pending setting.
    oldstate = dict(oldstate, pending={"current": dict(value=6, requested_at=old.at.isoformat())})
    oldstate.pop("issued_current_a")
    snap = freeze_execution(base, None, oldstate, carry_ev_acknowledgements=True)
    plan = fixture_plan(snap, "legacy-ramp")
    assert acknowledged(oldstate, actual, f.at)
    assert not app.transition_errors(snap, plan, f.at)
    assert not acknowledged(oldstate, dict(actual, current_a=7), f.at)
    assert not acknowledged(oldstate, dict(actual, read_at=(old.at - timedelta(seconds=1)).isoformat()), f.at)
    wrong = deepcopy(plan)
    wrong["flows"]["ev_kw"][-1] = 1.0
    assert app.transition_errors(snap, wrong, f.at)

    f = ChargerFixture()
    app.actuator = f.actuator
    _, app.observation = await f.tick(phases=3)
    await f.advance(60, phases=3)
    phase = app.charger_at(f.at)
    assert phase["pending"]["phase"]["value"] == 2
    f.refresh()
    _, app.observation = await f.tick(phases=3, amps=9, generation=2)
    restart = app.charger_at(f.at)
    assert restart["issued_current_a"] == 9
    assert acknowledged(phase, restart, f.at)
    assert not acknowledged(phase, dict(restart, phase_restart=None), f.at)
    assert restart["pending"]["force"]["value"] == 2
    f.refresh(30)
    await f.tick(phases=3, amps=9, generation=2)
    f.refresh()
    _, o = await f.tick(phases=3, amps=9, generation=2, power=5.8)
    assert not f.actuator.delivery_fault and o.ev_phases == 3 and f.actuator.target_phase is None


@pytest.mark.asyncio
async def test_05_06_08_18_measured_return_refill_and_daily_replacement(app, monkeypatch):
    from test_ev_progress import C, P, update, sample
    from test_first_slice import tiny
    from energymanager.domain import Interval, Goal
    from energymanager.execution import freeze_execution

    ledger = app.ev_progress
    update(ledger, 0, 100.0)
    update(ledger, 5, 100.002)
    update(ledger, 10, 100.002, connected=False)
    returned = update(ledger, 1810, 100.002)
    assert returned.ev_state_known and returned.ev_kwh == sample().ev_kwh
    assert returned.ev_progress["uncertain"] and returned.ev_progress["credited_kwh"] == pytest.approx(.0018)
    observed = update(ledger, 1815, 100.002, soc=20.0)
    assert observed.ev_state_known and observed.ev_kwh == 20.0
    assert observed.ev_progress["baseline_revision"] == returned.ev_progress["baseline_revision"] + 1
    first = observed.at
    used = first - timedelta(minutes=165)
    reserve = app.controller.ess_reserve
    caps = replace(C, ac_charge_efficiency=1.0, ac_discharge_kw=0.0, dc_efficiency=1.0)
    floor = caps.ess_automatic_kwh
    reserve.observe(used, floor - 0.5, caps)
    app.policy = replace(
        P,
        planning_budget_seconds=30,
        billing_floor_kw=6.0,
        automatic_peak_kw=6.0,
        ev_value_eur_kwh=0.0,
        ess_value_eur_kwh=0.0,
    )
    deadline = first + timedelta(hours=1)
    plans = []
    for revision, minute, pv, deficit in [(1, 0, 3.0, 0.5), (2, 5, 0.0, 0.5), (3, 15, 0.0, 0.0)]:
        at = first + timedelta(minutes=minute)
        monkeypatch.setattr(app, "now", lambda: at)
        reading = update(ledger, 1815 + 60 * minute, 100.002, soc=20.0)
        app.observation = replace(reading, ess_kwh=floor - deficit, monthly_peak_kw=6.0, pv_dc_kw=pv)
        reserve.observe(at, floor - deficit, caps)
        event = reserve.snapshot(at, floor - deficit, floor)
        assert bool(event) == bool(deficit)
        app.revision = revision
        goal = Goal("daily", "SYNTHETIC", deadline, 44.0 + revision, "daily", revision=revision)
        app.goals = (goal,)
        app.request_plan("synthetic goal revision", restart=True)
        app.requested.clear()
        end = first + timedelta(minutes=15)
        coverage = (Interval(at, end, 0.5, 0.0, pv),) if at < end else ()
        s = replace(
            tiny(),
            policy=app.policy,
            revision=revision,
            capabilities=caps,
            observation=app.observation,
            forecast_at=at,
            intervals=(*coverage, Interval(end, at + timedelta(hours=168), 0.5, 0.0, 0.0)),
            goals=(goal,),
        )
        s = freeze_execution(s, None, dict(phase=1, force=1, current_a=6), carry_ev_acknowledgements=True)
        s = replace(
            s, execution=dict(s.execution, ess_reserve_recovery=event, capture=dict(application=True))
        )
        cutoff = monotonic() + 30
        plan = await app.calculate_plan(s, app.planning_request_id, cutoff)
        assert plan["status"] == "verified", plan["status"]
        assert not admit(s, plan, app.observation, at, checked=True)[1], admit(
            s, plan, app.observation, at, checked=True
        )[1]
        assert not app.transition_errors(s, plan, at)
        assert await app.record_admission(s, plan, cutoff, None), (app.status, app.error)
        assert app.store.get("accepted")["id"] == plan["id"]
        assert plan["goals"][0]["shortfall_kwh"] < 1e-9 and not plan["grants"]
        assert plan["goals"][0]["target_kwh"] == pytest.approx(goal.target(caps, app.policy))
        assert plan["flows"]["ev_energy"][0] == 20.0
        assert plan["execution_admission"]["previous"] == (plans[-1]["id"] if plans else None)
        app.accepted = plan
        plans.append(plan)
        if revision == 2:
            from energymanager.control import FastControl

            control = FastControl(caps, s.policy)
            sample_now = replace(app.observation, house_kw=0.5, pv_ac_kw=0.0, ess_power_kw=0.0)
            first_cmd = control.tick(sample_now, at, plan, revision)
            assert first_cmd.ess_kw < 0, (first_cmd, plan["flows"]["grid_store"][:3], control.peak_evidence)
            after = at + timedelta(seconds=1)
            restored = replace(sample_now, at=after, ess_kwh=floor)
            assert control.tick(restored, after, plan, revision).ess_kw == 0
    assert max(plans[0]["flows"]["dc_store"]) > 0
    assert max(plans[1]["flows"]["ac_in"]) > 0
    assert max(plans[2]["flows"]["ac_in"]) == 0 and reserve.used_at is None


@pytest.mark.parametrize("restored", [False, True])
async def test_10_16_17_independent_running_prefix_under_distinct_options(app, monkeypatch, restored):
    from test_v6_service import short, split, MIN
    from energymanager.domain import Goal
    from energymanager.v6.request import Appliance
    from energymanager.v6.decisions import alternatives

    a = short()
    t = a["start"]
    a["goals"] = (Goal("d", "Daily", t + 20 * MIN, 100 * 10.30 / 60, "daily"),)
    running = Appliance(
        "running",
        t - 2 * MIN,
        t + 30 * MIN,
        1500.0,
        ((0.0, 200.0), (1500.0, 0.0)),
        0.0,
        actual_start=t - 2 * MIN,
    )
    a["appliances"] = (
        Appliance("flex", t + 5 * MIN, t + 20 * MIN, 900.0, ((0.0, 900.0), (900.0, 0.0)), 0.0),
        running,
    )
    a["hold"] = t + 5 * MIN
    split(a, {"house": (2.0, 0.1)}, 5)
    split(a, {"purchase": (0.1, 0.2)}, 2)
    s = search(a)
    options = alternatives(s.request, dict(proof=s.proof, options=s.resolutions))
    assert {o["change"] for o in options} == {"flex", "d"}
    # Independently solve the prior running obligation. Only the admission
    # marker and lifecycle grant descriptors are fixture data here.
    prior = search(dict(a, appliances=(running,), goals=()))
    assert prior.best and prior.disposition() == "verified"
    from energymanager.publication import mapped

    plan = mapped(
        replace(app.build_snapshot(), appliance=dict(id="running", revision=1)),
        prior.request,
        prior.best.candidate,
        dict(audit=prior.best.audit, diagnostic_inputs=dict(grants=())),
    )
    app.revision = 1
    app.observation = a["observation"]
    app.appliance_runs.saved["run"] = dict(id="running", revision=1, phase="running")
    grant = dict(members=["appliance/running"], revision=1, expiry=t + 4 * MIN, caps=[(t, 0.55)])
    disputed = dict(grant, members=["appliance/running", "ev"])
    plan.update(
        revision=1,
        format=6,
        activation=dict(request_id="prior"),
        admission=dict(passed=True),
        grants=[grant, disputed],
        goals=[dict(target_kwh=10.30, deadline=t + 20 * MIN)],
    )
    app.accepted = plan
    app.ev_valid = app.ess_valid = app.conditional_valid = True
    app.pending_decision = dict(
        conflict=True,
        revision=1,
        options=options,
        basis=app.decision_basis(),
        choices=[],
        decision="SYNTHETIC",
    )
    for minute in (1, 3):
        at = t + minute * MIN
        app.observation = replace(app.observation, at=at)
        assert app.control_permissions(at) == (True, True, True)
        assert app.control_plan(at)["grants"] == [grant]
    assert app.control_permissions(t + 4 * MIN) == (True, True, False)
    assert app.control_permissions(t + 5 * MIN) == (False, False, False)
    options[0]["continuation"][1]["ess_kw"] = 1.0
    assert app.control_permissions(at) == (False, False, False)
    options[0]["continuation"][1]["ess_kw"] = 0.0
    app.observation = replace(app.observation, quarter_import_kwh=0.12)
    app.refresh_decisions(at)
    assert app.pending_decision["withdrawn"] and not app.applicable_grants(at)
    # Fresh publication binds the verified alternatives to the independently
    # admitted work and to the actual measured prefix, even after withdrawal.
    from test_first_slice import tiny

    plan["id"] = "prior-active"
    app.goals = a["goals"]
    app.observation = replace(a["observation"], quality="measured")
    monkeypatch.setattr(app, "now", lambda: at)
    ref = replace(tiny(), observation=app.observation, revision=app.revision)
    await app.publish_choices(ref, dict(status="conflict", id="advice", options=options))
    assert len(app.current_choices(at)) == 2
    for seconds in (60, 120, 180):
        at = t + timedelta(seconds=seconds)
        app.observation = replace(app.observation, at=at, quarter_import_kwh=seconds * 1.8 / 3600)
        app.refresh_decisions(at)
        assert not app.current_choices(at)
        assert app.control_permissions(at) == (False, True, True)
        assert app.applicable_grants(at) == [grant]
        with pytest.raises(ValueError):
            app.approve(options[0]["id"], "granted", None, app.revision)
    assert app.control_permissions(t + 5 * MIN) == (False, False, False)
    good = app.observation
    with monkeypatch.context() as stale:
        stale.setattr(app, "observation_times", lambda: (t, at))
        assert app.control_permissions(at) == (False, False, False)
    for bad in (dict(ess_kwh=0.0), dict(quarter_import_kwh=0.22), dict(connected=False)):
        app.observation = replace(good, **bad)
        assert app.control_permissions(at) == (False, False, False)
    app.observation = good
    # Regenerate both options at a new opening and resolve explicitly.
    fresh = dict(a, start=at, observation=good, started=monotonic())
    fresh["execution"] = dict(a["execution"], commitment_until=at.isoformat())
    fresh["readings"] = tuple(
        replace(x, value=getattr(good, x.field), sampled=at, received=at, valid_until=at + MIN)
        for x in a["readings"]
    )
    fresh["series"] = tuple(
        replace(
            x,
            periods=tuple(
                replace(z, start=max(at, z.start), end=z.end + (at - t) if z == x.periods[-1] else z.end)
                for z in x.periods
                if z.end > at
            ),
        )
        for x in a["series"]
    )
    updated = search(fresh)
    opts = alternatives(updated.request, dict(proof=updated.proof, options=updated.resolutions))
    assert len(opts) == 2 and not {x["id"] for x in opts}.intersection(x["id"] for x in options)
    await app.publish_choices(replace(ref, observation=good), dict(status="conflict", id="new", options=opts))
    assert len(app.current_choices(at)) == 2
    if restored:
        # A fresh solar forecast removes competition without changing either deadline.
        cleared = search(split(dict(fresh), {"pv_ac": (0.0, 1.0)}, 2))
        assert cleared.best and cleared.disposition() == "verified"
        assert cleared.request.goals == updated.request.goals
        assert cleared.request.appliances == updated.request.appliances
        await app.publish_choices(replace(ref, observation=good), dict(status="verified", id="resolved"))
        assert not app.current_choices(at) and not app.store.get("v6.pending")
        with pytest.raises(ValueError):
            app.approve(opts[0]["id"], "granted", None, 1)
        assert app.goals[0].deadline == a["goals"][0].deadline
        return
    chosen = next(x for x in opts if x["kind"] == "target")
    app.approve(chosen["id"], "granted", None, 1)
    assert not app.pending_decision and app.goals[0].deadline.isoformat() == chosen["deadline"]


@pytest.mark.asyncio
async def test_08_16_18_worker_churn_before_durable_admission(app, monkeypatch):
    from test_first_slice import tiny
    from energymanager.domain import Interval, Goal
    from energymanager.control import FastControl
    from energymanager.live_peak import DirectPeak

    a = mixed(3.5, job=False)
    t = a["start"]
    caps = replace(a["caps"], maximum_current_a=12, phases=(1,))
    policy = replace(a["policy"], planning_budget_seconds=25)
    app.controller = FastControl(caps, policy)
    app.policy = policy
    clock = t

    def meter(seconds, lag=0.0):
        credit = 0.00069 * (seconds - lag)
        stamp = t + timedelta(seconds=seconds)
        return replace(
            a["observation"],
            at=stamp,
            quality="measured",
            ev_power_kw=2.76,
            ev_kwh=10 + credit,
            quarter_import_kwh=3.06 * (seconds - (meter_delay if lag else 0.0)) / 3600,
            ess_kwh=1.0 + seconds * 0.0001,
            ev_progress=dict(
                entity_id="synthetic",
                usable=True,
                credited_kwh=credit,
                counter_received_at=(stamp - timedelta(seconds=lag)).isoformat(),
                valid_until=(stamp + timedelta(seconds=30)).isoformat(),
            ),
        )

    monkeypatch.setattr(app, "now", lambda: clock)
    monkeypatch.setattr(
        app,
        "charger_at",
        lambda now: dict(force=2, phase=1, current_a=12, read_at=(now - timedelta(seconds=0.1)).isoformat()),
    )

    def clocks():
        return app.observation.at - timedelta(seconds=meter_delay), app.observation.at - timedelta(
            seconds=0.2
        )

    monkeypatch.setattr(app, "observation_times", clocks)
    activated = app.store.activate_admission
    for start in (0, 20, 40):
        app.request_plan("SYNTHETIC asynchronous handover", restart=True)
        app.requested.clear()
        identity = app.planning_request_id
        meter_delay = {0: 0.0, 20: 0.1, 40: 0.3}[start]
        clock = t + timedelta(seconds=start)
        app.observation = meter(start)
        snap = replace(
            tiny(),
            policy=policy,
            capabilities=caps,
            observation=app.observation,
            forecast_at=clock,
            intervals=(Interval(clock, clock + timedelta(days=7), 0.3, 0.0, 0.0),),
            goals=(Goal("required", "SYNTHETIC", t + timedelta(minutes=15), 100 * 10.621 / 60),),
            execution=dict(
                a["execution"],
                charger=app.charger_at(clock),
                commitment_until=clock.isoformat(),
                capture=dict(application=True),
            ),
        )
        stages = []

        def progress(stage):
            nonlocal clock
            if len(stages) < 5:
                stages.append(stage)
                app.observation = meter(start + 2 * len(stages), 0.25)
                clock = app.observation.at + timedelta(seconds=0.5)

        cutoff = monotonic() + 25
        plan = await app.engine.calculate(snap, identity, cutoff, progress)
        assert len(stages) >= 3 and plan["status"] == "automatic", plan["status"]
        original = deepcopy(plan["grants"])

        def written(*args):
            nonlocal clock
            result = activated(*args)
            app.observation = meter(start + 15, 0.125)
            clock = app.observation.at + timedelta(seconds=0.375)
            return result

        monkeypatch.setattr(app.store, "activate_admission", written)
        assert await app.record_admission(snap, plan, cutoff, None), app.error
        assert app.store.activation_matches(snap.digest, plan)
        assert plan["grants"] == original and monotonic() < cutoff
        assert plan["admission"]["previous"] == (app.accepted or {}).get("id")
        app.accepted = plan
        app.ev_valid = app.ess_valid = app.conditional_valid = True
        proof = plan["admission"]["residual"]
        assert proof["remaining_kwh"] == pytest.approx(0.621 - 0.00069 * (start + 2 * len(stages) - 0.25))
        assert proof["forecast_remaining_kwh"] == pytest.approx(proof["remaining_kwh"] - 0.00069 * 0.75)
        control = app.control_plan(clock)
        assert control["handover_bound"]["at"] == clock.isoformat()
        o = app.observation
        direct = DirectPeak(3.06, o.quarter_import_kwh, 2.5, 0.0, o.ess_kwh, 0.0, True)
        cmd = app.controller.tick(
            o, clock, control, app.revision, *app.control_permissions(clock), direct=direct
        )
        assert cmd.peak_limit_kw == pytest.approx(3.06)
        assert (
            app.controller.peak_evidence["prefix_kwh"]
            >= o.quarter_import_kwh + 6 * (0.375 + meter_delay) / 3600 - 1e-12
        )
        assert app.observation == o and plan["request_id"] == identity
        assert cmd.current_a == 0
        # A fresh total covers the uncertainty. It does not erase the live
        # integrated prefix, even if a later sensor value goes backwards.
        clock = t + timedelta(seconds=start + 16)
        app.observation = meter(start + 16)
        fresh = replace(direct, prefix_at=clock, prefix_kwh=app.observation.quarter_import_kwh)
        cmd = app.controller.tick(
            app.observation,
            clock,
            app.control_plan(clock),
            app.revision,
            *app.control_permissions(clock),
            direct=fresh,
        )
        assert cmd.current_a == 12, app.controller.peak_evidence
        assert app.controller.peak_evidence["prefix_kwh"] == pytest.approx(fresh.prefix_kwh)
        print(start, stages, cmd.current_a, proof["intervening"])


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_delay", [0, 30])
async def test_16_generated_independent_coverage(app, monkeypatch, stop_delay):
    from test_first_slice import tiny
    from energymanager.domain import Interval, Goal
    from energymanager.v6.archive import unpack
    from energymanager.publication import check_execution_context
    from energymanager.control import FastControl

    a = mixed(3.5, job=False)
    t = a["start"]
    minute = timedelta(minutes=1)
    progress = dict(
        entity_id="synthetic", usable=True, credited_kwh=0.0, valid_until=(t + 31 * minute).isoformat()
    )
    s = replace(
        tiny(),
        policy=replace(a["policy"], planning_budget_seconds=40),
        capabilities=replace(a["caps"], maximum_current_a=12, phases=(1,)),
        observation=replace(a["observation"], ev_power_kw=2.76, ev_progress=progress),
        forecast_at=t,
        intervals=(Interval(t, t + timedelta(days=7), 0.3, 0.0, 0.0),),
        goals=(Goal("required", "SYNTHETIC", t + 15 * minute, 100 * 10.621 / 60),),
        execution=dict(
            a["execution"], charger=dict(force=2, phase=1, current_a=12), capture=dict(application=True)
        ),
        appliance=dict(
            id="flex",
            revision=1,
            ready_at=t + 15 * minute,
            deadline=t + 30 * minute,
            mean_duration_seconds=900,
            idle_w=0.0,
            points=[dict(seconds=0, power_w=2600.0), dict(seconds=900, power_w=0.0)],
        ),
    )
    app.observation = s.observation
    app.policy = s.policy
    app.controller = FastControl(s.capabilities, s.policy)
    app.appliance_runs.saved["run"] = dict(s.appliance, phase="queued")
    clock = t
    monkeypatch.setattr(app, "now", lambda: clock)
    cutoff = monotonic() + 40
    plan = await app.calculate_plan(s, app.planning_request_id, cutoff)
    evidence = unpack(plan["evidence"])
    assert plan["status"] == "automatic", (plan["status"], evidence.get("misses", [])[:5])
    assert len(evidence["independent"]) == 2 and len(plan["grants"]) == 2
    assert {tuple(g["members"]) for g in plan["grants"]} == {("ev",), ("appliance/flex",)}
    check_execution_context(s, s, plan)

    from energymanager.v6.archive import pack

    bad = dict(evidence, independent=evidence["independent"][:1])
    with pytest.raises(ValueError):
        check_execution_context(s, s, dict(plan, evidence=pack(bad)))
    elapsed = 10
    clock = t + timedelta(seconds=10.5)
    credit = 0.00069 * elapsed
    app.observation = replace(
        s.observation,
        at=t + timedelta(seconds=elapsed),
        quarter_import_kwh=3.06 * elapsed / 3600,
        ev_kwh=10 + credit,
        ess_kwh=1.003,
        ev_progress=dict(progress, credited_kwh=credit),
    )
    assert await app.record_admission(s, plan, cutoff, None), app.error
    app.accepted = plan
    app.ev_valid = app.ess_valid = app.conditional_valid = True
    assert len(app.applicable_grants(clock)) == 2
    proof = plan["execution_admission"]["residual"]
    assert len(proof["by_proposal"]) == 2 and len(proof["checks"]) == 2
    assert app.control_plan(clock)["handover_bound"]["forecast_ev_kwh"] > 0
    assert proof["remaining_kwh"] == pytest.approx(0.621 - credit)
    # Closed loop. Only the prior command drives the synthetic meter. The
    # already acknowledged opening continues until the first control tick.
    from energymanager.live_peak import DirectPeak

    power = s.observation.ev_power_kw
    measured = credit
    imported = app.observation.quarter_import_kwh
    stopped = None
    for second in range(11, 901):
        clock = t + timedelta(seconds=second)
        measured += power * s.capabilities.ev_efficiency / 3600
        imported += (power + 0.3) / 3600
        prefix = imported if second < 900 else 0.0
        app.observation = replace(
            app.observation,
            at=clock,
            quarter_import_kwh=prefix,
            ev_kwh=10 + measured,
            ev_power_kw=power,
            ev_progress=dict(progress, credited_kwh=measured, counter_received_at=clock.isoformat()),
        )
        direct = DirectPeak(power + 0.3, prefix, 2.5, 0.0, 1.003, 0.0, True, prefix_at=clock)
        cmd = app.controller.tick(
            app.observation,
            clock,
            app.control_plan(clock),
            app.revision,
            *app.control_permissions(clock),
            direct=direct,
        )
        if not cmd.current_a and stopped is None:
            stopped = second
        if stopped is None or second >= stopped + stop_delay:
            power = cmd.ev_kw
        if second < 870:
            assert cmd.current_a == 12, (second, cmd, app.controller.peak_evidence)
        else:
            assert cmd.required_stop and not cmd.current_a
    # A 31 s response would spill into the independently full 2.9 kW quarter.
    # A quicker stop leaves a measurable shortfall. No credit for the difference.
    assert stopped == 870
    assert measured == pytest.approx(0.621 - (30-stop_delay)*.00069)
    assert imported == pytest.approx(0.765 - (30-stop_delay)*2.76/3600)
    assert cmd.ev_kw == 0 and cmd.peak_limit_kw == pytest.approx(2.9)
    live = app.applicable_grants(clock)
    assert len(live) == 1 and live[0]["members"] == ["appliance/flex"]
    # If withdrawal is still outstanding at the reset, the appliance
    # cannot rely on its entire independent grant until power clears.
    app.observation = replace(app.observation, ev_power_kw=2.76)
    assert not app.start_permitted(dict(s.appliance, planned_start=clock), clock)
    app.observation = replace(app.observation, ev_power_kw=0.)
    assert app.start_permitted(dict(s.appliance, planned_start=clock), clock)
    app.appliance_runs.saved["run"]["phase"] = "finished"
    assert not app.applicable_grants(clock)


@pytest.mark.asyncio
@pytest.mark.parametrize("recovering", [False, True])
async def test_05_16_two_quarter_residual(app, monkeypatch, recovering):
    from test_first_slice import tiny
    from energymanager.domain import Goal, Interval
    from energymanager.control import FastControl
    from energymanager.ess_reserve import EssReserve

    a = mixed(3.5, job=False)
    t = a["start"]
    goal = Goal("service", "SYNTHETIC", t + timedelta(minutes=30), 100 * 11.242 / 60)
    caps = replace(
        a["caps"],
        maximum_current_a=12,
        phases=(1,),
        ess_min_kwh=1.4 if recovering else 0.4,
        battery_charge_kw=2.0 if recovering else 0.0,
        ac_charge_kw=2.0 if recovering else 0.0,
    )
    progress = dict(
        entity_id="synthetic",
        usable=True,
        credited_kwh=0.0,
        valid_until=(t + timedelta(minutes=31)).isoformat(),
    )
    reserve = EssReserve(t - timedelta(hours=4) if recovering else None)
    s = replace(
        tiny(),
        policy=replace(a["policy"], planning_budget_seconds=40),
        capabilities=caps,
        observation=replace(a["observation"], ev_power_kw=2.76, ev_progress=progress),
        forecast_at=t,
        intervals=(Interval(t, t + timedelta(days=7), 0.3, 0.0, 0.0),),
        goals=(goal,),
        execution=dict(
            a["execution"],
            charger=dict(force=2, phase=1, current_a=12),
            capture=dict(application=True),
            ess_reserve_recovery=reserve.snapshot(t, 1.0, caps.ess_automatic_kwh),
        ),
    )
    app.controller = FastControl(caps, s.policy)
    app.controller.ess_reserve = reserve
    app.observation = s.observation
    clock = t
    monkeypatch.setattr(app, "now", lambda: clock)
    cutoff = monotonic() + 40
    plan = await app.calculate_plan(s, app.planning_request_id, cutoff)
    from energymanager.v6.archive import unpack

    assert plan["status"] == "automatic", (plan["status"], unpack(plan["evidence"]).get("misses", [])[:5])
    assert len(plan["grants"][0]["caps"]) == 2
    # Rollover is a residual replay only. Activate within the request budget.
    for seconds in (910, 10):
        observed = t + timedelta(seconds=seconds)
        clock = observed + timedelta(seconds=0.5)
        credit = 0.00069 * seconds
        current = dict(progress, credited_kwh=credit)
        o = replace(
            s.observation,
            at=observed,
            ev_kwh=10 + credit,
            ev_progress=current,
            ess_kwh=1.0 if recovering else 1.01,
            quarter_import_kwh=3.06 * (seconds % 900) / 3600,
        )
        app.observation = o
        accepted, errors = admit(s, plan, o, clock, checked=True)
        assert not errors, errors
        proof = accepted["admission"]["residual"]
        assert len(proof["caps"]) == (2 if seconds == 10 else 1)
        assert proof["remaining_kwh"] == pytest.approx(1.242 - credit)
        assert proof["forecast_remaining_kwh"] < proof["remaining_kwh"]
        assert proof["expiry"] == plan["grants"][0]["expiry"]
        assert all(value <= dict(plan["grants"][0]["caps"])[q] for q, value in proof["caps"])
        assert admit(s, plan, replace(o, quarter_import_kwh=0.03), clock, checked=True)[1]
        if recovering:
            assert proof["recovery_origin"] == reserve.used_at.isoformat()
            assert admit(s, plan, replace(o, ess_kwh=1.4), clock, checked=True)[1]
    assert await app.record_admission(s, plan, cutoff, None)
    assert app.store.get("accepted")["execution_admission"]["residual"]["remaining_kwh"] == pytest.approx(
        1.242 - credit
    )
