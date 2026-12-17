"""Synthetic native-dashboard discovery and versioned asset delivery."""

import gzip
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp.test_utils import TestClient, TestServer

from energymanager import __version__
from energymanager.control import GuardedActuator
from energymanager.dashboard import dashboard_manifest
from energymanager.goe import GoEReadings
from energymanager.service import Application
from energymanager.store import Store
from energymanager.web import create_web
from test_first_slice import tiny


def test_manifest_uses_active_entities_and_never_exposes_credentials(tmp_path):
    snapshot = tiny()
    application = Application(Store(tmp_path / "synthetic.sqlite"), snapshot=snapshot)
    application.ha = SimpleNamespace(entities={"ev_soc": "sensor.synthetic_car"}, token="PRIVATE")
    assert dashboard_manifest(application)["entities"] == {}  # Never mix HA with demo inputs.
    application.demo = False
    manifest = dashboard_manifest(application)
    assert manifest == {"protocol": 1, "version": __version__, "demo": False,
                        "entities": {"ev_soc": "sensor.synthetic_car"}, "history_sources": {"house": [], "grid": []},
                        "phase_selector": None}
    application.store.close()


def test_manifest_exposes_only_configured_ev_history_sources_without_control_or_private_settings(tmp_path):
    snapshot = tiny()
    application = Application(Store(tmp_path / "synthetic.sqlite"), snapshot=snapshot)
    application.ha = SimpleNamespace(entities={"ev_kw": "sensor.synthetic_power"}, token="PRIVATE")
    actuators = {"force": "select.synthetic_force", "phase": "select.synthetic_phase",
                 "current": "number.synthetic_current", "ess_setpoint": "number.private_ess"}
    diagnostics = {key: f"sensor.synthetic_{key}" for key in
                   ("ev_status", "charger_status", "charger_error", "heartbeat")}
    diagnostics["charge_allowed"] = ""
    diagnostics["vehicle_charging"] = "sensor.synthetic_ford_status"
    application.actuator = GuardedActuator(SimpleNamespace(), actuators, snapshot.capabilities,
                                           charger=GoEReadings(actuators, diagnostics))
    assert dashboard_manifest(application)["entities"] == {}
    application.demo = False
    manifest = dashboard_manifest(application)
    assert manifest["entities"] == {"ev_kw": "sensor.synthetic_power",
                                    **{key: entity for key, entity in diagnostics.items() if entity},
                                    **{key: actuators[key] for key in ("force", "phase", "current")}}
    assert "charge_allowed" not in manifest["entities"]
    assert "ess_setpoint" not in manifest["entities"] and "PRIVATE" not in str(manifest)
    assert manifest["phase_selector"] == manifest["entities"]["phase"]
    application.store.close()


async def test_versioned_native_bundle_is_complete_and_rejects_stale_versions(tmp_path):
    application = Application(Store(tmp_path / "synthetic.sqlite"), snapshot=tiny())
    async with TestClient(TestServer(create_web(application))) as client:
        response = await client.get("/api/dashboard")
        assert response.headers["Cache-Control"] == "no-store"
        assert (await response.json())["version"] == __version__
        for name in ("native-dashboard.js", "native-live.js", "native-dashboard.css", "dashboard-client.js", "text-selection.js", "ev-status.js", "session-details.js", "appliance-profiles.js", "profile-chart.js",
                     "application-view.js", "ess-timeline.js", "peak-display.js", "ha-history.js", "graph-history.js", "graph-cursor.js", "view.html", "settings.js", "datetime-picker.js", "style.css"):
            response = await client.get(f"/frontend/{__version__}/{name}")
            assert response.status == 200, name
            assert response.headers["Cache-Control"] == "no-cache"
            assert await response.read()
        response = await client.get("/frontend/0.0.0/native-dashboard.js")
        assert response.status == 409
        response = await client.get(f"/frontend/{__version__}/configuration.example.json")
        assert response.status == 404
        response = await client.get(f"/frontend/{__version__}/native-dashboard.js", headers={"Host": "outside.test"})
        assert response.status == 403


async def test_dashboard_compression_preserves_compact_state_history_and_versioned_assets(tmp_path, monkeypatch):
    application = Application(Store(tmp_path / "synthetic.sqlite"), snapshot=tiny())
    monkeypatch.setattr(application, "start", AsyncMock())
    plan = dict(id="synthetic", intervals=[{"house_kw": 1.0}] * 200)
    monkeypatch.setattr(application, "state", lambda: dict(accepted=plan, observed=[]))
    history = {"series": {"house": [[t, 1000] for t in range(500)]}}
    monkeypatch.setattr("energymanager.web.graph_history", lambda *args: history)
    async with TestClient(TestServer(create_web(application))) as client:
        for path, directive in (
            ("/api/state?compact=1", "no-store"),
            ("/api/history?start=2026-01-01T10:00:00Z&end=2026-01-01T12:00:00Z", "no-store"),
            (f"/frontend/{__version__}/application-view.js", "no-cache"),
        ):
            plain = await client.get(path, headers={"Accept-Encoding": "gzip;q=0, identity"}, auto_decompress=False)
            assert plain.status == 200 and "Content-Encoding" not in plain.headers
            body = await plain.read()
            compressed = await client.get(path, headers={"Accept-Encoding": "br, gzip"}, auto_decompress=False)
            assert compressed.headers["Content-Encoding"] == "gzip"
            assert compressed.headers["Vary"] == "Accept-Encoding"
            assert compressed.headers["Cache-Control"] == directive
            data = await compressed.read()
            assert len(data) < len(body) and gzip.decompress(data) == body
        small = await client.get("/api/state?compact=1&plan_id=synthetic", auto_decompress=False)
        assert "Content-Encoding" not in small.headers
        result = json.loads(await small.read())
        assert result["accepted_unchanged"] and "accepted" not in result


def test_installed_loader_and_managed_yaml_are_self_contained():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    packaged = root / "energymanager/src/energymanager/assets/ha-card.js"
    assert packaged.read_bytes() == (root / "energymanager-dashboard/energymanager-card.js").read_bytes()
    yaml = (root / "energymanager-dashboard/energymanager-dashboard.yaml").read_text(encoding="utf-8")
    assert "type: custom:energymanager" in yaml
    assert "iframe" not in yaml and "REPLACE_WITH" not in yaml


def test_manifest_phase_selector_uses_actuator_mapping_and_is_hidden_in_demo(tmp_path):
    from energymanager.control import FakeActuator, GuardedActuator

    snapshot = tiny()
    application = Application(Store(tmp_path / "synthetic.sqlite"), snapshot=snapshot)
    application.ha = SimpleNamespace(entities={"ev_phases": "sensor.phase_measurement"})
    application.actuator = GuardedActuator(SimpleNamespace(), {"phase": "select.synthetic_phase"},
                                           snapshot.capabilities)
    assert dashboard_manifest(application)["phase_selector"] is None
    application.demo = False
    assert dashboard_manifest(application)["phase_selector"] == "select.synthetic_phase"
    application.actuator = FakeActuator()
    assert dashboard_manifest(application)["phase_selector"] is None
    application.store.close()


def test_history_groups_follow_the_configured_house_measurement_source(tmp_path):
    from energymanager.measurements import MeasurementOptions
    app = Application(Store(tmp_path / "sources.sqlite"), snapshot=tiny(), demo=False)
    keys = ("house_kw", "ev_kw", "pv_ac_kw", "ess_kw", "grid_import_kw", "grid_export_kw")
    entities = {key: "sensor.synthetic_" + key for key in keys}
    expected = {
        "direct": (["house_kw"], ["house_kw", "ev_kw", "pv_ac_kw", "ess_kw"]),
        "total_consumption": (["house_kw", "ev_kw"], ["house_kw", "pv_ac_kw", "ess_kw"]),
        "signed_grid": (["house_kw", "pv_ac_kw", "ess_kw", "ev_kw"], ["house_kw"]),
        "separate_grid": (["grid_import_kw", "grid_export_kw", "pv_ac_kw", "ess_kw", "ev_kw"],
                          ["grid_import_kw", "grid_export_kw"]),
    }
    for mode, (house, grid) in expected.items():
        app.ha = SimpleNamespace(entities=entities, options=MeasurementOptions(house_source=mode))
        sources = dashboard_manifest(app)["history_sources"]
        assert sources == {"house": [entities[key] for key in house], "grid": [entities[key] for key in grid]}
    app.demo = True
    assert dashboard_manifest(app)["history_sources"] == {"house": [], "grid": []}
    app.store.close()
