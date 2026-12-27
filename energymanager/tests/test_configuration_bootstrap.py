import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from energymanager import __main__ as entrypoint
from energymanager.configuration import configured_application, create_configuration_if_missing
from energymanager.control import GuardedActuator
from pg_fixture import open_store
from energymanager.store import StorageUnavailable


def test_missing_configuration_creates_complete_disabled_starter(tmp_path: Path) -> None:
    path = tmp_path / "new folder" / "energymanager.json"
    assert create_configuration_if_missing(path)
    data = json.loads(path.read_text(encoding="utf-8"))
    example = Path(__file__).parents[1] / "configuration.example.json"
    assert data == json.loads(example.read_text(encoding="utf-8"))
    assert data["_description"].startswith("SYNTHETIC EXAMPLE ONLY")
    assert "allow_remote" not in data
    assert "commissioning_reviewed" not in data
    assert "exclusive_controller_confirmed" not in data
    assert "control_enabled" not in data["policy"]
    store = open_store(tmp_path / "state")
    try:
        application = configured_application(path, store)
        assert isinstance(application.actuator, GuardedActuator) and not application.actuator.enabled
        assert not application.demo
        assert application.observation.quality == "unknown"
    finally:
        store.close()


@pytest.mark.parametrize("content", [b"", b"unfinished user edits", b'{"custom": "settings"}\n'])
def test_existing_configuration_is_never_replaced(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "energymanager.json"
    path.write_bytes(content)
    assert not create_configuration_if_missing(path)
    assert path.read_bytes() == content


def test_concurrent_startups_do_not_replace_each_others_configuration(tmp_path: Path) -> None:
    path = tmp_path / "new folder" / "energymanager.json"
    with ThreadPoolExecutor(max_workers=8) as workers:
        created = list(workers.map(create_configuration_if_missing, [path] * 8))
    assert created.count(True) == 1
    assert "control_enabled" not in json.loads(path.read_text(encoding="utf-8"))["policy"]


@pytest.mark.parametrize("mode", ["demo", "configured"])
def test_addon_startup_creates_selected_configuration_and_preserves_it_on_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], mode: str, database_dsn, demo_dsn
) -> None:
    configuration = tmp_path / "app config" / "energymanager.json"
    options = tmp_path / "options.json"
    options.write_text(
        json.dumps({"postgres_dsn": database_dsn, "demo_postgres_dsn": demo_dsn, "mode": mode, "configuration_file": str(configuration), "planning_budget_seconds": 10}),
        encoding="utf-8",
    )

    def addon_path(value: str | Path) -> Path:
        # Supply Supervisor's options file locally; all configuration writes use the real filesystem.
        return options if str(value) == "/data/options.json" else Path(value)

    async def run_local_server(app, host, port, switch, controller):
        controller.start = controller.close = AsyncMock()
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/state")
            assert response.status == 200
            state = await response.json()
            assert state["demo"] is (mode == "demo")
            assert not state["control_enabled"]

    monkeypatch.setattr(entrypoint, "Path", addon_path)
    monkeypatch.setattr(entrypoint, "listen", run_local_server)
    monkeypatch.setattr(sys, "argv", ["energymanager", "--addon", "--data", str(tmp_path / "state")])
    entrypoint.main()
    assert f"Created starter configuration at {configuration}" in capsys.readouterr().out
    assert "postgres_dsn" not in configuration.read_text(encoding="utf-8")
    data = json.loads(configuration.read_text(encoding="utf-8"))
    data["policy"]["daily_soc_percent"] = 61
    data["_description"] = "User settings: réserve"
    configuration.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    original = configuration.read_bytes()
    entrypoint.main()
    assert "Created starter configuration" not in capsys.readouterr().out
    assert configuration.read_bytes() == original


@pytest.mark.parametrize("mode, configured_budget, expected", [
    ("configured", 600, 600), ("configured", None, 60), ("demo", 600, 180),
])
def test_addon_budget_uses_active_mode(tmp_path, monkeypatch, mode, configured_budget, expected, database_dsn, demo_dsn):
    options = tmp_path / "options.json"
    configuration = tmp_path / "energymanager.json"
    create_configuration_if_missing(configuration)
    document = json.loads(configuration.read_text(encoding="utf-8"))
    if configured_budget is None:
        del document["policy"]["planning_budget_seconds"]
    else:
        document["policy"]["planning_budget_seconds"] = configured_budget
    configuration.write_text(json.dumps(document), encoding="utf-8")
    options.write_text(json.dumps({"postgres_dsn": database_dsn, "demo_postgres_dsn": demo_dsn, "mode": mode, "configuration_file": str(configuration),
                                   "planning_budget_seconds": 180}), encoding="utf-8")
    monkeypatch.setattr(entrypoint, "Path", lambda value: options if str(value) == "/data/options.json" else Path(value))
    monkeypatch.setattr(sys, "argv", ["energymanager", "--addon", "--data", str(tmp_path / "state")])

    def inspect_application(app, **_kwargs):
        try:
            assert app.demo == (mode == "demo") and not app.configuration_error
            assert app.policy.planning_budget_seconds == expected
            assert app.request_plan("synthetic_precedence")["planning_activity"]["budget_seconds"] == expected
            assert app.state()["planning_activity"]["budget_seconds"] == expected
        finally:
            app.store.close()

    monkeypatch.setattr(entrypoint, "create_web", inspect_application)
    monkeypatch.setattr(entrypoint, "listen", AsyncMock())
    entrypoint.main()


def test_cli_creates_configuration_without_supervisor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, database_dsn) -> None:
    monkeypatch.setenv("ENERGYMANAGER_POSTGRES_DSN", database_dsn)
    path = tmp_path / "standalone" / "energymanager.json"

    async def run_local_server(app, host, port, switch, controller):
        controller.start = controller.close = AsyncMock()
        async with TestClient(TestServer(app)) as client:
            response = await client.get("/api/state")
            assert response.status == 200
            state = await response.json()
            assert not state["demo"]
            assert not state["control_enabled"]
            assert path.is_file()

    monkeypatch.setattr(entrypoint, "listen", run_local_server)
    monkeypatch.setattr(
        sys, "argv", ["energymanager", "--config", str(path), "--data", str(tmp_path / "state")]
    )
    entrypoint.main()
    assert "control_enabled" not in json.loads(path.read_text(encoding="utf-8"))["policy"]


def test_configuration_creation_error_is_reported_before_service_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parent = tmp_path / "not a directory"
    parent.write_text("keep this", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["energymanager", "--config", str(parent / "energymanager.json")])
    with pytest.raises(SystemExit) as error:
        entrypoint.main()
    assert error.value.code == 2
    assert "Cannot create configuration at" in capsys.readouterr().err
    assert parent.read_text(encoding="utf-8") == "keep this"

@pytest.mark.parametrize(
    ("addon", "option", "environment", "expected"),
    [
        (True, "host=ha.invalid", "host=env.invalid", "host=ha.invalid"),
        (True, "", "host=env.invalid", "host=env.invalid"),
        (True, None, None, None),
        (False, "host=ha.invalid", "host=env.invalid", "host=env.invalid"),
        (False, None, "", None),
    ],
)
def test_postgres_connection_settings(tmp_path, monkeypatch, addon, option, environment, expected):

    options = tmp_path / "options.json"
    configuration = tmp_path / "energymanager.json"
    options.write_text(json.dumps({"configuration_file": str(configuration), "postgres_dsn": option}), encoding="utf-8")
    monkeypatch.setattr(entrypoint, "Path", lambda value: options if str(value) == "/data/options.json" else Path(value))
    if environment is None:
        monkeypatch.delenv("ENERGYMANAGER_POSTGRES_DSN", raising=False)
    else:
        monkeypatch.setenv("ENERGYMANAGER_POSTGRES_DSN", environment)
    if expected:
        assert entrypoint.connection_string(addon=addon, demo=False) == expected
    else:
        with pytest.raises(StorageUnavailable):
            entrypoint.connection_string(addon=addon, demo=False)
    with pytest.raises(StorageUnavailable):
        entrypoint.connection_string(addon=addon, demo=True)


@pytest.mark.parametrize("mode", ["malformed", "unreachable", "whitespace", "missing"])
def test_addon_postgres_failure_is_redacted_and_opens_diagnostics(tmp_path, monkeypatch, capsys, mode):
    import socket

    secret = "synthetic-not-a-real-password"
    with socket.socket() as endpoint:
        endpoint.bind(("127.0.0.1", 0))
        port = endpoint.getsockname()[1]
        options = tmp_path / "options.json"
        dsn = {
            "malformed": f"password={secret} INVALID",
            "unreachable": f"host=127.0.0.1 port={port} dbname=synthetic password={secret}",
            "whitespace": "   ",
            "missing": None,
        }[mode]
        options.write_text(
            json.dumps({"mode": "configured", "postgres_dsn": dsn, "configuration_file": str(tmp_path / "energymanager.json")}),
            encoding="utf-8",
        )
        monkeypatch.setattr(entrypoint, "Path", lambda value: options if str(value) == "/data/options.json" else Path(value))
        data = tmp_path / "state"
        monkeypatch.setattr(sys, "argv", ["energymanager", "--addon", "--data", str(data)])
        async def verify(app, host, port, switch):
            async with TestClient(TestServer(app)) as client:
                status = await (await client.get("/api/database")).json()
                assert not status["available"] and not status["control_enabled"]
                assert secret not in json.dumps(status)
                assert (await client.get("/")).status == 200
                assert (await client.get("/api/settings")).status == 200
                settings = await (await client.get("/api/settings")).json()
                assert secret not in json.dumps(settings)
                assert (await client.get("/api/dashboard")).status == 200
                assert (await client.get("/api/settings/entities")).status == 503
                assert (await client.get("/api/state")).status == 503
                assert (await client.get("/api/decisions")).status == 503
                assert (await client.get("/", headers={"Host": "outside.invalid"})).status == 403
                assert (await client.post("/api/database/retry", json={})).status == 403
                headers = {"X-EnergyManager": "1"}
                for action in ("control", "ev/control", "replan", "goals", "ev/calendar", "diagnostics/coverage"):
                    result = await client.post("/api/" + action, json={"enabled": True}, headers=headers)
                    assert result.status == 503
                assert not switch.is_set()

        monkeypatch.setattr(entrypoint, "listen", verify)
        monkeypatch.setattr(entrypoint, "configured_application", lambda *a, **k: pytest.fail("controller started"))
        entrypoint.main()
    captured = capsys.readouterr()
    assert "Diagnostic mode" in captured.out
    assert secret not in captured.out + captured.err
    assert list(data.iterdir()) == [data / "hardware-off"]
