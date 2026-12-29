"""Configured-mode control and discovery tested against local HA endpoints only."""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from energymanager.configuration import configured_application, create_configuration_if_missing
from energymanager.connections import HomeAssistantConnection
from energymanager.control import Command
from energymanager.hardware import HardwareControl
from energymanager.notifications import Notifications, NotificationTarget
from energymanager.settings import ConfigurationFile, SETTING_FIELDS
from pg_fixture import archived, open_store


@pytest.fixture
async def installation(tmp_path):
    path = tmp_path / "settings.json"
    create_configuration_if_missing(path)
    data = json.loads(path.read_bytes())
    for field in SETTING_FIELDS:
        if field.kind != "entity":
            continue
        group, key = field.path.split(".")
        data[group][key] = f"{field.domains[0]}.{key}"
    calls = []
    rows = [{"entity_id": data[group][key], "state": "1", "attributes": {
                "friendly_name": field.label,
                "unit_of_measurement": field.units[0] if field.units else ""}}
            for field in SETTING_FIELDS if field.kind == "entity"
            for group, key in [field.path.split(".")]]

    async def states(request):
        return web.json_response(rows)

    async def entity_state(request):
        for row in rows:
            if row["entity_id"] == request.match_info["entity"]:
                return web.json_response(row)
        raise web.HTTPNotFound()

    async def services(request):
        return web.json_response([{"domain": "notify", "services": {
            "mobile_app_phone": {"name": "Verification phone"}, "send_message": {}, "notify": {}}}])

    async def service(request):
        data = await request.json()
        calls.append({"service": request.match_info["service"], **data})
        if data.get("entity_id") == "number.ess_setpoint" and not any(
                row["entity_id"] == data["entity_id"] for row in rows):
            return web.Response(status=404, text="SYNTHETIC private response")
        return web.json_response([])

    fake = web.Application()
    fake.add_routes([web.get("/api/states", states), web.get("/api/services", services),
                     web.get("/api/states/{entity}", entity_state),
                     web.post("/api/services/{domain}/{service}", service)])
    store = open_store(tmp_path / "runtime")
    async with TestServer(fake) as endpoint:
        data["home_assistant_url"] = str(endpoint.make_url("/api"))
        path.write_text(json.dumps(data), encoding="utf-8")
        app = configured_application(path, store)
        editor = ConfigurationFile(path, mode="configured")
        control = HardwareControl(app, editor)
        app.hardware = control
        app.observation = replace(app.observation, at=datetime.now(UTC), quality="measured")
        await app.ha.__aenter__()
        try:
            yield app, editor, control, rows, calls
        finally:
            app.shutdown = True
            await control.close()
            for task in app.protective_tasks:
                task.cancel()
            await asyncio.gather(*app.protective_tasks, return_exceptions=True)
            await app.ha.__aexit__()
            store.close()


@pytest.fixture
def ess_dispatch(installation):
    app, _, _, _, calls = installation
    app.ha.subscribed = True
    app.configure_input_entities()
    ha = app.ha.subscription
    ha.ready, ha.epoch = True, 1
    entity = "number.ess_setpoint"
    assert entity in ha.entities
    app.actuator.enabled = True
    target = Command(app.revision, "SYNTHETIC", app.now(), 0, 1., 1, 0, 4., "Synthetic ESS target")

    def report(value, unit="W"):
        row = {"s": value, "a": {"unit_of_measurement": unit}}
        ha.update(ha.epoch, {"a": {entity: row}}, app.now())

    async def dispatch(kw=1.):
        await app.actuator.apply_ess(replace(target, ess_kw=kw), app.revision)

    return app, report, dispatch, calls


@pytest.mark.parametrize("kw,setting", [(1.009, "-1000.0"), (-1.019, "1010"), (.009, "0")])
async def test_ess_matches_the_signed_watt_target_even_on_first_dispatch(ess_dispatch, kw, setting):
    app, report, dispatch, calls = ess_dispatch
    report(setting)
    await dispatch(kw)
    assert not calls and app.actuator.ess_sent_at is None
    assert not any(e["kind"] == "actuator_service" for e in archived(app.store).events())


async def test_ess_corrects_a_reset_within_the_same_ha_connection(ess_dispatch):
    app, report, dispatch, calls = ess_dispatch
    report("0")
    await dispatch()
    report("-1000")
    await dispatch()
    assert len(calls) == 1
    report("unavailable")
    report("0")
    app.observation = replace(app.observation, ess_power_kw=1.)
    await dispatch()
    await dispatch()
    report("-1000")
    await dispatch()
    assert calls == [{"service": "set_value", "entity_id": "number.ess_setpoint", "value": -1000}] * 3
    assert len([e for e in archived(app.store).events() if e["kind"] == "actuator_service"]) == len(calls)


async def test_ess_lag_suppresses_only_a_current_match(ess_dispatch):
    app, report, dispatch, calls = ess_dispatch
    # Test 5 left the HA setting at -2100 W while the inverter supplied 300 W.
    report("-2100")
    await dispatch(.3)
    sent = app.actuator.ess_sent_at
    assert sent is not None
    app.actuator.clock = lambda: sent + timedelta(seconds=10)
    await dispatch(.3)
    await dispatch(.3)
    assert [r["value"] for r in calls] == [-300] * 3
    assert app.actuator.ess_sent_at == sent
    await dispatch(2.1)
    assert len(calls) == 3
    assert app.actuator.ess_setpoint_kw() is None  # The old 300 W hold must not restore itself.
    report("-300")
    await dispatch(2.1)
    assert [r["value"] for r in calls] == [-300, -300, -300, -2100]
    assert app.actuator.ess_sent_at == sent + timedelta(seconds=10)


async def test_only_a_valid_watt_reading_can_suppress_a_permitted_zero(ess_dispatch):
    app, report, dispatch, calls = ess_dispatch
    for value, unit in [("unavailable", "W"), ("nan", "W"), ("0", "kW"), ("0", "W")]:
        report(value, unit)
        await dispatch(0.)
    assert [call["value"] for call in calls] == [0, 0, 0]
    app.ha.subscription.update(1, {"r": ["number.ess_setpoint"]}, app.now())
    await dispatch(0.)
    assert len(calls) == 4


async def test_no_ess_write_across_disconnect_or_revocation(ess_dispatch):
    app, report, dispatch, calls = ess_dispatch
    ha = app.ha.subscription
    report("0")
    ha.ready = False
    await dispatch()
    ha.ready = True
    async with app.actuator.ess_lock:
        task = asyncio.create_task(dispatch())
        await asyncio.sleep(0)
        ha.epoch += 1
        report("0")
    await task
    assert not calls
    assert not ha.update(ha.epoch - 1, {"r": ["number.ess_setpoint"]}, app.now())
    await dispatch()
    report("-1000")
    await dispatch()
    report("0")
    app.revision += 1
    await dispatch()
    assert [r["value"] for r in calls] == [-1000]


async def test_disconnected_ess_allows_only_a_current_protective_zero(ess_dispatch):
    app, report, _, calls = ess_dispatch
    ha = app.ha.subscription
    report("0")
    ha.ready = False
    clear = Command(app.revision, None, app.now(), 0, 0., 1, 0, 4., "SYNTHETIC loss", required_stop=True)

    async def dispatch(command):
        app.dispatch_pending["ess"] = command, app.observation
        await app.dispatch("ess", app.actuator)

    await dispatch(clear)  # Initial connection or intentional remapping.
    ha.disconnected = True
    for kw in (-1., 1., .009):
        await dispatch(replace(clear, ess_kw=kw))
    await dispatch(replace(clear, required_stop=False))
    await dispatch(replace(clear, generation=app.revision - 1))
    app.actuator.enabled = False
    await dispatch(clear)
    app.actuator.enabled = True
    async with app.actuator.ess_lock:
        waiting = asyncio.create_task(dispatch(clear))
        await asyncio.sleep(0)
        ha.ready, ha.disconnected, ha.epoch = True, False, ha.epoch + 1
        report("-1000")
    await waiting
    assert not calls

    ha.ready, ha.disconnected = False, True
    await dispatch(clear)
    await dispatch(clear)
    assert [call["value"] for call in calls] == [0]
    assert app.actuator.ess_ack is None


async def test_rejected_disconnect_clear_stays_visible_until_http_accepts(installation, ess_dispatch):
    app, _, _, rows, calls = installation
    ha = app.ha.subscription
    ha.ready, ha.disconnected = False, True
    clear = Command(app.revision, None, app.now(), 0, 0., 1, 0, 4., "SYNTHETIC loss", required_stop=True)
    missing = next(row for row in rows if row["entity_id"] == "number.ess_setpoint")
    rows.remove(missing)
    app.dispatch_pending["ess"] = clear, app.observation
    await app.dispatch("ess", app.actuator)
    assert "HTTP 404" in app.actuator.errors["ess"]
    assert app.actuator.ess_ack is None

    rows.append(missing)
    app.dispatch_pending["ess"] = clear, app.observation
    await app.dispatch("ess", app.actuator)
    assert "ess" not in app.actuator.errors and app.actuator.ess_ack is None
    assert [call["value"] for call in calls] == [0, 0]


async def test_ess_rechecks_the_current_setting_inside_the_writer_lock(ess_dispatch):
    app, report, dispatch, calls = ess_dispatch
    report("0")
    async with app.actuator.ess_lock:
        task = asyncio.create_task(dispatch())
        await asyncio.sleep(0)
        report("-1000")
    await task
    assert not calls
    async with app.actuator.ess_lock:
        task = asyncio.create_task(dispatch())
        await asyncio.sleep(0)
        report("0")
    await task
    assert [r["value"] for r in calls] == [-1000]


@pytest.mark.parametrize("entity", ["number.current", "select.phase", "select.force"])
async def test_hands_off_does_not_require_live_charger_writes(installation, entity):
    app, _, control, rows, calls = installation
    await control.set_ev_requested(False)
    rows[:] = [row for row in rows if row["entity_id"] != entity]
    await control.set_requested(True)
    await asyncio.gather(*app.protective_tasks)
    assert app.actuator.enabled and not app.actuator.ev_enabled
    with pytest.raises(ValueError, match="could not be checked"):
        await control.set_ev_requested(True)
    assert app.actuator.enabled and not app.actuator.ev_enabled
    assert app.store.get("ev_control_enabled") is False
    assert all(call["entity_id"] == "number.ess_setpoint" for call in calls)
    await control.set_requested(False)
    rows[:] = [row for row in rows if row["entity_id"] != "number.ess_setpoint"]
    await control.set_requested(True)
    assert app.actuator.enabled and not app.actuator.ev_enabled


async def test_installed_charger_uses_calibration_without_a_new_setting(installation):
    app, editor, *_ = installation
    assert "ev_power_profile" not in json.loads(editor.path.read_bytes())["capabilities"]
    assert app.snapshot.capabilities.ev_power_profile == "puma-2026-12"
    assert app.controller.c == app.snapshot.capabilities


async def test_ev_reengagement_checks_live_charger_controls_only(installation):
    app, editor, control, rows, _ = installation
    await control.set_ev_requested(False)
    await control.set_requested(True)
    await asyncio.gather(*app.protective_tasks)
    editor.entities = AsyncMock(side_effect=AssertionError("unexpected discovery"))
    ha = app.ha
    ha.subscribed = ha.subscription.ready = True
    ha.subscription.rows = {row["entity_id"]: row for row in rows
                            if row["entity_id"] in {"number.current", "select.force", "select.phase"}}
    current = ha.subscription.rows["number.current"]
    current["state"] = "unavailable"
    with pytest.raises(ValueError, match="unavailable"):
        await control.set_ev_requested(True)
    current["state"] = "6"
    current["attributes"]["unit_of_measurement"] = "kW"
    with pytest.raises(ValueError, match="incompatible unit"):
        await control.set_ev_requested(True)
    assert app.actuator.enabled and not app.actuator.ev_enabled
    current["attributes"]["unit_of_measurement"] = "A"
    await control.set_ev_requested(True)
    assert app.actuator.ev_enabled
    editor.entities.assert_not_awaited()


async def test_single_switch_changes_live_authority_persists_and_stops_both_devices(installation):
    app, editor, control, _, calls = installation
    original = editor.path.read_bytes()
    assert not control.state()["requested"] and not app.actuator.enabled
    assert not editor.read()["issues"]
    await control.set_requested(True)
    assert app.actuator.enabled and app.policy.control_enabled
    assert app.store.get("hardware_control_enabled") is True
    await asyncio.gather(*app.protective_tasks)
    calls.clear()
    await control.set_requested(False)
    assert not app.actuator.enabled and not app.policy.control_enabled
    assert app.store.get("hardware_control_enabled") is False
    assert calls == [{"service": "select_option", "entity_id": "select.force", "option": "1"},
                     {"service": "set_value", "entity_id": "number.ess_setpoint", "value": 0}]
    assert editor.path.read_bytes() == original
    assert not editor.read()["restart_required"]


@pytest.mark.parametrize("problem", ["demo", "stale", "unknown", "settings", "adapter"])
async def test_control_cannot_enable_until_settings_and_live_inputs_are_ready(installation, problem, monkeypatch):
    app, editor, control, _, calls = installation
    if problem == "demo":
        app.demo = True
    elif problem == "stale":
        app.observation = replace(app.observation, at=datetime.now(UTC) - timedelta(minutes=1))
    elif problem == "unknown":
        app.observation = replace(app.observation, quality="unknown")
    elif problem == "settings":
        editor.save(editor.read()["revision"], {"policy.daily_soc_percent": 61})
    else:
        monkeypatch.setattr(app, "ha", None)
    with pytest.raises(ValueError):
        await control.set_requested(True)
    assert not app.actuator.enabled and not control.requested
    assert app.store.get("hardware_control_enabled", False) is False
    assert not calls


@pytest.mark.parametrize("ev_enabled", [False, True])
async def test_master_enable_uses_current_evidence_without_discovery(installation, ev_enabled):
    app, editor, control, rows, _ = installation
    if not ev_enabled:
        await control.set_ev_requested(False)
    rows[:] = [row for row in rows if row["entity_id"] != "sensor.ev_soc"]
    next(row for row in rows if row["entity_id"] == "number.current")["state"] = "unavailable"
    editor.entities = AsyncMock(side_effect=AssertionError("unexpected discovery"))
    app.observation = replace(app.observation, ev_state_known=False, ev_phase_known=False)
    await control.set_requested(True)
    assert app.actuator.enabled
    assert not app.ev_valid
    editor.entities.assert_not_awaited()
    assert app.actuator.ev_enabled == ev_enabled


async def test_missing_ess_actuator_surfaces_on_dispatch_and_clears_on_success(installation):
    app, _, control, rows, calls = installation
    missing = next(row for row in rows if row["entity_id"] == "number.ess_setpoint")
    rows.remove(missing)
    await control.set_requested(True)
    await asyncio.gather(*app.protective_tasks)
    calls.clear()
    target = Command(app.revision, "SYNTHETIC", app.now(), 0, 1., 1, 0, 4., "Synthetic ESS target")
    app.dispatch_pending["ess"] = target, app.observation
    await app.dispatch("ess", app.actuator)
    assert app.actuator.enabled and app.actuator.ess_ack is None
    assert len(calls) == 1
    message = app.state()["error"]
    assert "ESS setpoint" in message and "HTTP 404" in message and "private" not in message
    assert "ev" not in app.actuator.errors
    rows.append(missing)
    app.dispatch_pending["ess"] = target, app.observation
    await app.dispatch("ess", app.actuator)
    assert app.actuator.ess_ack and "ess" not in app.actuator.errors
    assert any(e["kind"] == "actuator_error" and e["body"]["scope"] == "ess"
               and "HTTP 404" in e["body"]["reason"] for e in archived(app.store).events())


async def test_disable_revokes_inflight_commands_before_the_next_hardware_write(installation):
    app, _, control, _, calls = installation
    await control.set_requested(True)
    await asyncio.gather(*app.protective_tasks)
    calls.clear()
    started, release = asyncio.Event(), asyncio.Event()
    original = app.ha.service

    async def delayed(domain, service, body):
        if body.get("entity_id") == "number.ess_setpoint" and body.get("value") != 0:
            started.set()
            await release.wait()
        await original(domain, service, body)

    app.ha.service = delayed
    command = Command(app.revision, "test", app.now(), 1.38, -0.5, 1, 6, 4, "Verification only")
    dispatch = asyncio.create_task(app.actuator.apply(command, app.revision, app.observation))
    await asyncio.wait_for(started.wait(), 1)
    disabling = asyncio.create_task(control.set_requested(False))
    await asyncio.sleep(0)
    assert not app.actuator.enabled
    async with asyncio.timeout(1):
        while not any(call.get("entity_id") == "select.force" for call in calls):
            await asyncio.sleep(0)
    release.set()
    await asyncio.gather(dispatch, disabling)
    assert not any(call.get("entity_id") == "number.current" for call in calls)
    assert calls[-1] == {"service": "set_value", "entity_id": "number.ess_setpoint", "value": 0}


@pytest.mark.parametrize("failed", ["select.force", "number.ess_setpoint"])
async def test_disable_reports_either_failure_and_still_clears_the_other_device(installation, failed):
    app, _, control, _, calls = installation
    await control.set_requested(True)
    await asyncio.gather(*app.protective_tasks)
    calls.clear()
    original = app.ha.service

    async def fail_one(domain, service, body):
        if body.get("entity_id") == failed:
            raise RuntimeError("Verification stop failure")
        await original(domain, service, body)

    app.ha.service = fail_one
    with pytest.raises(RuntimeError, match="stop command failed"):
        await control.set_requested(False)
    assert not app.actuator.enabled and app.store.get("hardware_control_enabled") is False
    if failed == "select.force":
        assert calls[-1]["entity_id"] == "number.ess_setpoint" and calls[-1]["value"] == 0
    else:
        assert calls[-1]["entity_id"] == "select.force" and calls[-1]["option"] == "1"
    assert "stop command failed" in control.state()["reason"]
    before = len(calls)
    await control.set_requested(False)
    assert len(calls) == before and "stop command failed" in control.state()["reason"]


async def test_master_off_shows_both_outcomes_without_retrying(installation):
    from energymanager.adapters import service_error
    app, _, control, _, _ = installation
    await control.set_requested(True)
    await asyncio.gather(*app.protective_tasks)

    async def fail(domain, service, data):
        raise service_error(403 if data["entity_id"] == "select.force" else 302)

    app.ha.service = AsyncMock(side_effect=fail)
    with pytest.raises(RuntimeError) as failure:
        await control.set_requested(False)
    message = str(failure.value)
    assert "EV stop" in message and "HTTP 403" in message and "denied access" in message
    assert "ESS setpoint" in message and "HTTP 302" in message and "unconfirmed" in message
    assert not app.actuator.enabled
    assert (await control.set_requested(False))["reason"] == message
    assert app.ha.service.await_count == 2


async def test_off_cancels_an_enable_queued_on_the_master_lock(installation):
    app, _, control, _, calls = installation
    async with control.lock:
        enabling = asyncio.create_task(control.set_requested(True))
        await asyncio.sleep(0)
        disabling = asyncio.create_task(control.set_requested(False))
        await asyncio.sleep(0)
        assert not app.actuator.enabled and not control.requested
    with pytest.raises(ValueError, match="superseded"):
        await enabling
    await disabling
    assert not calls and app.store.get("hardware_control_enabled") is False


async def test_disabled_control_tick_does_not_wait_for_slow_stop_requests(installation):
    app, _, control, _, _ = installation
    await control.set_requested(True)
    await asyncio.gather(*app.protective_tasks)
    started, release = asyncio.Event(), asyncio.Event()
    original = app.ha.service

    async def delayed_stop(domain, service, body):
        if body.get("entity_id") == "select.force" and body.get("option") == "1":
            started.set()
            await release.wait()
        await original(domain, service, body)

    app.ha.service = delayed_stop
    disabling = asyncio.create_task(control.set_requested(False))
    await asyncio.wait_for(started.wait(), 1)
    command = Command(app.revision, None, app.now(), 0, 0, 1, 0, 4, "Control is off")
    try:
        await asyncio.wait_for(app.actuator.apply(command, app.revision, app.observation), 0.1)
    finally:
        release.set()
        await disabling
    assert not app.actuator.enabled


async def test_enable_persistence_failure_never_grants_authority(installation, monkeypatch):
    app, _, control, _, calls = installation

    def denied(*args):
        raise OSError("Verification disk error")

    monkeypatch.setattr(app.store, "put", denied)
    with pytest.raises(OSError):
        await control.set_requested(True)
    assert not app.actuator.enabled and not control.requested and not calls


async def test_off_still_stops_hardware_when_its_saved_state_cannot_be_written(installation, monkeypatch):
    app, _, control, _, calls = installation
    await control.set_requested(True)
    await asyncio.gather(*app.protective_tasks)
    calls.clear()
    original = app.store.put

    def denied(key, value):
        if key == "hardware_control_enabled":
            raise OSError("Verification disk error")
        return original(key, value)

    monkeypatch.setattr(app.store, "put", denied)
    with pytest.raises(RuntimeError, match="saved state"):
        await control.set_requested(False)
    assert not app.actuator.enabled and not control.requested
    assert calls[-2]["entity_id"] == "select.force" and calls[-1]["value"] == 0


async def test_saved_switch_waits_for_live_inputs_after_restart(installation):
    app, editor, control, _, _ = installation
    await control.set_requested(True)
    await asyncio.gather(*app.protective_tasks)
    app.actuator.enabled = False
    editor.entities = AsyncMock(side_effect=AssertionError("unexpected discovery"))
    app.observation = replace(app.observation, quality="unknown")
    resumed = HardwareControl(app, editor)
    assert resumed.requested and not resumed.state()["can_enable"]
    app.observation = replace(app.observation, at=datetime.now(UTC), quality="measured")
    resumed.start()
    try:
        async with asyncio.timeout(2):
            while not app.actuator.enabled:
                await asyncio.sleep(0.01)
    finally:
        await resumed.close()
    assert app.actuator.enabled
    editor.entities.assert_not_awaited()


async def test_control_route_requires_same_origin_json_and_never_enables_demo(installation):
    from energymanager.web import create_web
    app, editor, _, _, calls = installation
    webapp = create_web(app, configuration=editor)
    webapp.on_startup.clear()
    webapp.on_cleanup.clear()
    async with TestClient(TestServer(webapp)) as client:
        assert (await client.post("/api/control", json={"enabled": True})).status == 403
        assert (await client.post("/api/control", json={"enabled": True}, headers={
            "X-EnergyManager": "1", "Origin": "https://other.example"})).status == 403
        assert not calls
        headers = {"X-EnergyManager": "1"}
        assert (await client.post("/api/control", json={"enabled": "true"}, headers=headers)).status == 400
        app.demo = True
        assert (await client.post("/api/control", json={"enabled": True}, headers=headers)).status == 400
        assert not app.actuator.enabled and not calls


@pytest.mark.parametrize("field", ["home_assistant_url", "forecast_url", "token_environment", "allow_remote",
                                   "notification_webhook", "commissioning_reviewed", "exclusive_controller_confirmed",
                                   "policy.control_enabled"])
async def test_retired_controls_cannot_be_posted_through_settings(installation, field):
    _, editor, _, _, _ = installation
    original = editor.path.read_bytes()
    with pytest.raises(ValueError, match="Unknown"):
        editor.save(editor.read()["revision"], {field: True})
    assert editor.path.read_bytes() == original


async def test_legacy_config_is_backed_up_without_retired_controls_or_secret_exposure(installation, monkeypatch):
    app, editor, _, _, _ = installation
    document = json.loads(editor.path.read_bytes())
    document.update(commissioning_reviewed=True, exclusive_controller_confirmed=True,
                    allow_remote=False, home_assistant_url="http://legacy.example/api",
                    token_environment="OLD_TOKEN", forecast_url="http://legacy.example/forecast",
                    notification_webhook="https://legacy.example/notice")
    document["policy"]["control_enabled"] = True
    document["future_option"] = {"keep": "unchanged"}
    editor.path.write_text(json.dumps(document), encoding="utf-8")
    original = editor.path.read_bytes()
    editor.addon = True
    loaded = editor.read()
    assert "legacy.example" not in json.dumps(loaded)
    result = editor.save(loaded["revision"], {"policy.daily_soc_percent": 62})
    assert (editor.path.parent / result["backup"]).read_bytes() == original
    saved = json.loads(editor.path.read_bytes())
    assert saved["future_option"] == document["future_option"]
    assert "control_enabled" not in saved["policy"] and "commissioning_reviewed" not in saved
    assert "home_assistant_url" not in saved and "notification_webhook" not in saved
    assert not app.actuator.enabled
    monkeypatch.setenv("SUPERVISOR_TOKEN", "verification-supervisor-token")
    connection = HomeAssistantConnection.resolve(document, addon=True)
    assert connection.url == "http://supervisor/core/api" and connection.allow_remote
    assert connection.token == "verification-supervisor-token"
    restarted = configured_application(editor.path, app.store, addon=True)
    assert not restarted.actuator.enabled and not restarted.policy.control_enabled


async def test_phone_picker_discovers_actions_and_delivery_uses_selected_ha_target(installation):
    app, editor, _, rows, calls = installation
    rows.append({"entity_id": "notify.phone_entity", "state": "2026-10-23T10:00:00Z",
                 "attributes": {"friendly_name": "Entity phone"}})
    inventory = await editor.entities()
    assert {(t["entity_id"], t["kind"]) for t in inventory["notification_targets"]} == {
        ("notify.phone_entity", "entity"), ("notify.mobile_app_phone", "action")}
    body = {"kind": "peak_precharge", "peak_kw": 3.1, "avoided_peak_kw": 5, "day": "2026-10-23"}
    for kind, identifier in (("entity", "notify.phone_entity"), ("action", "notify.mobile_app_phone")):
        target = NotificationTarget(identifier, kind)
        app.notifications = Notifications(app.store, app.ha, target)
        for _ in range(2):
            app.notifications.enqueue("peak", body)
            await app.notifications.send_pending(app)
    assert len(calls) == 2
    assert calls[0]["service"] == "send_message" and calls[0]["entity_id"] == "notify.phone_entity"
    assert calls[1]["service"] == "mobile_app_phone" and "entity_id" not in calls[1]
    assert "3.1 kW" in calls[1]["message"]
    editor.save(editor.read()["revision"], {"notification_target": {"id": "notify.phone_entity", "kind": "entity"}})
    restarted = configured_application(editor.path, app.store)
    assert restarted.notifications.target == NotificationTarget("notify.phone_entity", "entity")


def test_missing_fields_are_reported_on_read_and_zero_values_are_valid(tmp_path):
    path = tmp_path / "settings.json"
    create_configuration_if_missing(path)
    editor = ConfigurationFile(path)
    original = path.read_bytes()
    loaded = editor.read()
    assert "measurements.ev_soc" in loaded["issues"]
    assert "actuators.current" in loaded["issues"]
    assert "policy.arrival_reserve_km" not in loaded["issues"]
    assert "notification_target" not in loaded["issues"]
    assert "Connections" not in {field["group"] for field in loaded["fields"]}
    assert "Commissioning" not in {field["group"] for field in loaded["fields"]}
    assert all(not field["help"] for field in loaded["fields"] if field["kind"] == "entity")
    assert path.read_bytes() == original


async def test_incomplete_saved_settings_keep_the_editor_available_without_planning_or_authority(tmp_path):
    from energymanager.web import create_web
    path = tmp_path / "settings.json"
    create_configuration_if_missing(path)
    document = json.loads(path.read_bytes())
    document["capabilities"].pop("ev_capacity_kwh")
    path.write_text(json.dumps(document), encoding="utf-8")
    store = open_store(tmp_path / "runtime")
    application = configured_application(path, store)
    assert application.configuration_error and application.observation.quality == "unknown"
    assert application.ha is None
    editor = ConfigurationFile(path, mode="configured")
    async with TestClient(TestServer(create_web(application, configuration=editor))) as client:
        current = await (await client.get("/api/state")).json()
        assert current["accepted"] is None and not current["control_enabled"]
        loaded = await (await client.get("/api/settings")).json()
        assert loaded["values"]["capabilities.ev_capacity_kwh"] is None
        assert "capabilities.ev_capacity_kwh" in loaded["issues"]
        result = await client.post("/api/settings", json={"revision": loaded["revision"],
            "values": {"capabilities.ev_capacity_kwh": 60}}, headers={"X-EnergyManager": "1"})
        assert result.status == 200
        assert (await result.json())["restart_required"]
        assert application.accepted is None and not store.decisions()


@pytest.mark.parametrize("acknowledge", [False, True])
async def test_hands_off_resets_message_but_only_acknowledgement_clears_fault(installation, acknowledge):
    from energymanager.ev_faults import EVFaults
    from test_goe import ChargerFixture

    app, _, control, _, _ = installation
    charger = ChargerFixture()
    app.actuator = charger.actuator
    app.now = lambda: charger.at
    app.ev_faults = EVFaults(app)
    charger.set("charger_error", 1)
    charger.refresh()
    await charger.tick()
    charger.refresh()
    await charger.tick()
    controller = app.actuator.goe_control
    assert controller.status == "EV fault; stopped"
    await control.set_ev_requested(False)
    assert not controller.status and app.actuator.delivery_fault
    assert app.ev_faults.current["status"] == "unresolved"

    charger.set("charger_error", 0)
    charger.set("force", 2)
    charger.set("charger_status", 3)
    charger.refresh()
    charger.calls.clear()
    _, app.observation = await charger.tick(power=1.146)
    assert not any(data["entity_id"] == charger.actuators["force"] for _, _, data in charger.calls)
    if acknowledge:
        app.ev_faults.acknowledge(app.ev_faults.current["id"])
    await control.set_ev_requested(True)
    assert not controller.status
    # Let plan invalidation settle before supplying a fresh charge request.
    await asyncio.gather(*app.protective_tasks)
    charger.refresh()
    await charger.start()
    assert app.actuator.delivery_fault is not acknowledge
    assert charger.rows[charger.actuators["force"]]["state"] == ("2" if acknowledge else "1")
    assert controller.status == ("Charging command confirmed" if acknowledge else "EV fault; stopped")


async def test_ev_hands_off_preserves_ess_and_master_stop(installation):
    app, editor, control, _, calls = installation
    await control.set_requested(True)
    original = editor.path.read_bytes()
    await control.set_ev_requested(False)
    assert calls == [] and app.actuator.enabled
    assert app.store.get("ev_control_enabled") is False
    assert not control.ev_state()["requested"]
    command = Command(app.revision, None, app.now(), 3, 13, 1, 1, 5, "Synthetic hands-off")
    await app.actuator.apply(command, app.revision, app.observation)
    assert calls and all(row["entity_id"] == "number.ess_setpoint" for row in calls)
    await asyncio.gather(*app.protective_tasks)
    calls.clear()
    await control.set_requested(False)
    assert calls == [{"service": "set_value", "entity_id": "number.ess_setpoint", "value": 0}]
    assert editor.path.read_bytes() == original
    restored = configured_application(editor.path, app.store)
    assert not restored.actuator.ev_enabled and not restored.controller.ev_enabled


async def test_ev_takeover_during_service_wait_revokes_next_write(installation):
    app, _, control, _, calls = installation
    await control.set_requested(True)
    started, release = asyncio.Event(), asyncio.Event()
    original = app.actuator.client.service
    async def delayed(domain, service, data):
        await original(domain, service, data)
        if data["entity_id"] == "select.force":
            started.set()
            await release.wait()
    app.actuator.client.service = delayed
    command = Command(app.revision, None, app.now(), 3, 13, 1, 1, 5, "Synthetic await boundary")
    applying = asyncio.create_task(app.actuator.apply(command, app.revision, app.observation))
    await started.wait()
    before = [row for row in calls if row["entity_id"] != "number.ess_setpoint"]
    off = asyncio.create_task(control.set_ev_requested(False))
    await asyncio.sleep(0)
    assert not app.actuator.ev_enabled and control.ev_state()["changing"]
    release.set()
    await asyncio.gather(applying, off)
    assert [row for row in calls if row["entity_id"] != "number.ess_setpoint"] == before
    assert not control.ev_state()["changing"]


async def test_ev_off_cancels_queued_enable_and_does_not_replay(installation):
    app, _, control, _, calls = installation
    await control.set_requested(True)
    await app.actuator.lock.acquire()
    enable = asyncio.create_task(control.set_ev_requested(True))
    await asyncio.sleep(0)
    disable = asyncio.create_task(control.set_ev_requested(False))
    await asyncio.sleep(0)
    app.actuator.lock.release()
    await asyncio.gather(enable, disable)
    assert not app.actuator.ev_enabled and not control.ev_requested
    assert all(row["entity_id"] == "number.ess_setpoint" for row in calls)
    assert app.store.get("ev_control_enabled") is False
    assert not app.actuator.goe_control.pending


def test_hands_off_ev_is_external_load_not_curtailment():
    from energymanager.control import FastControl
    from energymanager.forecasts import demo_snapshot
    snapshot = demo_snapshot()
    policy = replace(snapshot.policy, control_enabled=True)
    o = replace(snapshot.observation, house_kw=1, ev_power_kw=4, pv_ac_kw=0, pv_dc_kw=0,
                ess_kwh=10, ess_power_kw=0, quality="measured")
    external = FastControl(snapshot.capabilities, policy)
    external.ev_enabled = False
    baseline = FastControl(snapshot.capabilities, policy)
    a = external.tick(o, o.at, None, 1)
    b = baseline.tick(replace(o, house_kw=5, ev_power_kw=0), o.at, None, 1, ev_valid=False)
    assert a.ev_kw == 0
    assert a.ess_kw == pytest.approx(b.ess_kw)
    assert external.peak_evidence["unavoidable_kwh"] == pytest.approx(baseline.peak_evidence["unavoidable_kwh"])


async def test_ev_control_api_rejects_writes_while_hands_off(installation):
    from energymanager.web import create_web
    app, editor, _, _, calls = installation
    webapp = create_web(app, configuration=editor)
    webapp.on_startup.clear()
    webapp.on_cleanup.clear()
    async with TestClient(TestServer(webapp)) as client:
        headers = {"X-EnergyManager": "1"}
        assert (await client.post("/api/ev/control", json={"enabled": False})).status == 403
        assert (await client.post("/api/ev/control", json={"enabled": "false"}, headers=headers)).status == 400
        response = await client.post("/api/ev/control", json={"enabled": False}, headers=headers)
        assert response.status == 200 and not (await response.json())["requested"]
        assert (await client.post("/api/ev/control/phase", json={"option": "2"}, headers=headers)).status == 400
        response = await client.post("/api/ev/control", json={"enabled": True}, headers=headers)
        saved = await response.json()
        assert saved["revision"] == app.revision
        assert saved["requested"] and not saved["enabled"]  # The EV switch cannot enable the master.
        assert calls == []


async def test_no_reboot_button_is_exposed_in_settings(installation):
    _, editor, _, _, _ = installation
    assert "actuators.ev_reboot" not in editor.read()["values"]


async def test_phase_api_rejects_auto_and_submits_guarded_off_preparation(installation):
    from energymanager.web import create_web
    app, editor, control, _, calls = installation
    await control.set_requested(True)
    await asyncio.gather(*app.protective_tasks)
    webapp = create_web(app, configuration=editor)
    webapp.on_startup.clear()
    webapp.on_cleanup.clear()
    async with TestClient(TestServer(webapp)) as client:
        headers = {"X-EnergyManager": "1"}
        calls.clear()
        response = await client.post("/api/ev/control/phase", json={"option": "0"}, headers=headers)
        assert response.status == 400 and "Auto" in (await response.json())["error"]
        assert calls == []
        response = await client.post("/api/ev/control/phase", json={"option": "2"}, headers=headers)
        assert response.status == 200
        assert app.current_command.prepare_phase and app.current_command.current_a == 0
        assert not any(c.get("entity_id") == app.actuator.entities["phase"] for c in calls)
        assert not any(c.get("entity_id") == app.actuator.entities["force"] and c.get("option") == "2" for c in calls)

        from energymanager.adapters import HAServiceError
        failure = "EV phase change — Home Assistant denied access (HTTP 403)."
        app.request_ev_phase = AsyncMock(side_effect=HAServiceError(failure))
        response = await client.post("/api/ev/control/phase", json={"option": "2"}, headers=headers)
        assert response.status == 503 and (await response.json())["error"] == failure
