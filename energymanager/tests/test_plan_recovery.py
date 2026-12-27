"""Synthetic archives and charger readbacks; startup recovery never calls a live service."""

import asyncio
from dataclasses import replace
from datetime import timedelta
import json
from time import monotonic

import pytest

from energymanager.configuration import configured_application, create_configuration_if_missing
from energymanager.control import GuardedActuator
from energymanager.domain import Goal, json_data
from energymanager.ev_faults import EVFaults
from energymanager.hardware import HardwareControl
from energymanager.execution import freeze_execution

from energymanager.plan_recovery import PlanRecovery
from energymanager.publication import admit
from energymanager.settings import ConfigurationFile, SETTING_FIELDS
from pg_fixture import open_store, alter_evidence
from test_first_slice import tiny
from test_goe import ChargerFixture
from energymanager.publication import publish
from energymanager.v6.capture import capture
from energymanager.v6.planning import Search,Outcome
from energymanager.v6.chronology import Order
from energymanager.v6.replay import Command
from energymanager.domain import encode

def fixture_plan(s,identity):
    r=capture(s,identity,monotonic())
    search=Search(r,r.deadline,lambda _:None,lambda _:None)
    search.trial(Order((Command("on",r.start,1,6),Command("off",r.start+timedelta(hours=1),0,0))),"fixture")
    v=search.best
    assert v,search.misses
    e=dict(key=r.digest,deadline=r.deadline,candidate=encode(v.candidate).encode(),status="verified",score=v.audit.bill.score,
        audit=v.audit,selection=search.rating(v),diagnostic_inputs=dict(grants=()))
    return publish(s,r,Outcome("verified",v.candidate,e))


class RecoveryFixture:
    def __init__(self, directory, *, travel=False, legacy_override=False):
        self.directory = directory
        self.charger = ChargerFixture()
        self.charger.set("force", 2)
        self.charger.set("charge_allowed", "on")
        self.charger.set("ev_status", 2)
        self.charger.set("charger_status", 3)
        self.charger.refresh()
        self.path = directory / "configuration.json"
        create_configuration_if_missing(self.path)
        config = json.loads(self.path.read_bytes())
        config["home_assistant_url"] = "http://127.0.0.1:1/api"
        config["token_environment"] = "SYNTHETIC_UNUSED_TOKEN"
        for field in SETTING_FIELDS:
            if field.kind == "entity" and field.required:
                group, key = field.path.split(".")
                config[group][key] = f"{field.domains[0]}.synthetic_{key}"
        config["actuators"].update(self.charger.actuators)
        config["ev_diagnostics"].update(self.charger.diagnostics)
        self.path.write_text(json.dumps(config), encoding="utf-8")
        self.database = directory / "synthetic"
        store = open_store(self.database)
        store.put("hardware_control_enabled", True)
        source_app = configured_application(self.path, store)
        source_app.hardware = HardwareControl(source_app, ConfigurationFile(self.path, mode="configured"))
        policy = replace(source_app.policy, control_enabled=True)
        base=tiny(hours=1,ev=24,ess=7)
        start=self.charger.at-timedelta(seconds=20)
        end=start+timedelta(days=7)
        intervals=(replace(base.intervals[0],start=start,end=end,withdrawal_kwh=.1 if travel else 0.),)
        self.snapshot=replace(base,policy=policy,capabilities=source_app.snapshot.capabilities,
            observation=replace(base.observation,at=start,ev_power_kw=1.38),forecast_at=start,intervals=intervals,
            goals=(Goal("goal","SYNTHETIC charge",start+timedelta(hours=1),41.),))
        source_app.policy = policy
        source_app.goals = self.snapshot.goals
        store.put("goals", source_app.goals)
        self.snapshot=freeze_execution(self.snapshot,None,{"phase":1,"current_a":6,"force":2,
            "allowed":True,"connection_epoch":0},carry_ev_acknowledgements=True)
        plan=fixture_plan(self.snapshot,"synthetic-request")
        live = replace(self.snapshot.observation, at=self.charger.at)
        self.plan, errors = admit(self.snapshot, plan, live, self.charger.at)
        assert not errors, errors
        if legacy_override:
            # Model the saved original input from a completed pre-upgrade admission.
            stock = replace(self.snapshot.observation, ev_progress={
                "manual": {"enabled": True, "status": "active", "limit_kwh": 24.6}
            })
            self.snapshot = replace(self.snapshot, observation=stock)
            self.plan["input_digest"] = self.snapshot.digest
        store.record(self.snapshot,{**self.plan,"id":"synthetic-candidate","candidate_for":self.plan["id"]},"adoption_candidate")
        self.plan["activation"]={"candidate_id":"synthetic-candidate","request_id":"synthetic-request","authorized_at":self.plan["admission"]["at"]}
        source_app.plan_recovery.stamp(self.plan)
        store.record(self.snapshot, self.plan, "accepted")
        store.close()
        self.app = None

    def restart(self):
        app = configured_application(self.path, open_store(self.database))
        app.now = lambda: self.charger.at
        app.observation = replace(self.snapshot.observation, at=self.charger.at, ev_power_kw=1.38)
        app.actuator = GuardedActuator(self.charger, self.charger.actuators, app.snapshot.capabilities,
                                      generation=lambda: app.revision, charger=self.charger.readings)
        app.ev_faults = EVFaults(app, self.charger.diagnostics)
        editor = ConfigurationFile(self.path, mode="configured")

        async def inventory():
            loaded = editor.read()["values"]
            return {"entities": [{"entity_id": loaded[f.path], "state": "1",
                                  "unit": f.units[0] if f.units else None}
                                 for f in SETTING_FIELDS if f.kind == "entity" and f.required]}

        editor.entities = inventory
        app.hardware = HardwareControl(app, editor)
        self.app = app
        return app

    async def close(self):
        if self.app:
            await asyncio.gather(*self.app.protective_tasks, return_exceptions=True)
            self.app.store.close()


async def test_restart_restores_admitted_v6_protocol_and_source_certificate(tmp_path):
    fixture = RecoveryFixture(tmp_path)
    app = fixture.restart()
    try:
        source = app.plan_recovery.load()
        assert source.digest == fixture.snapshot.digest
        assert app.accepted["planning_model"] == "v6"
        await app.hardware.set_requested(True)
        await asyncio.gather(*app.protective_tasks)
        app.plan_recovery.attempt()
        assert app.plan_recovery.state == "restored", app.plan_recovery.reason
        assert app.accepted == fixture.plan and app.ess_valid
    finally:
        await fixture.close()


async def test_retired_stock_override_requires_a_new_plan_but_preserves_history(tmp_path):
    fixture = RecoveryFixture(tmp_path, legacy_override=True)
    app = fixture.restart()
    try:
        with pytest.raises(ValueError, match="Manual SoC"):
            app.plan_recovery.load()
        app.actuator.enabled = True
        assert not app.plan_recovery.attempt() and app.plan_recovery.state == "incompatible"
        assert not app.ev_valid and not fixture.charger.calls
        assert app.store.decision(fixture.plan["id"])["digest"] == fixture.snapshot.digest
    finally:
        await fixture.close()


@pytest.mark.parametrize(("protocol", "seconds"), [(1, 130.), (2, 180.), (3, 95.), (99, 95.)])
async def test_retired_original_archive_is_ineligible_even_with_a_current_effective_snapshot(tmp_path, protocol, seconds):
    f = RecoveryFixture(tmp_path)
    obsolete = replace(f.snapshot, execution={**f.snapshot.execution, "protocol": protocol, "phase_switch_seconds": seconds})
    saved = {**f.plan, "id": "synthetic-obsolete", "input_digest": obsolete.digest,
             "effective_snapshot": json_data(f.snapshot)}
    saved["execution_context"] = {**f.plan["execution_context"], "result_digest": PlanRecovery.digest(
        {key: value for key, value in saved.items() if key != "execution_context"})}
    store = open_store(f.database)
    saved.pop("activation")
    with pytest.raises(ValueError,match="activation"):
        store.record(obsolete,saved,"accepted")
    # Simulate damaged historical storage, bypassing normal activation only in this fixture.
    from energymanager.domain import encode
    with store.connection:
        store.connection.execute("INSERT INTO decisions(id,at,disposition,digest,snapshot,result,evidence_version,producer_version) VALUES (%s,%s,%s,%s,%s,%s,6,\'synthetic\')",
           (saved["id"],f.charger.at.isoformat(),"accepted",obsolete.digest,encode(obsolete),encode(saved)))
        store.connection.execute("UPDATE accepted_decision SET decision_id=%s", (saved["id"],))
    store.close()
    app = f.restart()
    try:
        app.actuator.enabled = True
        assert not app.plan_recovery.attempt() and app.plan_recovery.state == "incompatible"
        assert app.plan_recovery.reason
        assert not app.ev_valid and not app.ess_valid and not f.charger.calls
        assert app.store.decision(saved["id"])["digest"] == obsolete.digest

        fresh = replace(f.snapshot, revision=app.revision, id="synthetic-fresh")
        candidate=fixture_plan(fresh,app.planning_request_id)
        candidate, errors=admit(fresh,candidate,app.observation,app.now())
        assert not errors
        assert await app.record_admission(fresh, candidate, monotonic() + 5, None)
        assert app.store.get("accepted")["id"] == candidate["id"]
        assert app.store.decision(saved["id"])["digest"] == obsolete.digest
    finally:
        await f.close()


async def test_restart_resumes_before_a_blocked_optimizer_and_shutdown_still_stops(tmp_path, monkeypatch):
    f = RecoveryFixture(tmp_path)
    app = f.restart()
    entered = asyncio.Event()
    blocked = asyncio.Event()

    captured = []

    async def calculate(snapshot, deadline):
        captured.append(snapshot)
        entered.set()
        await blocked.wait()

    monkeypatch.setattr(app, "run_calculation", calculate)
    app.forecast_data = {"issued_at": f.snapshot.forecast_at.isoformat(), "revision": f.snapshot.forecast_id,
                         "provenance": "SYNTHETIC complete forecast", "intervals": [{
                             "start": f.snapshot.intervals[0].start.isoformat(),
                             "end": (f.charger.at + timedelta(hours=168)).isoformat(),
                             "house_kw": .4, "pv_ac_kw": 0, "pv_dc_kw": 0}]}
    app.planning = asyncio.create_task(app.planning_loop())
    app.control_task = asyncio.create_task(app.control_loop())
    app.request_plan("startup")
    try:
        await app.hardware.set_requested(True)
        await asyncio.gather(*app.protective_tasks)
        await asyncio.wait_for(entered.wait(), 2)
        assert app.plan_recovery.state == "restored" and app.ev_valid and app.ess_valid
        assert app.accepted == f.plan and app.revision != app.accepted["revision"]
        assert app.snapshot.forecast_id == f.snapshot.forecast_id
        assert captured[0].hold_ev_kw == 0  # No invented constant-current calculation hold.
        assert captured[0].hold_plan_id is None
        assert captured[0].execution["capture"]["previous"] == f.plan["id"]
        assert captured[0].ev_commitment(0) is None
        assert not any(c[2].get("option") == "1" for c in f.charger.calls)
        async with asyncio.timeout(3):
            while app.current_command is None or app.current_command.current_a != 6:
                await asyncio.sleep(.01)
        assert not blocked.is_set() and app.current_command.ev_kw == pytest.approx(1.38)
        assert app.state()["plan_recovery"]["revision"] == app.revision
        await app.close()
        assert any(c[2].get("option") == "1" for c in f.charger.calls)
    finally:
        app.shutdown = True
        for task in (app.planning, app.control_task):
            task.cancel()
        await asyncio.gather(app.planning, app.control_task, return_exceptions=True)
        await f.close()


@pytest.mark.parametrize("problem", ["legacy", "changed_goal", "changed_permission", "changed_settings",
                                    "changed_capability", "changed_policy", "tampered_flow", "corrupt_archive",
                                    "invalid_archive_json", "invalid_context", "elapsed", "stale_forecast", "disconnected", "fault", "hardware_off"])
async def test_incompatible_or_revoked_work_never_regains_authority(tmp_path, problem):
    f = RecoveryFixture(tmp_path)
    app = f.restart()
    if problem == "legacy":
        del app.accepted["execution_context"]
    elif problem == "changed_goal":
        app.goals = (replace(app.goals[0], target_soc_percent=60, revision=2),)
    elif problem == "changed_permission":
        app.store.put("v6.answer", {"synthetic": {"state": "rejected"}})
    elif problem == "changed_settings":
        config = json.loads(f.path.read_bytes())
        config["actuators"]["current"] = "number.other_synthetic_car"
        f.path.write_text(json.dumps(config), encoding="utf-8")
        app.hardware.configuration.started_values = app.hardware.configuration.values(config)
    elif problem == "changed_capability":
        app.snapshot = replace(app.snapshot, capabilities=replace(app.snapshot.capabilities, maximum_current_a=15))
    elif problem == "changed_policy":
        app.policy = replace(app.policy, automatic_peak_kw=3)
    elif problem == "tampered_flow":
        app.accepted["flows"]["ev_kw"][0] += 1
    elif problem == "corrupt_archive":
        alter_evidence(app.store, "UPDATE decisions SET snapshot='{}'")
    elif problem == "invalid_archive_json":
        alter_evidence(app.store, "UPDATE decisions SET snapshot=%s", ("invalid synthetic JSON",))
    elif problem == "invalid_context":
        app.accepted["execution_context"] = None
    elif problem in ("elapsed", "stale_forecast"):
        f.charger.refresh(5 * 3600 if problem == "elapsed" else 3 * 3600)
        app.observation = replace(app.observation, at=f.charger.at)
    elif problem == "disconnected":
        app.observation = replace(app.observation, connected=False)
    elif problem == "fault":
        app.actuator.delivery_fault = True
    elif problem == "hardware_off":
        await app.hardware.set_requested(False)
    try:
        await app.hardware.set_requested(True)
        await asyncio.gather(*app.protective_tasks)
        assert not app.ev_valid and not app.ess_valid
        assert app.plan_recovery.state != "restored"
        assert not any(c[2].get("option") == "2" for c in f.charger.calls)
    finally:
        await f.close()


@pytest.mark.parametrize("problem", ["measurement", "phase", "charger"])
async def test_fresh_readiness_can_restore_without_a_solve(tmp_path, problem):
    f = RecoveryFixture(tmp_path)
    app = f.restart()
    if problem == "measurement":
        app.observation = replace(app.observation, at=f.charger.at - timedelta(seconds=31))
    elif problem == "phase":
        app.observation = replace(app.observation, ev_phase_known=False)
    else:
        f.charger.readings.device_at = None
    app.actuator.enabled = True
    try:
        assert not app.plan_recovery.attempt() and not app.ev_valid
        assert app.plan_recovery.pending
        f.charger.refresh()
        app.observation = replace(app.observation, at=f.charger.at, ev_phase_known=True)
        assert app.plan_recovery.attempt() and app.ev_valid
        assert app.accepted == f.plan
    finally:
        await f.close()


async def test_travel_since_calculation_requires_new_reconciliation(tmp_path):
    f = RecoveryFixture(tmp_path, travel=True)
    app = f.restart()
    try:
        await app.hardware.set_requested(True)
        assert not app.ev_valid and "Travel" in app.plan_recovery.reason
    finally:
        await f.close()


async def test_structural_invalidation_cannot_be_overridden_by_later_startup_readiness(tmp_path):
    f = RecoveryFixture(tmp_path)
    app = f.restart()
    try:
        app.changed("goal_changed", ev=True)
        await app.hardware.set_requested(True)
        assert not app.plan_recovery.attempt() and not app.ev_valid
    finally:
        await f.close()


async def test_shared_recovery_waits_for_bosch_then_rejects_a_different_appliance_context(tmp_path):
    f = RecoveryFixture(tmp_path)
    app = f.restart()
    app.actuator.enabled = True
    profiles = app.appliance_profiles
    profiles.settings["bosch"] = {"operation": "sensor.synthetic_operation", "active_program": "select.synthetic_active"}
    profiles.settings["machines"]["dishwasher"]["entity_id"] = "sensor.synthetic_dishwasher"
    try:
        assert not app.plan_recovery.attempt()
        assert "dishwasher to report its status" in app.plan_recovery.reason
        assert app.plan_recovery.pending and not app.ev_valid
        app.appliance_runs.reconciled = True
        assert not app.plan_recovery.attempt()
        assert app.plan_recovery.state == "incompatible" and not app.ev_valid
        assert not f.charger.calls
    finally:
        await f.close()
