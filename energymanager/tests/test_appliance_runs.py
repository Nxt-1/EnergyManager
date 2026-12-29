"""Persistent M2 lifecycle against deterministic fake Home Connect and notifications."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from energymanager.appliance_runs import ApplianceRuns
from energymanager.domain import Policy, instant
from energymanager.execution import freeze_execution
from energymanager.planner import Planner
from energymanager.publication import admit
from test_bosch import AT, bosch as bosch_fixture, cycle, ECO, INTENSIVE, tick
from test_first_slice import tiny


bosch = bosch_fixture


@pytest.fixture
async def managed(bosch):
    identity=await cycle(bosch)
    profiles=bosch.profiles
    assert profiles.members("dishwasher/"+ECO) == [identity]
    app=bosch.app
    app.appliance_profiles=profiles
    app.policy=Policy(control_enabled=True)
    app.revision=1
    app.accepted=None
    app.start_permitted=lambda run,at:True  # manager tests isolate device eligibility
    app.house_mismatch_since=None
    app.observation=replace(tiny().observation,at=app.now(),quality="measured")
    app.requests=[]
    def changed(reason):
        app.revision+=1
        app.requests.append(reason)
    app.changed=changed
    app.request_plan=lambda reason:app.requests.append(reason)
    async def inform(*args):
        app.notices.append(args)
        return True
    app.notices=[]
    app.notifications=SimpleNamespace(target=None,inform=inform)
    bosch.app.ha.set("operation","ready")
    bosch.app.ha.rows["sensor.synthetic_refoss"]["state"]="5"
    app.appliance_runs=ApplianceRuns(app)
    await bosch.poll()
    yield app.appliance_runs


async def ready(manager,**changes):
    return await manager.action("ready",{"revision":manager.saved["revision"],"program":ECO,
        "deadline":(manager.app.now()+timedelta(hours=1)).isoformat(),**changes})


def accept(manager,seconds=0):
    app=manager.app
    plan={"id":"SYNTHETIC-joint-"+str(app.revision),"revision":app.revision,"forecast_at":app.now().isoformat(),
          "admission":{"passed":True},"appliance":{**manager.context(),
          "planned_start":(app.now()+timedelta(seconds=seconds)).isoformat(),
          "estimated_finish":(app.now()+timedelta(seconds=25)).isoformat()}}
    app.accepted=plan
    manager.accepted(plan)
    return plan


async def test_ready_persists_without_operating_and_native_delay_or_unseen_asap_blocks(managed):
    manager=managed
    app=manager.app
    preview=await manager.action("preview",{"program":ECO,"deadline":(app.now()+timedelta(seconds=1)).isoformat()})
    assert preview["asap"] and preview["warning"]
    with pytest.raises(ValueError,match="warning"):
        await ready(manager,deadline=preview["deadline"])
    assert manager.run is None
    app.ha.set("delay","60")
    with pytest.raises(ValueError,match="Turn off delayed start"):
        await ready(manager)
    app.ha.set("delay","0")
    await ready(manager,deadline=preview["deadline"],accept_asap=True)
    restored=ApplianceRuns(app)
    assert restored.run["phase"]=="queued" and restored.run["asap"]
    assert restored.reconciled is False and app.ha.calls==[]


async def test_scheduled_start_is_one_attempt_and_restart_waits_for_feedback(managed):
    manager=managed
    app=manager.app
    await ready(manager)
    accept(manager)
    await app.appliance_profiles.bosch.poll()
    assert manager.run["phase"]=="starting" and len(app.ha.calls)==1
    restored=ApplianceRuns(app)
    app.appliance_runs=restored
    await app.appliance_profiles.bosch.poll()
    assert len(app.ha.calls)==1
    before=app.now()
    app.now=lambda:before+timedelta(seconds=35)
    await app.appliance_profiles.bosch.poll()
    assert restored.run["phase"]=="attention" and len(app.ha.calls)==1
    app.ha.set("operation","run")
    await app.appliance_profiles.bosch.poll()
    assert restored.run["phase"]=="running" and len(app.ha.calls)==1
    app.ha.set("operation","finished")
    app.now=lambda:before+timedelta(seconds=40)
    await app.appliance_profiles.bosch.poll()
    assert restored.run["phase"]=="finished"


async def test_restart_rebuilds_queued_curve_with_an_unrepresentable_edge(managed):
    app = managed.app
    await ready(managed)
    run = managed.run
    revision = run["revision"]
    # A cached pre-fix curve can still have a floating-point timestamp difference.
    run["profile"]["points"].insert(1, dict(seconds=5.000000953674316, power_w=200))
    managed.persist()

    app.appliance_runs = restored = ApplianceRuns(app)
    await app.appliance_profiles.bosch.poll()
    assert restored.run["revision"] == revision + 1
    assert restored.run["profile"] == await restored.profile(ECO)
    assert restored.run["phase"] == "queued" and not app.ha.calls


@pytest.mark.parametrize("change", ["none", "at_limit", "spent", "stale", "late"])
async def test_scheduled_start_rechecks_after_bosch_read(managed, change):
    from energymanager.control import FastControl
    from energymanager.service import Application

    app = managed.app
    at = app.now()
    await ready(managed)
    plan = accept(managed)
    end = AT + timedelta(minutes=15)
    plan["appliance"]["accounting_end"] = (at + timedelta(seconds=25)).isoformat()
    plan.update(activation=dict(request_id="synthetic"), grants=[],
                intervals=[dict(start=at, end=end, dishwasher_kw=.1)], flows=dict(import_kw=[.1]))
    app.controller = FastControl(tiny().capabilities, app.policy)
    app.actuator = app.live_ha = None
    app.ess_valid = True
    app.conditional_valid = False
    app.pending_decision = {}
    app.observation_times = lambda: (AT - timedelta(seconds=1), at)
    app.applicable_grants = Application.applicable_grants.__get__(app)
    app.start_permitted = Application.start_permitted.__get__(app)
    app.observation = replace(app.observation, quarter_import_kwh=.01)
    assert not app.start_permitted(managed.run, at)  # Positive total from the previous quarter.
    app.observation = replace(app.observation, quarter_import_kwh=0.)
    assert app.start_permitted(managed.run, at)
    app.observation_times = lambda: (at, at)

    def during_read():
        if change == "spent":
            app.observation = replace(app.observation, quarter_import_kwh=.625)
        if change == "stale":
            app.observation = replace(app.observation, at=at - timedelta(seconds=30))
            app.now = lambda: at + timedelta(seconds=1)
        if change == "at_limit":
            app.now = lambda: at + timedelta(seconds=15)
        if change == "late":
            app.now = lambda: at + timedelta(seconds=16)

    app.ha.on_read = during_read
    await managed.execute()
    if change in ("none", "at_limit"):
        assert len(app.ha.calls) == 1 and managed.run["phase"] == "starting"
    else:
        assert not app.ha.calls and managed.run["phase"] == "queued"
        assert managed.run["planned_start"] is None
        assert "dishwasher_start_guard_changed" in app.requests


@pytest.mark.parametrize("churn",[False,True])
async def test_default_v6_bosch_start_reaches_the_fake_home_connect_service(managed,churn):
    manager = managed
    app = manager.app
    await ready(manager)
    at = app.now()
    base = tiny(hours=1, planning_budget_seconds=4)
    shift = at - base.intervals[0].start
    snapshot = replace(base, observation=replace(app.observation, at=at), forecast_at=at, revision=app.revision,
                       intervals=tuple(replace(i, start=i.start + shift, end=i.end + shift) for i in base.intervals),
                       appliance=manager.context())
    snapshot = freeze_execution(snapshot, None, {"phase": 1, "ready_at": at.isoformat()},
                                carry_ev_acknowledgements=True)
    import asyncio
    from test_first_slice import week
    snapshot=week(snapshot)
    if churn:
        from energymanager.domain import Goal
        snapshot=replace(snapshot,goals=(Goal("shared","SYNTHETIC",at+timedelta(hours=1),42.),))
    plan=await asyncio.to_thread(Planner().plan,snapshot)
    assert plan["valid"] and plan["format"]==6
    accepted, errors = admit(snapshot, plan, snapshot.observation, at)
    assert not errors
    app.accepted = accepted
    manager.accepted(accepted)
    planned_start = instant(manager.run["planned_start"])
    app.now = lambda: planned_start
    app.observation = replace(app.observation, at=planned_start)
    if churn:
        # Exercise the application guard with real mapped schedules and
        # synthetic loss of a prior permission at the device send boundary.
        from energymanager.service import Application
        from energymanager.control import FastControl
        app.controller=FastControl(snapshot.capabilities,snapshot.policy)
        app.actuator=None  # No pending device operations in this synthetic meter scenario.
        app.policy=replace(snapshot.policy,control_enabled=True)
        app.ev_valid=app.ess_valid=app.conditional_valid=True
        app.revoked_members=set()
        app.grant_revision=app.live_residual=None
        app.pending_decision={}
        app.live_ha=None  # The fixture supplies quarter totals directly without a P1 subscription.
        app.observation_times=lambda:None
        app.start_permitted=Application.start_permitted.__get__(app)
        app.ev_progress_current=Application.ev_progress_current.__get__(app)
        app.applicable_grants=Application.applicable_grants.__get__(app)
        app.control_permissions=Application.control_permissions.__get__(app)
        assert not app.start_permitted(manager.run,planned_start)
        q=planned_start.replace(minute=planned_start.minute//15*15,second=0,microsecond=0)
        accepted.update(activation=dict(request_id="synthetic"),grants=[
            dict(revision=app.revision,expiry=planned_start,members=["ev"],caps=[(q,1.3)])])
        assert max(accepted["flows"]["ev_kw"])>0
        app.observation=replace(app.observation,quarter_import_kwh=1.)
        assert not app.start_permitted(manager.run,planned_start)
        app.observation=replace(app.observation,quarter_import_kwh=0.,monthly_peak_kw=6.)
        assert not app.applicable_grants(planned_start)
        assert app.start_permitted(manager.run,planned_start)
    await app.appliance_profiles.bosch.poll()
    assert manager.run["phase"] == "starting"
    assert len(app.ha.calls) == 1
    assert manager.run.get("started_at") is None
    app.ha.set("operation", "run")
    started = planned_start + timedelta(seconds=1)
    app.now = lambda: started
    await app.appliance_profiles.bosch.poll()
    assert manager.run["phase"] == "running"
    actual = instant(manager.run["started_at"])
    app.now = lambda: started + timedelta(seconds=5)
    app.observation = replace(app.observation, at=app.now())
    restored = ApplianceRuns(app)
    app.appliance_runs = restored
    await app.appliance_profiles.bosch.poll()
    context = restored.context()
    assert instant(context["started_at"]) == actual
    from energymanager.domain import Interval
    s2 = replace(base, observation=app.observation, forecast_at=app.now(), revision=app.revision,
                 intervals=(Interval(app.now(), app.now()+timedelta(days=7), .4, 0., 0.),), appliance=context)
    if churn:
        s2=replace(s2,goals=snapshot.goals)
    s2 = freeze_execution(s2, None, {"phase": 1})
    replacement = await asyncio.to_thread(Planner().plan,s2)
    assert replacement["valid"]
    accepted2, errors = admit(s2, replacement, app.observation, app.now(), previous_plan=accepted)
    assert not errors
    assert instant(accepted2["appliance"]["planned_start"]) == actual
    app.accepted = accepted2
    restored.accepted(accepted2)
    end = actual + timedelta(seconds=context["curve_seconds"])
    assert instant(accepted2["appliance"]["accounting_end"]) == end
    app.now = lambda: end
    app.ha.set("operation", "finished")
    await app.appliance_profiles.bosch.poll()
    assert restored.run["phase"] == "finished" and len(app.ha.calls)==1


async def test_door_reopening_retains_request_and_closing_replans_without_new_ready(managed):
    app=managed.app
    app.ha.set("door","on")
    await ready(managed)
    identity=managed.run["id"]
    await app.appliance_profiles.bosch.poll()
    accept(managed)
    await app.appliance_profiles.bosch.poll()
    assert managed.run["id"]==identity and app.ha.calls==[]
    app.ha.set("door","off")
    await app.appliance_profiles.bosch.poll()
    assert "dishwasher_eligibility_changed" in app.requests
    assert managed.run["phase"]=="queued" and app.ha.calls==[]
    accept(managed)
    await app.appliance_profiles.bosch.poll()
    assert managed.run["phase"]=="starting" and len(app.ha.calls)==1


async def test_program_changes_and_lost_profile_revoke_old_selection_permission(managed):
    app=managed.app
    await ready(managed)
    app.ha.set("selected_program",INTENSIVE)
    await app.appliance_profiles.bosch.poll()
    assert managed.run["program"]==INTENSIVE and managed.run["profile"] is None
    assert managed.context()["points"]==[] and app.ha.calls==[]
    with pytest.raises(ValueError,match="changed"):
        await managed.action("cancel",{"revision":1})
    await managed.action("cancel",{"revision":managed.saved["revision"]})
    assert managed.run["phase"]=="cancelled"


async def test_ambiguous_service_failure_cannot_replay_and_fresh_revision_is_checked(managed):
    app=managed.app
    await ready(managed)
    accept(managed)
    def revoke():
        app.revision+=1
    app.ha.on_read=revoke
    await managed.execute()
    assert app.ha.calls==[] and managed.run["phase"]=="queued"
    app.ha.on_read=None
    accept(managed)
    async def fail(*args):
        app.ha.calls.append("SYNTHETIC unknown transport outcome")
        raise RuntimeError("SYNTHETIC failure")
    app.ha.service=fail
    await managed.execute()
    assert managed.run["phase"]=="attention" and len(app.ha.calls)==1
    assert managed.run["plan_id"] is None and managed.run["deadline"]
    assert app.requests[-1] == "dishwasher_fault"
    app.ha.set("operation", "error")
    app.ha.rows["sensor.synthetic_refoss"]["state"] = "735"
    for _ in range(3):
        await app.appliance_profiles.bosch.poll()
    assert len(app.ha.calls)==1 and app.requests.count("dishwasher_fault") == 1
    context = managed.context()
    assert context["id"] is None and context["excluded_run"] == managed.run["id"]
    assert context["measured_w"] == 735 and context["idle_w"] == 5
    app.appliance_profiles.bosch.readings["meter"]["power_w"] = None
    missing = managed.context()
    assert missing["excluded_run"] == managed.run["id"] and missing["measured_w"] is None
    assert managed.correction_key() == (managed.run["id"], managed.run["program"])


async def test_peak_choice_is_explicit_and_scoped_to_the_displayed_run_proposal(managed):
    await ready(managed)
    run=managed.run
    proposal={"id":run["id"],"revision":run["revision"],"proposal_id":"SYNTHETIC-proposal",
              "on_time":{"peak_kw":6,"estimated_finish":run["deadline"]},
              "later":{"peak_kw":4,"estimated_finish":(managed.app.now()+timedelta(hours=2)).isoformat()}}
    managed.accepted({"appliance_conflict":proposal})
    for identity in ("old",proposal["proposal_id"]):
        with pytest.raises(ValueError,match="shared decision"):
            await managed.action("choose",{"revision":managed.saved["revision"],"choice":"on_time","approved":True,"proposal_id":identity})
    assert not managed.run.get("approved_peak_kw")


@pytest.mark.parametrize("origin", ["managed", "panel"])
@pytest.mark.parametrize("gap", ["unavailable", "invalid_state", "missing_program"])
@pytest.mark.parametrize("resume", [False, True])
async def test_feedback_gap_preserves_timed_cycle_and_reconciles_finished(managed, origin, gap, resume):
    app = managed.app
    bosch = app.appliance_profiles.bosch
    if origin == "managed":
        await ready(managed)
        accept(managed)
        await managed.execute()
    await tick(bosch, 35, power=650)
    run = managed.active_run()
    before = managed.context()
    assert before["points"] and before["started_at"] == app.now().isoformat()
    capture = bosch.capture
    revision = app.revision
    await tick(bosch, 40, "run" if gap == "missing_program" else gap, "unavailable", power=5)
    assert managed.active_run() is run and run["phase"] == "running"
    assert managed.context() == before and managed.correction_key() is None
    assert app.revision == revision and "dishwasher_fault" not in app.requests
    if resume:
        await tick(bosch, 45, power=800)
        assert managed.context() == before and app.revision == revision
    await tick(bosch, 50, "finished", power=5)
    assert managed.active_run() is None and not managed.context()["points"]
    if origin == "managed":
        assert managed.run["phase"] == "finished" and not managed.run["blocked"]
    assert len(app.ha.calls) == int(origin == "managed")
    assert bosch.profiles.get(capture)["interrupted"]
    assert capture not in bosch.profiles.members("dishwasher/" + ECO)


async def test_timed_profile_survives_stale_status_then_expires_without_finishing(managed):
    app = managed.app
    bosch = app.appliance_profiles.bosch
    await ready(managed)
    accept(managed)
    await managed.execute()
    await tick(bosch, 35)
    original = managed.context()
    start = app.now()
    app.now = lambda: start + timedelta(seconds=16)
    assert managed.context() == original
    await tick(bosch, 55, "unavailable", "unknown", power=0)
    assert managed.context() == original
    await tick(bosch, 35 + original["curve_seconds"], "unavailable", "unknown", power=900)
    assert managed.context()["id"] is None and not managed.context()["points"]
    assert managed.correction_key() == (managed.run["id"], ECO) and managed.run["phase"] == "running"
    assert managed.view()["run"]["estimated_finish"] is None
    await tick(bosch, 36 + original["curve_seconds"], "error")
    assert managed.run["phase"] == "attention" and app.requests[-1] == "dishwasher_fault"
    assert len(app.ha.calls) == 1


async def test_queued_cycle_waits_for_status_and_a_fresh_plan(managed):
    app = managed.app
    bosch = app.appliance_profiles.bosch
    await ready(managed)
    accept(managed)
    identity = managed.run["id"]
    await tick(bosch, 35, "unavailable", power=5)
    assert managed.context()["id"] is None and not app.ha.calls
    assert managed.run["blocked"] and managed.run["plan_id"] is None
    revision = app.revision
    await tick(bosch, 36, "unavailable", power=5)
    assert app.revision == revision
    assert managed.run["phase"] == "queued" and managed.run["id"] == identity
    await tick(bosch, 40, "ready", power=5)
    assert managed.context()["id"] == identity and not app.ha.calls
    assert app.revision > revision and managed.run["plan_id"] is None
    app.observation = replace(app.observation, at=app.now())
    accept(managed)
    await managed.execute()
    await managed.execute()
    assert len(app.ha.calls) == 1


async def test_queued_cycle_waits_for_first_standby_measurement(managed):
    app = managed.app
    bosch = app.appliance_profiles.bosch
    managed.saved["idle"] = None
    await ready(managed)
    await tick(bosch, 35, "ready", power="unavailable")
    assert managed.run["blocked"] and managed.context()["id"] is None
    revision = app.revision
    await tick(bosch, 40, "ready", power=5)
    assert app.revision > revision and managed.context()["id"] == managed.run["id"]
    assert managed.run["blocked"] is None and not app.ha.calls


async def test_finished_reconciles_old_interrupted_run_only_when_it_matches(managed):
    app = managed.app
    bosch = app.appliance_profiles.bosch
    await ready(managed)
    await tick(bosch, 35, program=ECO)
    managed.attention("SYNTHETIC interruption recorded by the previous version")
    restored = app.appliance_runs = ApplianceRuns(app)
    await tick(bosch, 40, "finished", INTENSIVE)
    assert restored.run["phase"] == "attention"
    await tick(bosch, 45, "finished", ECO)
    assert restored.run["phase"] == "finished" and not restored.run["blocked"] and not app.ha.calls


async def test_persisted_running_profile_survives_startup_with_missing_status(managed):
    app = managed.app
    bosch = app.appliance_profiles.bosch
    await ready(managed)
    await tick(bosch, 35)
    before = managed.context()
    restored = app.appliance_runs = ApplianceRuns(app)
    assert restored.context() == before
    await tick(bosch, 40, "unavailable", "unknown", power="unavailable")
    assert restored.context() == before
    await tick(bosch, 45, "finished", "unknown")
    assert restored.run["phase"] == "finished" and not app.ha.calls



async def test_missing_status_does_not_block_an_idle_or_panel_load(managed):
    app = managed.app
    bosch = app.appliance_profiles.bosch
    await tick(bosch, 35, "unavailable", power=5)
    assert managed.context()["idle_w"] == 5 and not managed.context()["id"]
    await tick(bosch, 40, program=INTENSIVE, power=155)
    run = managed.manual
    await tick(bosch, 45, "unavailable", "unknown", power=155)
    assert managed.manual is run and managed.correction_key() == (run["id"], INTENSIVE)
    assert not managed.context()["id"] and not app.ha.calls


async def test_standby_is_counted_once_and_missing_measurements_do_not_establish_idle(managed):
    app=managed.app
    bosch=app.appliance_profiles.bosch
    from energymanager.background import MeasuredBackground
    background=MeasuredBackground(app.store)
    background.bosch=bosch
    assert managed.context()["idle_w"]==5
    assert background.matched(app.observation)==pytest.approx(app.observation.house_kw-.005)
    bosch.readings["meter"]={"state":None,"error":"SYNTHETIC unavailable"}
    before=app.now()
    app.now=lambda:before+timedelta(seconds=20)
    assert background.matched(replace(app.observation,at=app.now())) is None


@pytest.mark.parametrize("case", ["panel", "interrupted", "missing", "timed_gap"])
async def test_dishwasher_feedback_keeps_ev_and_storage_schedulable(managed, case):
    import asyncio
    from energymanager.domain import Goal
    from test_first_slice import week

    app = managed.app
    bosch = app.appliance_profiles.bosch
    if case == "interrupted":
        await ready(managed)
    program = ECO if case == "timed_gap" else INTENSIVE
    await tick(bosch, 35, program=program, power=1517)
    identity = bosch.capture
    assert managed.view()["unprofiled_running"] == (case != "timed_gap")
    if case == "interrupted":
        await tick(bosch, 40, "error", INTENSIVE, power=1517)
        assert managed.run["phase"] == "attention" and app.requests[-1] == "dishwasher_fault"
    else:
        assert managed.manual["program"] == program
        if case != "panel":
            await tick(bosch, 40, "unavailable", "unknown", power="unavailable")
    at = app.now()
    base = tiny(planning_budget_seconds=4)
    shift = at - base.observation.at
    snapshot = replace(base, observation=replace(app.observation, at=at, house_kw=2.004),
                       forecast_at=at, revision=app.revision, appliance=managed.context(),
                       goals=(Goal("shared", "SYNTHETIC", at + timedelta(hours=1), 42.),),
                       intervals=tuple(replace(i, start=i.start + shift, end=i.end + shift) for i in base.intervals))
    snapshot = week(freeze_execution(snapshot, None, {"phase": 1, "ready_at": at.isoformat()},
                                     carry_ev_acknowledgements=True))
    plan = await asyncio.to_thread(Planner().plan, snapshot)
    accepted, errors = admit(snapshot, plan, snapshot.observation, at)
    assert not errors and accepted["admission"]["passed"]
    assert max(accepted["flows"]["ev_kw"]) > 0 and accepted["flows"]["ess_energy"]
    if case == "timed_gap":
        from energymanager.service import Application

        application = Application(app.store, snapshot=snapshot, demo=False)
        application.appliance_runs = managed
        assert accepted["appliance"]["started_at"] == managed.manual["started_at"]
        assert accepted["intervals"][0]["dishwasher_kw"] == pytest.approx(.1)
        assert accepted["intervals"][0]["house_kw"] == pytest.approx(.5)
        assert not application.transition_errors(snapshot, accepted, at)
        await tick(bosch, 45, "finished", power=5)
        assert "Appliance commitment changed" in application.transition_errors(snapshot, accepted, app.now())
        assert not app.ha.calls
        return
    assert not accepted["appliance"]
    assert accepted["intervals"][0]["house_kw"] == pytest.approx(.405)
    assert accepted["intervals"][0]["dishwasher_kw"] == 0
    if case == "missing":
        assert not app.ha.calls
        return
    if case == "interrupted":
        await tick(bosch, 45, program=INTENSIVE)
        assert managed.run["phase"] == "running" and not app.ha.calls
        return
    await tick(bosch, 40, program=INTENSIVE)
    await tick(bosch, 45, "finished", INTENSIVE, power=5)
    assert bosch.profiles.members("dishwasher/" + INTENSIVE) == [identity]
    assert not managed.view()["unprofiled_running"] and app.ha.calls == []


@pytest.mark.parametrize("case", ["running", "attention", "no_status", "no_meter", "no_standby", "expired"])
async def test_measured_load_correction_is_scoped_to_the_appliance_run(managed, case):
    from energymanager.domain import json_data
    from energymanager.forecast_service import InstallationForecast
    from energymanager.service import Application
    from energymanager.v6.capture import capture

    fake = managed.app
    bosch = fake.appliance_profiles.bosch
    if case in ("running", "attention"):
        await ready(managed)
        accept(managed, seconds=100)
        await tick(bosch, 35, program=INTENSIVE, power=1517)
        assert managed.run["phase"] == "running" and managed.run["estimated_finish"] is None
        assert managed.context()["unprofiled_program"] == INTENSIVE
        if case == "attention":
            await tick(bosch, 40, "error", INTENSIVE, power=1517)
            assert managed.context()["excluded_run"] == managed.run["id"]
    else:
        if case == "expired":
            await tick(bosch, 35, program=ECO)
            assert managed.context()["points"]
        if case == "no_standby":
            managed.saved["idle"] = None
        await tick(bosch, 65, "unavailable", "unknown", power="unavailable" if case == "no_meter" else 1517)
        assert not managed.context()["points"]
    start = fake.now()
    base = tiny(hours=1)
    shift = start - base.observation.at
    source = replace(base, forecast_at=start, observation=replace(base.observation, at=start),
                     intervals=tuple(replace(i, start=i.start + shift, end=i.end + shift) for i in base.intervals))
    forecast = InstallationForecast(fake.ha, fake.store, weather_url="http://localhost/weather")
    app = Application(fake.store, snapshot=source, forecast=forecast, demo=False)
    app.appliance_runs = managed
    forecast.background.bosch = bosch
    app.now = lambda: fake.now()
    app.forecast_data = dict(issued_at=start.isoformat(), revision=source.forecast_id, provenance="SYNTHETIC",
                             background_meter=forecast.background.meter,
                             intervals=json_data([replace(source.intervals[0], end=start+timedelta(days=8))]))
    # 1.4 kW ordinary demand, 1.517 kW on the separated meter including 5 W standby.
    for t in range(0, 901, 5):
        fake.now = lambda: start + timedelta(seconds=t)
        bosch.at = fake.now().isoformat()
        app.observation = replace(source.observation, at=fake.now(), house_kw=2.917)
        correction = app.observe_forecast(app.observation, source)
        if t < 900:
            assert correction is None
    idle_kw = 0 if case == "no_standby" else .005
    assert correction["house_kw"] == pytest.approx(2.517 - idle_kw)
    if case == "no_meter":
        assert forecast.background.matched(app.observation) is None
    else:
        assert forecast.background.matched(app.observation) == pytest.approx(1.4)
    snapshot = app.build_snapshot()
    request = capture(snapshot, "SYNTHETIC", 0.)
    assert not request.appliances and snapshot.observation.house_kw == 2.917
    house = next(s for s in request.series if s.kind == "house")
    assert house.periods[0].value == pytest.approx(2.917)
    assert house.periods[-1].value == pytest.approx(.4 + idle_kw)
    # Finishing drops the dishwasher correction even before the next forecast read.
    # An unmeasured background has no independent correction to fall back to.
    await tick(bosch, (fake.now() - AT).total_seconds() + 1, "finished", "unknown", power=5)
    assert app.build_snapshot().intervals[0].house_kw == pytest.approx(.4 if case == "no_meter" else 1.4)
    assert app.run_correction is None
    assert not managed.view()["unprofiled_running"] and not fake.ha.calls


async def test_unprofiled_run_keeps_household_load_without_program_or_standby(managed):
    app = managed.app
    bosch = app.appliance_profiles.bosch
    await tick(bosch, 35, program=INTENSIVE)
    bosch.readings["active_program"]["state"] = None
    assert managed.context()["unprofiled_program"] == INTENSIVE
    managed.saved["idle"] = None
    context = managed.context()
    assert not context["points"] and context["id"] is None and context["idle_w"] == 0
    assert managed.saved["idle"] is None and managed.correction_key() == (managed.manual["id"], INTENSIVE)


async def test_first_seen_running_never_fabricates_elapsed_profile_phase(managed):
    app = managed.app
    bosch = app.appliance_profiles.bosch
    bosch.previous = None
    app.ha.set("operation", "run")
    await bosch.poll()
    assert managed.manual["timing_known"] is False
    assert managed.context()["unprofiled_program"] == ECO
    assert managed.context()["points"] == [] and managed.correction_key() == (managed.manual["id"], ECO)
    assert managed.view()["unprofiled_running"]
    assert app.ha.calls == []
    app.ha.set("operation", "finished")
    await bosch.poll()
    assert managed.context()["points"] == []


async def test_exhausted_managed_profile_hides_old_finish(managed):
    await ready(managed)
    accept(managed)
    await tick(managed.app.appliance_profiles.bosch, 35, program=ECO)
    run = managed.run
    assert run["estimated_finish"] and managed.context()["points"]
    seconds = run["profile"]["summary"]["duration_seconds"]
    run["started_at"] = (managed.app.now() - timedelta(seconds=seconds)).isoformat()
    assert managed.view()["run"]["estimated_finish"] is None
    assert managed.view()["unprofiled_running"] and managed.context()["points"] == []


async def test_exhausted_dishwasher_curve_uses_household_load_without_new_start(managed):
    bosch = managed.app.appliance_profiles.bosch
    await tick(bosch, 35, program=ECO)
    run = managed.manual
    assert run["timing_known"] and managed.context()["points"]
    seconds = run["profile"]["summary"]["duration_seconds"]
    run["started_at"] = (managed.app.now() - timedelta(seconds=seconds)).isoformat()
    assert managed.context()["unprofiled_program"] == ECO
    assert managed.correction_key() == (run["id"], ECO)
    assert managed.context()["id"] is None and not managed.app.ha.calls
    bosch.readings["active_program"]["state"] = None
    assert managed.context()["unprofiled_program"] == ECO and not managed.context()["points"]


async def test_ready_rechecks_revision_after_fresh_ha_reads(managed):
    app = managed.app
    app.ha.on_read = lambda: setattr(app.appliance_runs, "saved", {**managed.saved, "revision": 10})
    with pytest.raises(ValueError, match="changed"):
        await ready(managed)
    assert managed.run is None and app.ha.calls == []


async def test_legacy_proposal_confers_no_start_and_original_feasibility_resumes_without_another_ready(managed):
    app = managed.app
    await ready(managed)
    run = managed.run
    managed.accepted({"appliance_conflict": {"id": run["id"], "revision": run["revision"],
                                            "proposal_id": "SYNTHETIC-no-choice", "later": None, "on_time": None}})
    await app.appliance_profiles.bosch.poll()
    assert not app.notices and app.ha.calls==[]
    await app.appliance_profiles.bosch.poll()
    assert not app.notices  # only the shared decision service may offer options
    accept(managed)
    assert run["conflict"] is None
    await app.appliance_profiles.bosch.poll()
    assert run["phase"] == "starting" and len(app.ha.calls) == 1


async def test_editing_a_queued_deadline_clears_the_previous_plan_estimate(managed):
    await ready(managed)
    accept(managed, seconds=30)
    await managed.action("edit", {"revision": managed.saved["revision"],
        "deadline": (managed.app.now()+timedelta(hours=2)).isoformat()})
    assert managed.run["planned_start"] is None
    assert managed.run["estimated_finish"] is None and managed.run["plan_id"] is None


@pytest.mark.parametrize("deadline", [None, 0, {}, "2026-11-02T18:00"])
async def test_preview_requires_a_real_deadline_with_explicit_offset(managed, deadline):
    with pytest.raises(ValueError, match="timezone"):
        await managed.preview({"program": ECO, "deadline": deadline})
    assert managed.run is None and managed.app.ha.calls == []


async def test_same_identity_trim_replans_the_queued_run_without_mutating_frozen_evidence(managed):
    from copy import deepcopy
    await ready(managed)
    plan = accept(managed, seconds=60)
    frozen = deepcopy(plan)
    profiles = managed.app.appliance_profiles
    identity = profiles.members("dishwasher/"+ECO)[0]
    old_revision = managed.run["revision"]
    profiles.revise(identity, {"revision": profiles.settings["revision"], "reviewed": True,
                              "start_seconds": 5, "end_seconds": 20})
    await profiles.bosch.poll()
    assert managed.run["revision"] > old_revision and managed.run["planned_start"] is None
    assert managed.run["profile"]["summary"]["mean_duration_seconds"] == 15
    assert plan == frozen and managed.app.ha.calls == []
