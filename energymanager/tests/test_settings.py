import json
import socket
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from aiohttp.abc import AbstractResolver
from aiohttp.test_utils import TestClient, TestServer

from energymanager.configuration import configured_application, create_configuration_if_missing
from energymanager.service import Application
from energymanager.settings import ConfigurationConflict, ConfigurationFile, SettingsValidationError
from pg_fixture import open_store
from energymanager.web import create_web
from test_first_slice import tiny


def configuration_file(tmp_path: Path) -> ConfigurationFile:
    path = tmp_path / "energymanager.json"
    create_configuration_if_missing(path)
    return ConfigurationFile(path)


def test_legacy_planning_settings_are_read_without_rewriting(tmp_path):
    path = configuration_file(tmp_path).path
    data = json.loads(path.read_bytes())
    del data["policy"]["worker_processes"]
    data["policy"]["planning_budget_seconds"] = 240
    original = json.dumps(data).encode()
    path.write_bytes(original)
    editor = ConfigurationFile(path, mode="configured")
    current = editor.read()
    assert current["values"]["policy.worker_processes"] == 4
    assert current["values"]["policy.planning_budget_seconds"] == 240
    assert not current["restart_required"] and path.read_bytes() == original
    for bad in (0, -1, 1.5, True, None, "4"):
        with pytest.raises(SettingsValidationError) as err:
            editor.save(current["revision"], {"policy.worker_processes": bad})
        assert "policy.worker_processes" in err.value.errors and path.read_bytes() == original


@pytest.mark.parametrize("demo", [False, True])
async def test_live_planning_settings_only_change_future_configured_requests(tmp_path, demo):
    editor = ConfigurationFile(configuration_file(tmp_path).path, mode="demo" if demo else "configured")
    frozen = tiny(planning_budget_seconds=120)
    application = Application(open_store(tmp_path / "live-settings"), snapshot=frozen, policy=frozen.policy,
                              demo=demo)
    headers = {"X-EnergyManager": "1"}
    async with TestClient(TestServer(create_web(application, configuration=editor))) as client:
        original = application.request_plan("first")["planning_activity"]
        loaded = await (await client.get("/api/settings")).json()

        async def change(changes, current):
            response = await client.post("/api/settings", headers=headers, json={
                "revision": current["revision"], "values": changes,
            })
            assert response.status == 200
            return await response.json()

        saved = await change({"policy.worker_processes": 2, "policy.planning_budget_seconds": 30}, loaded)
        assert saved["restart_required"] is demo
        assert application.planning_activity["request_id"] == original["request_id"]
        assert (application.planning_activity["budget_seconds"], application.planning_activity["worker_processes"]) == (120, 4)
        assert application.snapshot is frozen
        application.start_planning(120)
        first_policy = application.build_snapshot().policy
        assert (first_policy.planning_budget_seconds, first_policy.worker_processes) == (120, 4)
        new = application.request_plan("second", restart=True)["planning_activity"]
        assert (new["budget_seconds"], new["worker_processes"]) == ((120, 4) if demo else (30, 2))
        application.start_planning(new["budget_seconds"])
        policy = application.build_snapshot().policy
        assert (policy.planning_budget_seconds, policy.worker_processes) == ((120, 4) if demo else (30, 2))
        assert json.loads(editor.path.read_bytes())["policy"]["worker_processes"] == 2
        saved = await change({"policy.daily_soc_percent": 61, "policy.worker_processes": 1}, saved)
        assert saved["restart_required"] and application.policy.daily_soc_percent == frozen.policy.daily_soc_percent
        assert application.policy.worker_processes == (4 if demo else 1)
        assert application.policy.planning_budget_seconds == (120 if demo else 30)
        conflict = await client.post("/api/settings", headers=headers, json={
            "revision": loaded["revision"], "values": {"policy.worker_processes": 6},
        })
        assert conflict.status == 409 and application.policy.worker_processes == (4 if demo else 1)
    application.store.close()


def test_editor_covers_template_and_preserves_future_fields_and_backup(tmp_path):
    editor = configuration_file(tmp_path)
    data = json.loads(editor.path.read_bytes())
    data["future_version"] = {"private_setting": "keep-me"}
    original = json.dumps(data, indent=4).encode()
    editor.path.write_bytes(original)
    loaded = editor.read()
    assert "private_setting" not in json.dumps(loaded)
    paths = set(loaded["values"])
    for key, value in data.items():
        if key == "future_version":
            continue
        if isinstance(value, dict):
            assert {f"{key}.{child}" for child in value} <= paths
        else:
            assert key in paths
    result = editor.save(loaded["revision"], {
        "measurements.ev_soc": "sensor.car_battery", "policy.daily_soc_percent": 61,
    })
    assert result["restart_required"]
    assert result["values"]["measurements.ev_soc"] == "sensor.car_battery"
    assert (editor.path.parent / result["backup"]).read_bytes() == original
    assert json.loads(editor.path.read_bytes())["future_version"] == data["future_version"]
    restarted = ConfigurationFile(editor.path)
    assert not restarted.read()["restart_required"]
    store = open_store(tmp_path / "restart")
    try:
        application = configured_application(editor.path, store)
        assert application.ha.entities["ev_soc"] == "sensor.car_battery"
        assert application.policy.daily_soc_percent == 61
        assert not application.policy.control_enabled
        assert application.goals == ()  # Configured startup must not inherit demonstration journeys.
    finally:
        store.close()


@pytest.mark.parametrize("legacy_dwell", [None, 600, 900])
def test_retired_phase_cooldown_is_optional_hidden_and_old_configuration_remains_readable(tmp_path, legacy_dwell):
    editor = configuration_file(tmp_path)
    data = json.loads(editor.path.read_bytes())
    assert "phase_dwell_seconds" not in data["capabilities"]
    if legacy_dwell is not None:
        data["capabilities"]["phase_dwell_seconds"] = legacy_dwell
    editor.path.write_text(json.dumps(data), encoding="utf-8")
    loaded = editor.read()
    assert "capabilities.phase_dwell_seconds" not in loaded["values"]
    editor.validate(data)
    store = open_store(tmp_path / "configuration")
    try:
        app = configured_application(editor.path, store)
        assert app.ha is not None
        assert not app.actuator.enabled
    finally:
        store.close()


@pytest.mark.parametrize("changes", [
    {"capabilities.ev_capacity_kwh": -1},
    {"capabilities.ess_automatic_soc_percent": 100},
    {"capabilities.ess_recovery_hysteresis_pp": -1},
    {"capabilities.ess_recovery_hysteresis_pp": 21},
        {"capabilities.ess_lower_soc_percent": 50},
    {"capabilities.minimum_current_a": 20},
    {"capabilities.phases": [2]},
    {"policy.export_eur_kwh": 999},
    {"policy.timezone": "Unknown/Zone"},
    {"policy.daily_time": "25:01"},
    {"policy.control_period_seconds": 0},
    {"policy.import_eur_kwh": float("nan")},
    {"measurements.ev_soc": "sensor.bad entity"},
    {"actuators.current": "sensor.current"},
    {"capabilities.minimum_current_a": 6.5},
])
def test_invalid_settings_never_replace_file_or_create_backup(tmp_path, changes):
    editor = configuration_file(tmp_path)
    original = editor.path.read_bytes()
    with pytest.raises(SettingsValidationError):
        editor.save(editor.read()["revision"], changes)
    assert editor.path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [editor.path]


def test_existing_installation_gets_recovery_default_and_accepts_fractional_band(tmp_path):
    editor = configuration_file(tmp_path)
    data = json.loads(editor.path.read_bytes())
    key = "ess_recovery_hysteresis_pp"
    assert data["capabilities"].pop(key) == 2
    original = json.dumps(data).encode()
    editor.path.write_bytes(original)
    loaded = editor.read()
    assert loaded["values"]["capabilities." + key] == 2
    assert editor.path.read_bytes() == original
    editor.save(loaded["revision"], {"capabilities." + key: .5})
    store = open_store(tmp_path / "restart")
    try:
        assert configured_application(editor.path, store).snapshot.capabilities.ess_recovery_hysteresis_pp == .5
    finally:
        store.close()


def test_upgrade_preserves_saved_one_point_recovery_setting(tmp_path):
    editor = configuration_file(tmp_path)
    editor.save(editor.read()["revision"], {"capabilities.ess_recovery_hysteresis_pp": 1.0})
    restarted = ConfigurationFile(editor.path)
    assert restarted.read()["values"]["capabilities.ess_recovery_hysteresis_pp"] == 1.0


def test_noop_unknown_fields_and_concurrent_edits(tmp_path):
    editor = configuration_file(tmp_path)
    loaded = editor.read()
    assert editor.save(loaded["revision"], {})["backup"] is None
    with pytest.raises(ValueError, match="Unknown configuration fields"):
        editor.save(loaded["revision"], {"unexpected.token": "anything"})

    def save_target(target):
        try:
            return editor.save(loaded["revision"], {"policy.daily_soc_percent": target})
        except ConfigurationConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(save_target, [51, 52]))
    assert results.count("conflict") == 1
    assert len(list(tmp_path.glob("*.backup-*.json"))) == 1
    assert json.loads(editor.path.read_bytes())["policy"]["daily_soc_percent"] in (51, 52)
    externally_edited = editor.path.read_bytes() + b"\n"
    editor.path.write_bytes(externally_edited)
    with pytest.raises(ConfigurationConflict):
        editor.save(loaded["revision"], {"policy.daily_soc_percent": 60})
    assert editor.path.read_bytes() == externally_edited


def test_failed_atomic_replace_keeps_original_and_backup(tmp_path, monkeypatch):
    editor = configuration_file(tmp_path)
    original = editor.path.read_bytes()

    def denied(*args):
        raise PermissionError("File is locked")

    monkeypatch.setattr("energymanager.settings.os.replace", denied)
    with pytest.raises(PermissionError):
        editor.save(editor.read()["revision"], {"policy.daily_soc_percent": 61})
    assert editor.path.read_bytes() == original
    backups = list(tmp_path.glob("*.backup-*.json"))
    assert len(backups) == 1 and backups[0].read_bytes() == original
    assert set(tmp_path.iterdir()) == {editor.path, backups[0]}


async def test_settings_round_trip_http_conflict_validation_and_same_origin(tmp_path):
    editor = configuration_file(tmp_path)
    snapshot = tiny()
    application = Application(open_store(tmp_path / "state"), snapshot=snapshot, policy=snapshot.policy)
    async with TestClient(TestServer(create_web(application, configuration=editor))) as client:
        response = await client.get("/api/settings")
        assert response.headers["Cache-Control"] == "no-store"
        loaded = await response.json()
        body = {"revision": loaded["revision"], "values": {"measurements.ev_soc": "sensor.real_car"}}
        response = await client.post("/api/settings", json=body)
        assert response.status == 403
        headers = {"X-EnergyManager": "1"}
        response = await client.post("/api/settings", json=body,
                                     headers={**headers, "Origin": "https://other.example"})
        assert response.status == 403
        response = await client.post("/api/settings", json=body, headers=headers)
        assert response.status == 200
        saved = await response.json()
        assert saved["backup"] and saved["restart_required"]
        assert not application.policy.control_enabled
        assert application.snapshot.policy.daily_soc_percent == snapshot.policy.daily_soc_percent
        response = await client.post("/api/settings", json=body, headers=headers)
        assert response.status == 409
        response = await client.post("/api/settings", json={
            "revision": saved["revision"], "values": {"actuators.current": "sensor.bad_domain"},
        }, headers=headers)
        assert response.status == 400
        assert "actuators.current" in (await response.json())["errors"]
        response = await client.post("/api/settings", json={"revision": saved["revision"]}, headers=headers)
        assert response.status == 400
        response = await client.get("/settings.js")
        assert response.status == 200 and "EntityPicker" in await response.text()
        for asset in ("display.js", "date-time.js", "datetime-picker.js", "ev-schedule.js"):
            response = await client.get("/" + asset)
            assert response.status == 200 and response.content_type == "text/javascript"


async def test_real_ha_entity_discovery_is_read_only_and_keeps_credentials_server_side(tmp_path, monkeypatch):
    editor = configuration_file(tmp_path)
    calls = []

    async def states(request):
        calls.append((request.method, request.path))
        assert request.headers["Authorization"] == "Bearer synthetic-test-credential"
        return web.json_response([
            {"entity_id": "sensor.car_battery", "state": "48", "attributes": {
                "friendly_name": "Car battery", "unit_of_measurement": "%", "private": "omit-this",
            }},
            {"entity_id": "number.charger_current", "state": "6", "attributes": {
                "friendly_name": "Charger current", "unit_of_measurement": "A",
            }},
            {"entity_id": "sensor.offline", "state": "unavailable", "attributes": {}},
        ])

    fake = web.Application()
    fake.router.add_get("/api/states", states)
    monkeypatch.setenv("ENERGY_MANAGER_HA_TOKEN", "synthetic-test-credential")
    async with TestServer(fake) as server:
        document = json.loads(editor.path.read_bytes())
        document["home_assistant_url"] = str(server.make_url("/api"))
        editor.path.write_text(json.dumps(document), encoding="utf-8")
        result = await editor.entities()
        assert calls == [("GET", "/api/states")]
        assert result["entities"][0] == {
            "entity_id": "sensor.car_battery", "name": "Car battery", "state": "48", "unit": "%",
        }
        encoded = json.dumps(result)
        assert "synthetic-test-credential" not in encoded
        assert "omit-this" not in encoded
        assert "unavailable" in encoded


class LocalSupervisorResolver(AbstractResolver):
    def __init__(self, port):
        self.port = port

    async def resolve(self, host, port=0, family=socket.AF_INET):
        assert host == "supervisor"
        return [{"hostname": host, "host": "127.0.0.1", "port": self.port,
                 "family": socket.AF_INET, "proto": 0, "flags": 0}]

    async def close(self):
        pass


async def test_addon_discovers_entities_via_real_local_supervisor_proxy_fixture(tmp_path, monkeypatch):
    editor = configuration_file(tmp_path)
    editor.addon = True
    calls = []

    async def states(request):
        calls.append((request.method, request.path, request.headers.get("Authorization")))
        return web.json_response([{"entity_id": "sensor.real_entity", "state": "on"}])

    fake = web.Application()
    fake.router.add_get("/core/api/states", states)
    monkeypatch.setenv("SUPERVISOR_TOKEN", "synthetic-supervisor-token")
    real_session = aiohttp.ClientSession
    async with TestServer(fake) as server:
        def local_session(**kwargs):
            kwargs.setdefault("connector", aiohttp.TCPConnector(resolver=LocalSupervisorResolver(server.port)))
            return real_session(**kwargs)

        monkeypatch.setattr(aiohttp, "ClientSession", local_session)
        result = await editor.entities()
    assert calls == [("GET", "/core/api/states", "Bearer synthetic-supervisor-token")]
    assert result["entities"][0]["entity_id"] == "sensor.real_entity"
    assert "synthetic-supervisor-token" not in json.dumps(result)
    assert "allow_remote" not in editor.read()["values"]


async def test_discovery_outage_does_not_block_editing_or_expose_error_body(tmp_path):
    editor = configuration_file(tmp_path)

    async def denied(request):
        return web.Response(status=401, text="private backend response")

    fake = web.Application()
    fake.router.add_get("/api/states", denied)
    async with TestServer(fake) as server:
        document = json.loads(editor.path.read_bytes())
        document["home_assistant_url"] = str(server.make_url("/api"))
        editor.path.write_text(json.dumps(document), encoding="utf-8")
        snapshot = tiny()
        application = Application(open_store(tmp_path / "state"), snapshot=snapshot, policy=snapshot.policy)
        async with TestClient(TestServer(create_web(application, configuration=editor))) as client:
            response = await client.get("/api/settings/entities")
            assert response.status == 503
            body = await response.text()
            assert "401" in body and "private backend response" not in body
            loaded = await (await client.get("/api/settings")).json()
            response = await client.post("/api/settings", json={
                "revision": loaded["revision"], "values": {"policy.daily_soc_percent": 62},
            }, headers={"X-EnergyManager": "1"})
            assert response.status == 200
            assert (await response.json())["values"]["policy.daily_soc_percent"] == 62


def test_optional_vehicle_charging_sensor_round_trips_and_reaches_configured_sampler(tmp_path):
    editor = configuration_file(tmp_path)
    loaded = editor.read()
    assert loaded["values"]["ev_diagnostics.vehicle_charging"] == ""
    saved = editor.save(loaded["revision"], {"ev_diagnostics.vehicle_charging": "sensor.synthetic_ford_charging"})
    assert saved["restart_required"]
    store = open_store(tmp_path / "vehicle")
    try:
        app = configured_application(editor.path, store)
        assert app.actuator.charger.vehicle.entity == "sensor.synthetic_ford_charging"
        assert app.actuator.charger.entities["vehicle_charging"] == "sensor.synthetic_ford_charging"
    finally:
        store.close()


def test_p1_energy_mapping_save_restart_and_old_configuration_upgrade(tmp_path):
    editor = configuration_file(tmp_path)
    document = json.loads(editor.path.read_bytes())
    for direction in ("import", "export"):
        document["measurements"].pop(f"grid_{direction}_kwh", None)
    editor.path.write_text(json.dumps(document), encoding="utf-8")
    loaded = editor.read()
    editor.validate(document)  # Missing daily counters do not disable existing control.
    saved = editor.save(loaded["revision"], {
        "measurements.grid_import_kwh": "sensor.synthetic_cumulative_import",
        "measurements.grid_export_kwh": "sensor.synthetic_cumulative_export"})
    assert saved["restart_required"]
    assert (editor.path.parent / saved["backup"]).is_file()
    store = open_store(tmp_path / "restart")
    try:
        app = configured_application(editor.path, store)
        assert app.ha.entities["grid_import_kwh"] == "sensor.synthetic_cumulative_import"
        assert app.ha.entities["grid_export_kwh"] == "sensor.synthetic_cumulative_export"
        assert not app.actuator.enabled
    finally:
        store.close()


def test_key_is_write_only_preserved_on_blank_replaceable_and_explicitly_clearable(tmp_path):
    editor = configuration_file(tmp_path)
    key = "synthetic-only-secret"
    result = editor.save(editor.read()["revision"], {"maps.api_key": key})
    assert key not in json.dumps(result)
    assert result["secrets"]["maps.api_key"] and not result["restart_required"]
    result = editor.save(result["revision"], {"maps.api_key": ""})
    assert editor.routing_settings()["api_key"] == key
    result = editor.save(result["revision"], {"maps.api_key": None})
    assert not result["secrets"]["maps.api_key"] and editor.routing_settings()["api_key"] == ""


def test_retired_calendar_configuration_opens_and_saves_without_validating_old_links(tmp_path):
    editor = configuration_file(tmp_path)
    old = json.loads(editor.path.read_bytes())
    old["calendars"] = [{"url": "invalid formerly stored subscription", "routing": True}]
    original = json.dumps(old).encode()
    editor.path.write_bytes(original)
    store = open_store(tmp_path / "upgrade")
    try:
        # The starter file can report missing installation entities but never validates old subscriptions.
        app = configured_application(editor.path, store)
        assert not app.configuration_error or "calendar" not in app.configuration_error.lower()
    finally:
        store.close()
    read = editor.read()
    assert "calendars" not in read["values"]
    result = editor.save(read["revision"], {})
    assert "calendars" not in json.loads(editor.path.read_bytes())
    assert (editor.path.parent / result["backup"]).read_bytes() == original


def test_heat_pump_settings_upgrade_keeps_only_unit_power(tmp_path):
    editor = configuration_file(tmp_path)
    document = json.loads(editor.path.read_bytes())
    retired = {"heat_pump_kw", "heat_pump_kwh", "heat_pump_indoor_kwh", "heat_pump_outdoor_kwh"}
    assert retired.isdisjoint(document["measurements"])
    document["measurements"].update({key: "sensor." + key for key in retired})
    document["measurements"].update(heat_pump_indoor_kw="sensor.inside", future_sensor="sensor.future")
    original = json.dumps(document).encode()
    editor.path.write_bytes(original)
    loaded = editor.read()
    fields = {f["path"]: f for f in loaded["fields"] if f["path"].startswith("measurements.heat_pump_")}
    assert set(fields) == {"measurements.heat_pump_indoor_kw", "measurements.heat_pump_outdoor_kw"}
    for unit in ("indoor", "outdoor"):
        field = fields[f"measurements.heat_pump_{unit}_kw"]
        assert f"{unit} unit" in field["label"].lower()
        assert field["units"] == ("W", "kW") and not field["required"]
    assert not any(f"measurements.{key}" in loaded["values"] for key in retired)
    assert editor.path.read_bytes() == original
    with pytest.raises(ValueError, match="Unknown configuration fields"):
        editor.save(loaded["revision"], {"measurements.heat_pump_kw": "sensor.whole"})
    saved = editor.save(loaded["revision"], {"measurements.heat_pump_outdoor_kw": "sensor.outside"})
    assert saved["restart_required"]
    assert (editor.path.parent / saved["backup"]).read_bytes() == original
    mapped = json.loads(editor.path.read_bytes())["measurements"]
    assert retired.isdisjoint(mapped) and mapped["future_sensor"] == "sensor.future"
    assert mapped["heat_pump_indoor_kw"] == "sensor.inside"
    assert mapped["heat_pump_outdoor_kw"] == "sensor.outside"
    store = open_store(tmp_path / "synthetic")
    try:
        app = configured_application(editor.path, store)
        assert app.archive_meters == {
            "heat_pump_indoor_kw": "sensor.inside", "heat_pump_outdoor_kw": "sensor.outside",
        }
        assert not any(key.startswith("heat_pump_") for key in app.ha.entities)
    finally:
        store.close()
