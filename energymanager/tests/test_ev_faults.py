"""SYNTHETIC EV/go-e faults and fake button/phone endpoints; no installation access."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from energymanager.control import Command, GuardedActuator
from energymanager.domain import json_data
from energymanager.ev_faults import EVFaults, incident_report
from energymanager.notifications import Notifications, NotificationTarget
from energymanager.live_inputs import LiveInputs
from energymanager.measurements import MeasurementOptions
from energymanager.service import Application
from pg_fixture import archived, open_store
from test_first_slice import tiny


class SyntheticHA:
    subscribed = False

    def __init__(self, app):
        self.app = app
        self.calls = []
        self.entities = {key: f"sensor.{key}" for key in ("ev_soc", "connected", "ev_kw", "ev_phases")}
        self.inputs = LiveInputs(self.entities, MeasurementOptions.installation(), 30)
        self.fail_notify = False

    async def entity_state(self, entity):
        if entity == "sensor.bad":
            raise RuntimeError("SYNTHETIC unavailable input")
        return {"entity_id": entity, "state": "0", "last_updated": self.app.now().isoformat(),
                "attributes": {"unit_of_measurement": "W"}}

    async def current_state(self, entity):
        return await self.entity_state(entity)

    def live_view(self, at, capabilities):
        return self.inputs.view(at, capabilities)

    async def service(self, domain, service, data):
        self.calls.append((domain, service, data))
        if domain == "button":
            pytest.fail("No EV incident may request a reboot")
        if domain == "notify" and self.fail_notify:
            raise RuntimeError("SYNTHETIC phone unavailable")


def installation(tmp_path):
    snapshot = tiny()
    store = open_store(tmp_path / "synthetic")
    app = Application(store, snapshot=snapshot, policy=snapshot.policy, demo=False)
    clock = [datetime(2026, 10, 25, 12, tzinfo=UTC)]
    app.now = lambda: clock[0]
    app.observation = replace(snapshot.observation, at=clock[0], quality="measured", connected=True,
                              ev_phases=1, ev_power_kw=0)
    ha = SyntheticHA(app)
    app.ha = ha
    app.actuator = GuardedActuator(ha, {"force": "select.force", "phase": "select.phase",
        "current": "number.current", "ess_setpoint": "number.ess"}, snapshot.capabilities,
        enabled=True, generation=lambda: app.revision)
    app.notifications = Notifications(store, ha, NotificationTarget("notify.synthetic_phone", "action"))
    manager = EVFaults(app, {"charger_error": "sensor.bad"})
    app.ev_faults = manager
    return app, ha, manager, clock


def test_display_cannot_retire_ev_permission_before_control_observes_completion(tmp_path):
    app, _, _, clock = installation(tmp_path)
    now = clock[0]
    app.accepted = dict(id="synthetic", revision=app.revision, intervals=[],
                        grants=[dict(revision=app.revision, expiry=(now+timedelta(minutes=40)).isoformat(),
                                     members=["ev"])],
                        goals=[dict(id="g", revision=1, target_kwh=20., deadline=(now+timedelta(hours=1)).isoformat())])
    app.observation = replace(app.observation, ev_progress=None, ev_kwh=20., ev_state_known=True)
    app.ev_valid = app.conditional_valid = True
    app.state()
    assert not app.applicable_grants(now) and "ev" not in app.revoked_members
    app.observation = replace(app.observation, ev_kwh=19.)
    assert app.applicable_grants(now)
    app.observation = replace(app.observation, ev_kwh=20.)
    app.retire_completed_ev_grant(now)
    app.observation = replace(app.observation, ev_kwh=19.)
    assert not app.applicable_grants(now) and "ev" in app.revoked_members
    app.store.close()


def advance(app, clock, seconds, power=0):
    clock[0] += timedelta(seconds=seconds)
    app.observation = replace(app.observation, at=clock[0], ev_power_kw=power)
    app.current_command = Command(app.revision, "synthetic-plan", clock[0], 1.38, 0, 1, 6, 4, "SYNTHETIC charge")
    return app.current_command


async def detect(app, clock):
    from test_goe import ChargerFixture, GoEControl

    charger = ChargerFixture()
    charger.set("force", 2)
    charger.set("ev_status", 2)
    charger.set("charger_status", 3)
    charger.set("charge_allowed", "on")
    app.actuator.charger = charger.readings
    app.actuator.goe_control = GoEControl(app.actuator, charger.readings)
    for seconds in (31, 30, 30, 29, 1):
        command = advance(app, clock, seconds)
        charger.at = clock[0]
        charger.refresh(0)
        assert not app.actuator.delivery_fault
        await app.actuator.apply(command, app.revision, app.observation)
    assert app.actuator.delivery_fault


async def test_fault_timestamp_and_persisted_stop_without_automatic_restart(tmp_path):
    app, ha, manager, clock = installation(tmp_path)
    await detect(app, clock)
    fault = dict(manager.current)
    assert instant_seconds(fault["detected_at"], fault["started_at"]) == 90
    assert fault["status"] == "unresolved"
    assert app.store.ev_incident(fault["id"])["status"] == "unresolved"
    assert any(data.get("option") == "1" for _, _, data in ha.calls)
    for _ in range(7):
        advance(app, clock, 60)
        await manager.step()
    assert manager.current["status"] == "unresolved" and app.actuator.delivery_fault
    assert not any(data.get("option") == "2" for _, _, data in ha.calls)
    app.store.close()


def instant_seconds(later, earlier):
    return (datetime.fromisoformat(later) - datetime.fromisoformat(earlier)).total_seconds()


async def test_fault_notifies_once_with_retryable_delivery(tmp_path):
    app, ha, manager, clock = installation(tmp_path)
    await detect(app, clock)
    assert manager.current["status"] == "unresolved" and app.actuator.delivery_fault
    assert app.planning_activity["reason"] == "ev_fault"
    ha.fail_notify = True
    await manager.step()
    await app.notifications.send_pending(app)
    assert manager.current["notification"] == "retrying"
    await manager.step()
    assert len([call for call in ha.calls if call[0] == "notify"]) == 1
    ha.fail_notify = False
    await app.notifications.send_pending(app)  # No new incident or owner retry required.
    assert manager.current["notification"] == "delivered"
    advance(app, clock, 60)
    await manager.step()
    await app.notifications.send_pending(app)
    assert len([call for call in ha.calls if call[0] == "notify"]) == 2
    assert not any(call[0] == "button" for call in ha.calls)
    message = [call[2]["message"] for call in ha.calls if call[0] == "notify"][-1]
    assert "13:02:01" in message and "CET" not in message and manager.current["id"] not in message
    assert "Open the EV tab" in message and "five-minute report" in message
    restored = app.ev_faults = EVFaults(app)
    await restored.step()
    assert not app.notifications.pending and restored.current["notification"] == "delivered"
    app.store.close()


@pytest.mark.parametrize("old_status", ["pending", "rebooting", "verifying"])
async def test_restart_preserves_older_incident_without_replaying_recovery(tmp_path, old_status):
    app, ha, manager, clock = installation(tmp_path)
    await detect(app, clock)
    old = dict(manager.current, status=old_status, reboot_attempts=1, attempted_at=clock[0].isoformat())
    app.store.save_ev_incident(old)
    restored = EVFaults(app)
    assert restored.current["status"] == "unresolved" and app.actuator.delivery_fault
    assert restored.current["id"] == old["id"] and restored.current["reboot_attempts"] == 1
    await restored.step()
    assert not any(call[0] == "button" for call in ha.calls)
    app.store.close()


async def test_acknowledge_requires_current_incident_and_does_not_hide_new_fault(tmp_path):
    app, ha, manager, clock = installation(tmp_path)
    await detect(app, clock)
    await manager.step()
    assert list(app.notifications.pending) == ["ev-delivery:" + manager.current["id"]]
    with pytest.raises(ValueError):
        manager.acknowledge("obsolete")
    original = manager.current["id"]
    manager.acknowledge(original)
    assert manager.current["status"] == "acknowledged" and not app.actuator.delivery_fault
    assert manager.current["notification"] == "withdrawn"
    await asyncio.gather(*app.protective_tasks)
    await detect(app, clock)
    await manager.step()
    assert manager.current["status"] == "unresolved" and manager.current["id"] != original
    await app.notifications.send_pending(app)
    assert len([c for c in ha.calls if c[0] == "notify"]) == 1
    assert not app.notifications.pending
    assert "ev-delivery:" + original not in app.store.get("notices")
    assert not any(call[0] == "button" for call in ha.calls)
    app.store.close()


async def test_diagnostics_capture_actual_states_and_export_more_than_recent_event_limit(tmp_path):
    app, _, manager, clock = installation(tmp_path)
    await manager.sample()
    diagnostic = archived(app.store).events()[0]["body"]["entities"]
    assert diagnostic["sensor.bad"]["error"] == "RuntimeError"
    assert "select.force" in diagnostic and "number.current" in diagnostic
    await detect(app, clock)
    incident = manager.current
    rows = [(clock[0] - timedelta(seconds=300-index), "measurement", json.dumps({"ev_power_kw": index / 100}))
            for index in range(300)]
    with app.store.connection:
        app.store.connection.executemany("INSERT INTO events(at,kind,body) VALUES (%s,%s,%s)",
            [(at.isoformat(), kind, body) for at, kind, body in rows])
    report = incident_report(archived(app.store), json_data(incident), clock[0])
    measurements = [event for event in report["events"] if event["kind"] == "measurement"]
    assert len(measurements) == 300 and not report["truncated"]
    assert instant_seconds(incident["started_at"], report["window_start"]) == 300
    assert measurements[0]["body"]["ev_power_kw"] == 0
    assert "Only actually recorded" in report["note"]
    app.store.close()


@pytest.mark.parametrize("wait_minutes", [0, 15, 120])
def test_incident_report_includes_onset_and_both_window_boundaries(tmp_path, wait_minutes):
    store = open_store(tmp_path / "synthetic")
    started = datetime(2026, 10, 27, 0, 29, tzinfo=UTC)
    detected = started + timedelta(minutes=wait_minutes)
    start, end = started - timedelta(minutes=5), detected + timedelta(minutes=10)
    incident = {"started_at": started.isoformat(), "detected_at": detected.isoformat()}
    rows = [(end + timedelta(seconds=1), "measurement", "after"),
            (detected, "ev_incident", "detection"), (started, "command_intent", "onset"),
            (start - timedelta(seconds=1), "measurement", "before"),
            (end, "actuator_service", "end"), (start, "ev_diagnostics", "start"),
            (started, "unrelated", "excluded")]
    with store.connection:
        store.connection.executemany("INSERT INTO events(at,kind,body) VALUES (%s,%s,%s)",
            [(at.isoformat(), kind, json.dumps({"synthetic": label})) for at, kind, label in rows])
    report = incident_report(archived(store), incident, end + timedelta(hours=1))
    assert report["window_start"] == start.isoformat() and report["window_end"] == end.isoformat()
    expected = ["start", "onset", "detection", "end"] if wait_minutes else ["start", "detection", "onset", "end"]
    assert [event["body"]["synthetic"] for event in report["events"]] == expected
    assert not report["truncated"]
    store.close()


@pytest.mark.parametrize("started_at", [None, "", "2026-10-27T13:00:00+00:00"])
def test_incident_report_legacy_or_late_onset_keeps_detection_context(tmp_path, started_at):
    store = open_store(tmp_path / "synthetic")
    detected = datetime(2026, 10, 27, 12, tzinfo=UTC)
    now = detected + timedelta(minutes=2)
    incident = {"detected_at": detected.isoformat()}
    if started_at is not None:
        incident["started_at"] = started_at
    report = incident_report(archived(store), incident, now)
    assert report["window_start"] == (detected - timedelta(minutes=5)).isoformat()
    assert report["window_end"] == now.isoformat()
    assert report["events"] == [] and not report["truncated"]
    store.close()


@pytest.mark.parametrize("count", [10000, 10001])
def test_incident_report_retains_chronological_cap_and_labels_omitted_tail(tmp_path, count):
    store = open_store(tmp_path / "synthetic")
    started = datetime(2026, 10, 27, 12, tzinfo=UTC)
    detected = started + timedelta(minutes=15)
    incident = {"started_at": started.isoformat(), "detected_at": detected.isoformat()}
    with store.connection:
        store.connection.executemany("INSERT INTO events(at,kind,body) VALUES (%s,%s,%s)",
            [((started + timedelta(milliseconds=index)).isoformat(), "measurement", json.dumps({"synthetic": index}))
             for index in range(count)])
    report = incident_report(archived(store), incident, detected)
    assert len(report["events"]) == 10000
    assert report["events"][0]["body"]["synthetic"] == 0
    assert report["events"][-1]["body"]["synthetic"] == 9999
    assert report["truncated"] == (count > 10000)
    assert ("later events in the requested window are omitted" in report["note"]) == report["truncated"]
    store.close()


async def test_incident_http_history_report_and_acknowledgement_boundary(tmp_path):
    from aiohttp.test_utils import TestClient, TestServer
    from energymanager.web import create_web

    app, _, manager, clock = installation(tmp_path)
    await detect(app, clock)
    await manager.step()
    identity = manager.current["id"]
    started = datetime.fromisoformat(manager.current["started_at"])
    early = started - timedelta(minutes=4)
    with app.store.connection:
        app.store.connection.execute("INSERT INTO events(at,kind,body) VALUES (%s,%s,%s)",
            (early.isoformat(), "command_intent", json.dumps({"synthetic": "before onset"})))

    async def no_lifecycle():
        pass

    app.start = app.close = no_lifecycle
    async with TestClient(TestServer(create_web(app))) as client:
        items = await (await client.get("/api/ev-incidents")).json()
        assert items[0]["id"] == identity
        report = await (await client.get(f"/api/ev-incidents/{identity}")).json()
        assert report["incident"]["status"] == "unresolved" and report["window_start"]
        assert report["window_start"] == (started - timedelta(minutes=5)).isoformat()
        assert any(event["body"].get("synthetic") == "before onset" for event in report["events"])
        assert (await client.get("/api/ev-incidents/missing")).status == 404
        assert (await client.post(f"/api/ev-incidents/{identity}/acknowledge", json={})).status == 403
        response = await client.post(f"/api/ev-incidents/{identity}/acknowledge", json={}, headers={"X-EnergyManager": "1"})
        assert response.status == 200 and not app.actuator.delivery_fault
        await asyncio.gather(*app.protective_tasks)


async def test_incident_report_worker_does_not_block_state_api(tmp_path, monkeypatch):
    import threading
    from aiohttp.test_utils import TestClient, TestServer
    from energymanager import web as web_module

    app, _, manager, clock = installation(tmp_path)
    await detect(app, clock)
    entered, released = threading.Event(), threading.Event()

    def held_read(path, incident, now):
        entered.set()
        assert released.wait(3)
        return {"incident": incident, "events": []}

    async def no_lifecycle():
        pass

    app.start = app.close = no_lifecycle
    monkeypatch.setattr(web_module, "incident_report", held_read)
    async with TestClient(TestServer(web_module.create_web(app))) as client:
        pending = asyncio.create_task(client.get(f"/api/ev-incidents/{manager.current['id']}"))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            async with asyncio.timeout(1):
                assert (await client.get("/api/state")).status == 200
        finally:
            released.set()
            response = await pending
        assert response.status == 200


async def test_failed_incident_save_keeps_physical_stop_and_retries_persistence(tmp_path, monkeypatch):
    from energymanager.store import StorageUnavailable
    app, ha, manager, clock = installation(tmp_path)

    def no_storage(incident):
        raise StorageUnavailable("SYNTHETIC outage")

    with monkeypatch.context() as patch:
        patch.setattr(app.store, "save_ev_incident", no_storage)
        with pytest.raises(StorageUnavailable):
            await detect(app, clock)
    assert manager.pending_save
    assert any(data.get("option") == "1" for _, _, data in ha.calls)
    manager.save()
    assert app.store.ev_incident(manager.current["id"])["status"] == "unresolved"
    app.store.close()
    app.store.close()
