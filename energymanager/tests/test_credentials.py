"""Only synthetic credentials, temporary directories and disposable loopback PostgreSQL."""
import asyncio
import json
import shutil
from contextlib import closing

import pytest
from aiohttp.test_utils import TestClient, TestServer

from energymanager.calendar_oauth import CalendarOAuth
from energymanager.credentials import Credentials
from energymanager.recovery_web import recovery_web
from energymanager.service import Application
from energymanager.settings import ConfigurationFile
from energymanager.store import Store
from test_settings import configuration_file


def test_migrate_restart_and_restore(tmp_path, database_dsn):
    directory = tmp_path / "data"
    path = configuration_file(tmp_path).path
    path.write_text(json.dumps({**json.loads(path.read_bytes()), "maps": {"api_key": "FAKE_MAPS"}}))
    oauth = {"refresh_token": "FAKE_REFRESH", "client_secret": "FAKE_SECRET", "access_token": "FAKE_BEARER",
             "pending": {"verifier": "FAKE_VERIFIER"}}
    with closing(Store(database_dsn, directory)) as old:
        old.put("calendar_oauth_private", oauth)
        old.put("trip_calendar_v1", {"calendar": "synthetic", "drives": {}, "channel": {
            "id": "test", "token": "FAKE_PUSH", "resourceId": "calendar"},
            "retired_channels": {"old": {"token": "FAKE_RETIRED", "resourceId": "old"}}})
    credentials = Credentials(directory)
    editor = ConfigurationFile(path, credentials=credentials)
    assert editor.routing_settings()["api_key"] == "FAKE_MAPS"
    assert b"FAKE" not in path.read_bytes() and "FAKE" not in json.dumps(editor.read())
    with closing(Store(database_dsn, directory, credentials=credentials)) as store:
        assert store.get("calendar_oauth_private") is None
        owner = Application(store).trips
        assert owner.webhook({"X-Goog-Channel-ID": "test", "X-Goog-Resource-ID": "calendar",
                              "X-Goog-Channel-Token": "FAKE_PUSH"})
        owner.save()
        client = CalendarOAuth(store, None)
        assert client.data == oauth
        client.data["access_token"] = "FAKE_NEW"
        client.save()
        assert "FAKE" not in repr(store.connection.execute("SELECT value FROM state").fetchall())
    key = credentials.recovery_key()
    assert Credentials(directory).recovery_key() == key
    credentials.acknowledge(key)
    assert not Credentials(directory).pending
    with pytest.raises(ValueError):
        credentials.recovery_key()
    assert b"FAKE" not in credentials.path.read_bytes()
    restored = tmp_path / "restore"
    restored.mkdir()
    shutil.copy(credentials.path, restored)
    locked = Credentials(restored)
    assert locked.locked
    with pytest.raises(ValueError):
        locked.recover("wrong")
    assert locked.locked
    locked.recover(key)
    assert ConfigurationFile(path, credentials=Credentials(restored)).routing_settings()["api_key"] == "FAKE_MAPS"
    with closing(Store(database_dsn, restored)) as store:
        assert CalendarOAuth(store, None).data["access_token"] == "FAKE_NEW"
        assert not store.credentials.pending


def test_failed_migration_retains_source(tmp_path, database_dsn, monkeypatch):
    with closing(Store(database_dsn, tmp_path)) as store:
        store.put("calendar_oauth_private", {"refresh_token": "FAKE_OLD"})
    vault = Credentials(tmp_path)

    def fail(*args):
        raise OSError("synthetic write failure")

    monkeypatch.setattr(vault, "put", fail)
    with pytest.raises(OSError):
        Store(database_dsn, tmp_path, credentials=vault)
    with closing(Store(database_dsn, tmp_path)) as store:
        assert CalendarOAuth(store, None).data["refresh_token"] == "FAKE_OLD"


async def test_protected_recovery_and_confirmed_fallback(tmp_path):
    vault = Credentials(tmp_path)
    editor = ConfigurationFile(configuration_file(tmp_path).path, credentials=vault)
    headers = {"X-EnergyManager": "1"}
    url = "/api/settings/credentials"
    async with TestClient(TestServer(recovery_web(editor, "synthetic", asyncio.Event()))) as client:
        assert (await client.post(url, json={"action": "show"})).status == 403
        response = await client.post(url, json={"action": "show"}, headers=headers)
        assert response.headers["Cache-Control"] == "no-store"
        key = (await response.json())["key"]
        assert key not in await (await client.get("/api/settings")).text()
        assert (await client.post(url, json={"action": "acknowledge", "key": key}, headers=headers)).status == 200
        assert (await client.post(url, json={"action": "show"}, headers=headers)).status == 400
    blob = vault.path.read_bytes()
    vault.path.write_bytes(blob[:-1] + bytes([blob[-1] ^ 1]))
    locked = Credentials(tmp_path)
    retry = asyncio.Event()
    editor = ConfigurationFile(editor.path, credentials=locked)
    async with TestClient(TestServer(recovery_web(editor, "synthetic", retry))) as client:
        for body in ({"action": "recover", "key": key}, {"action": "reset"}):
            assert (await client.post(url, json=body, headers=headers)).status == 400
            assert not retry.is_set() and locked.locked
        assert (await client.post(url, json={"action": "reset", "discard": True}, headers=headers)).status == 200
        assert retry.is_set() and locked.pending and locked.recovery_key() != key
        assert not Credentials(tmp_path).locked
