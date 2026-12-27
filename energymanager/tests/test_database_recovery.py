"""Synthetic PostgreSQL failures against real HTTP listeners and a loopback HA double."""

import asyncio
from contextlib import closing, suppress
from dataclasses import replace
from datetime import UTC, datetime

import aiohttp
from aiohttp import web
from aiohttp.test_utils import unused_port
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
import pytest

from energymanager import __main__ as entrypoint
from energymanager.service import Application
from energymanager.store import StorageUnavailable, Store
import test_hardware_settings

installation = test_hardware_settings.installation


def test_demo_cannot_migrate_or_read_configured_database(tmp_path, database_dsn, demo_dsn):
    for dsn, demo in ((database_dsn, True), (demo_dsn, False)):
        with pytest.raises(StorageUnavailable, match="separate"):
            Store(dsn, tmp_path, demo=demo)
    with closing(Store(database_dsn, tmp_path)) as configured:
        configured.put("hardware_control_enabled", True)
        configured.put("private", "synthetic household")
        with closing(Store(demo_dsn, tmp_path / "demo", demo=True)) as demo:
            assert demo.get("private") is None
            assert not demo.get("hardware_control_enabled")
            demo.put("private", "synthetic demo")
            assert configured.get("private") == "synthetic household"
            assert configured.get("hardware_control_enabled") is True


def test_saved_on_in_read_only_database_cannot_start(tmp_path, postgres, database_dsn):
    with closing(Store(database_dsn, tmp_path)) as configured:
        configured.put("hardware_control_enabled", True)
    database = sql.Identifier(conninfo_to_dict(database_dsn)["dbname"])
    with psycopg.connect(postgres, autocommit=True) as admin:
        admin.execute(sql.SQL("ALTER DATABASE {} SET default_transaction_read_only = on").format(database))
    with pytest.raises(StorageUnavailable, match="read-only"):
        Store(database_dsn, tmp_path)


@pytest.mark.parametrize("ev_enabled,outage", [(True, False), (False, False), (True, True)])
async def test_loss_retry_and_manual_resumption(installation, monkeypatch, postgres, ev_enabled, outage):
    app, editor, _, _, calls = installation
    directory = app.store.directory
    directory.mkdir()
    dsn = app.store._dsn
    app.store.put_states({"hardware_control_enabled": True, "ev_control_enabled": ev_enabled})
    monkeypatch.setenv("ENERGYMANAGER_POSTGRES_DSN", dsn)
    started = []
    ready = asyncio.Queue()
    start_listener = web.TCPSite.start

    async def observe_listener(site):
        await start_listener(site)
        ready.put_nowait(None)

    async def fake_inputs(controller):
        # Exercise the actual persisted hardware startup guard without launching the solver or providers.
        await controller.ha.__aenter__()
        controller.observation = replace(controller.observation, at=datetime.now(UTC), quality="measured")
        controller.hardware.start()
        await asyncio.sleep(0)
        await asyncio.gather(*controller.protective_tasks)
        started.append(controller)

    monkeypatch.setattr(web.TCPSite, "start", observe_listener)
    monkeypatch.setattr(Application, "start", fake_inputs)
    port = unused_port()
    base = f"http://127.0.0.1:{port}"
    headers = {"X-EnergyManager": "1"}

    async def listening(task):
        arrived = asyncio.create_task(ready.get())
        done, _ = await asyncio.wait((arrived, task), timeout=10, return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            await task
        assert arrived in done, "listener did not start"

    def launch():
        return asyncio.create_task(entrypoint.serve("127.0.0.1", port, directory, editor.path, addon=False,
                                                    demo=False, policy=app.policy, snapshot=app.snapshot))

    async with aiohttp.ClientSession(base, headers=headers, connector=aiohttp.TCPConnector(force_close=True)) as client:
        service = launch()
        try:
            await listening(service)
            controller = started[-1]
            assert controller.actuator.enabled  # Normal restart still uses prior consent.
            assert (await (await client.get("/api/database")).json())["available"]
            calls.clear()
            monkeypatch.delenv("ENERGYMANAGER_POSTGRES_DSN")
            if outage:
                # The idle writer has to detect loss with no HTTP requests or provider input.
                database = conninfo_to_dict(dsn)["dbname"]
                with psycopg.connect(postgres, autocommit=True) as admin:
                    admin.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(sql.Identifier(database)))
                    try:
                        admin.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=%s",
                                      (database,))
                        await listening(service)
                    finally:
                        admin.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS true").format(sql.Identifier(database)))
            else:
                with pytest.raises(StorageUnavailable):
                    controller.store.connection.execute("SELECT pg_terminate_backend(pg_backend_pid())")
                await listening(service)
            assert not controller.actuator.enabled
            assert {c["entity_id"] for c in calls} == (
                {"number.ess_setpoint", "select.force"} if ev_enabled else {"number.ess_setpoint"})
            assert all(c.get("option") == "1" or c.get("value") == 0 for c in calls)
            assert (directory / "hardware-off").exists()
            assert (await client.get("/api/state")).status == 503
            assert (await client.post("/api/control", json={"enabled": True})).status == 503
            assert (await client.post("/api/database/retry", json={})).status == 202
            await listening(service)
            status = await (await client.get("/api/database")).json()
            assert not status["available"] and not status["control_enabled"]
            assert len(started) == 1
            document = await (await client.get("/api/settings")).json()
            change = {"revision": document["revision"], "values": {"policy.daily_soc_percent": 61}}
            assert (await client.post("/api/settings", json=change)).status == 200
            assert (await client.post("/api/settings", json=change)).status == 409
            calls.clear()
            monkeypatch.setenv("ENERGYMANAGER_POSTGRES_DSN", dsn)
            if ev_enabled:
                assert (await client.post("/api/database/retry", json={})).status == 202
            else:
                # The supervisor may restart the add-on while the database is down.
                service.cancel()
                with suppress(asyncio.CancelledError):
                    await service
                service = launch()
            await listening(service)
            recovered = started[-1]
            assert len(started) == 2 and not calls
            assert recovered.policy.daily_soc_percent == 61
            assert not recovered.hardware.requested and not recovered.actuator.enabled
            assert recovered.hardware.ev_requested is ev_enabled
            if outage:
                with closing(Store(dsn, directory)) as probe:
                    assert probe.get("hardware_control_enabled") is False
            else:
                assert app.store.get("hardware_control_enabled") is False
            assert not (directory / "hardware-off").exists()
            assert not (await (await client.get("/api/state")).json())["control_enabled"]
            response = await client.post("/api/control", json={"enabled": True})
            assert response.status == 200, await response.text()
            assert recovered.actuator.enabled and recovered.store.get("hardware_control_enabled") is True
            assert recovered.actuator.ev_enabled is ev_enabled
        finally:
            service.cancel()
            with suppress(asyncio.CancelledError):
                await service
