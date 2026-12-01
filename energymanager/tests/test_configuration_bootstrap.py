import asyncio
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from energymanager import __main__ as entrypoint
from energymanager.configuration import configured_application, create_configuration_if_missing
from energymanager.control import GuardedActuator
from energymanager.store import Store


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
    store = Store(tmp_path / "state.sqlite")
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], mode: str
) -> None:
    configuration = tmp_path / "app config" / "energymanager.json"
    options = tmp_path / "options.json"
    options.write_text(
        json.dumps({"mode": mode, "configuration_file": str(configuration), "planning_budget_seconds": 10}),
        encoding="utf-8",
    )

    def addon_path(value: str | Path) -> Path:
        # Supply Supervisor's options file locally; all configuration writes use the real filesystem.
        return options if str(value) == "/data/options.json" else Path(value)

    def run_local_server(app: web.Application, **kwargs: Any) -> None:
        async def verify_state() -> None:
            async with TestClient(TestServer(app)) as client:
                response = await client.get("/api/state")
                assert response.status == 200
                state = await response.json()
                assert state["demo"] is (mode == "demo")
                assert not state["control_enabled"]

        asyncio.run(verify_state())

    monkeypatch.setattr(entrypoint, "Path", addon_path)
    monkeypatch.setattr(entrypoint.web, "run_app", run_local_server)
    monkeypatch.setattr(sys, "argv", ["energymanager", "--addon", "--data", str(tmp_path / "state.sqlite")])
    entrypoint.main()
    assert f"Created starter configuration at {configuration}" in capsys.readouterr().out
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
def test_addon_budget_uses_active_mode(tmp_path, monkeypatch, mode, configured_budget, expected):
    options = tmp_path / "options.json"
    configuration = tmp_path / "energymanager.json"
    create_configuration_if_missing(configuration)
    document = json.loads(configuration.read_text(encoding="utf-8"))
    if configured_budget is None:
        del document["policy"]["planning_budget_seconds"]
    else:
        document["policy"]["planning_budget_seconds"] = configured_budget
    configuration.write_text(json.dumps(document), encoding="utf-8")
    options.write_text(json.dumps({"mode": mode, "configuration_file": str(configuration),
                                   "planning_budget_seconds": 180}), encoding="utf-8")
    monkeypatch.setattr(entrypoint, "Path", lambda value: options if str(value) == "/data/options.json" else Path(value))
    monkeypatch.setattr(sys, "argv", ["energymanager", "--addon", "--data", str(tmp_path / "state.sqlite")])

    def inspect_application(app, **_kwargs):
        try:
            assert app.demo == (mode == "demo") and not app.configuration_error
            assert app.policy.planning_budget_seconds == expected
            assert app.request_plan("synthetic_precedence")["planning_activity"]["budget_seconds"] == expected
            assert app.state()["planning_activity"]["budget_seconds"] == expected
        finally:
            app.store.close()

    monkeypatch.setattr(entrypoint, "create_web", inspect_application)
    monkeypatch.setattr(entrypoint.web, "run_app", lambda *_args, **_kwargs: None)
    entrypoint.main()


def test_cli_creates_configuration_without_supervisor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "standalone" / "energymanager.json"

    def run_local_server(app: web.Application, **kwargs: Any) -> None:
        async def verify_state() -> None:
            async with TestClient(TestServer(app)) as client:
                response = await client.get("/api/state")
                assert response.status == 200
                state = await response.json()
                assert not state["demo"]
                assert not state["control_enabled"]
                assert path.is_file()

        asyncio.run(verify_state())

    monkeypatch.setattr(entrypoint.web, "run_app", run_local_server)
    monkeypatch.setattr(
        sys, "argv", ["energymanager", "--config", str(path), "--data", str(tmp_path / "state.sqlite")]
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
def test_postgres_backend_selection(tmp_path, monkeypatch, addon, option, environment, expected):
    from energymanager import postgres

    options = tmp_path / "options.json"
    configuration = tmp_path / "energymanager.json"
    options.write_text(json.dumps({"configuration_file": str(configuration), "postgres_dsn": option}), encoding="utf-8")
    monkeypatch.setattr(entrypoint, "Path", lambda value: options if str(value) == "/data/options.json" else Path(value))
    if environment is None:
        monkeypatch.delenv("ENERGYMANAGER_POSTGRES_DSN", raising=False)
    else:
        monkeypatch.setenv("ENERGYMANAGER_POSTGRES_DSN", environment)
    data = tmp_path / "state.sqlite"
    argv = ["energymanager", "--data", str(data)]
    if addon:
        argv.append("--addon")
    monkeypatch.setattr(sys, "argv", argv)
    selected = []
    monkeypatch.setattr(postgres, "PostgresStore", lambda dsn, path: selected.append((dsn, path)))
    monkeypatch.setattr(entrypoint, "Store", lambda path: selected.append((None, path)))
    monkeypatch.setattr(entrypoint, "Application", lambda *args, **kwargs: None)
    monkeypatch.setattr(entrypoint, "create_web", lambda *args, **kwargs: None)
    monkeypatch.setattr(entrypoint.web, "run_app", lambda *args, **kwargs: None)

    entrypoint.main()

    assert selected == [(expected, data)]
    assert "postgres_dsn" not in configuration.read_text(encoding="utf-8")


@pytest.mark.parametrize("mode", ["malformed", "unreachable", "whitespace"])
def test_addon_postgres_failure_is_redacted_and_never_opens_sqlite(tmp_path, monkeypatch, capsys, mode):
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
        }[mode]
        options.write_text(
            json.dumps({"postgres_dsn": dsn, "configuration_file": str(tmp_path / "energymanager.json")}),
            encoding="utf-8",
        )
        monkeypatch.setattr(entrypoint, "Path", lambda value: options if str(value) == "/data/options.json" else Path(value))
        data = tmp_path / "state.sqlite"
        monkeypatch.setattr(sys, "argv", ["energymanager", "--addon", "--data", str(data)])
        with pytest.raises(SystemExit) as failure:
            entrypoint.main()

    captured = capsys.readouterr()
    assert failure.value.code == 2
    assert "PostgreSQL" in captured.err
    assert secret not in captured.out + captured.err
    assert not data.exists()
