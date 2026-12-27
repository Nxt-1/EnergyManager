"""Synthetic delivery across all alert owners. No installation, real phone or provider access."""

import ast
import asyncio
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import energymanager
from energymanager import notifications
from energymanager.notifications import NotificationTarget
from energymanager.service import Application
from pg_fixture import archived, open_store
from test_ev_feedback import missing
from test_ev_progress import update
from test_first_slice import tiny
from test_planning_attention import FakePhone


def test_only_the_queue_contacts_ha_notify():
    sends = []
    for path in Path(energymanager.__file__).parent.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "/services/notify" not in source, path
        if "notify" not in source:
            continue
        for node in ast.walk(ast.parse(source)):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "service" and node.args
                    and isinstance(node.args[0], ast.Constant) and node.args[0].value == "notify"):
                sends.append(path.name)
    assert sends == ["notifications.py"]


def configured(store, phone):
    app = Application(store, snapshot=tiny(), demo=False)
    app.now = lambda: app.observation.at
    app.notifications.client = phone
    app.notifications.target = NotificationTarget("notify.synthetic_phone", "action")
    return app


async def reject_twice(app):
    for attempt in ("first", "retry"):
        await app.reject_plan({"id": attempt}, ["SYNTHETIC rejection"])


async def test_worker_retries_a_planning_alert_without_another_plan_or_blocking_control(tmp_path, monkeypatch):
    attempted, release, sent = asyncio.Event(), asyncio.Event(), asyncio.Event()

    class Phone:
        async def service(self, domain, action, data):
            if not attempted.is_set():
                attempted.set()
                await release.wait()
                raise RuntimeError("SYNTHETIC offline")
            sent.set()

    monkeypatch.setattr(notifications, "RETRY_SECONDS", .02)
    store = open_store(tmp_path / "synthetic")
    app = configured(store, Phone())
    worker = asyncio.create_task(app.notifications.run(app))
    try:
        await asyncio.wait_for(reject_twice(app), 1)
        await asyncio.wait_for(attempted.wait(), 1)
        app.requested.clear()
        assert len(app.notifications.pending) == 1
        assert not app.ev_valid and app.control_task is None
        release.set()
        await asyncio.wait_for(sent.wait(), 1)
        assert not app.notifications.pending and not app.requested.is_set()
        issue = store.get("planning_issue")
        assert issue["attempts"] == 2 and issue["notification"] == "delivered"
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        store.close()


async def test_only_recoveries_survive_phone_downtime_and_restart(tmp_path):
    path = tmp_path / "synthetic"
    phone = FakePhone()
    phone.fail = True
    store = open_store(path)
    app = configured(store, phone)
    at = app.now()
    app.connection_notice(False, at)
    update(app.ev_progress, 0, 100)
    missing(app.ev_progress, 5, 100.1)
    await reject_twice(app)
    await app.notifications.send_pending(app)
    assert {v["kind"] for v in app.notifications.pending.values()} == {
        "ha_connection_lost", "ev_feedback", "planning_rejected"}
    store.close()

    store = open_store(path)
    app = configured(store, phone)
    assert app.ha_lost_at == at.isoformat()
    app.ha = SimpleNamespace(subscription=SimpleNamespace(disconnected=False))
    await app.notifications.send_pending(app)
    lost_attempts = [e for e in archived(store).events() if e["kind"] == "notification_failed"
                     and e["body"]["key"].startswith("ha-connection:")]
    assert len(lost_attempts) == 1
    app.connection_notice(True, at + timedelta(seconds=18))
    update(app.ev_progress, 10, 100.2, soc=7)
    app.resolve_planning_issue("synthetic-success")
    store.close()

    store = open_store(path)
    app = configured(store, phone)
    assert app.ha_lost_at is None and not store.get("planning_issue")
    phone.fail = False
    await app.notifications.send_pending(app)
    await app.notifications.send_pending(app)
    messages = [data["message"] for _, _, data in phone.calls]
    assert len(messages) == 3 and not app.notifications.pending
    assert any("restored" in text and "18 s" in text for text in messages)
    assert any("EV readings restored" in text for text in messages)
    assert any("Planning recovered" in text for text in messages)
    assert all("Open Diagnostics" not in text and "Check" not in text for text in messages)
    store.close()


@pytest.mark.parametrize("succeeds", [True, False])
async def test_late_ha_result_does_not_replace_recovery_or_reopen_issue(tmp_path, succeeds):
    entered, finish = asyncio.Event(), asyncio.Event()
    calls = []

    class Phone:
        async def service(self, domain, action, data):
            calls.append(data["message"])
            if not entered.is_set():
                entered.set()
                await finish.wait()
                if not succeeds:
                    raise RuntimeError("SYNTHETIC failure")

    store = open_store(tmp_path / "synthetic")
    app = configured(store, Phone())
    await reject_twice(app)
    delivery = asyncio.create_task(app.notifications.send_pending(app))
    await asyncio.wait_for(entered.wait(), 1)
    app.resolve_planning_issue("synthetic-success")
    finish.set()
    await delivery
    assert not store.get("planning_issue") and len(app.notifications.pending) == 1
    await app.notifications.send_pending(app)
    assert len(calls) == 2 and "recovered" in calls[-1]
    assert not app.notifications.pending and not store.get("planning_issue")
    store.close()


async def test_no_stale_approval_or_conflict_after_expiry_or_new_plan(tmp_path):
    store = open_store(tmp_path / "synthetic")
    phone = FakePhone()
    app = configured(store, phone)
    end = app.snapshot.intervals[-1].end
    offer = dict(id="synthetic", members=["ev"], state="review", limit_kw=4.5, expiry=end.isoformat())
    await app.publish_choices(app.snapshot, {"id": "test", "proposal": offer})
    assert next(iter(app.notifications.pending)).startswith("decision:")
    app.now = lambda: end
    await app.notifications.send_pending(app)
    assert not phone.calls and not app.notifications.pending
    app.now = lambda: app.observation.at
    await app.publish_choices(app.snapshot, {"id": "test", "status": "conflict"})
    assert next(iter(app.notifications.pending)).startswith("conflict:")
    phone.fail = True
    await app.notifications.send_pending(app)
    assert len(app.notifications.pending) == 1
    await app.publish_choices(app.snapshot, {"id": "replacement"})
    phone.fail = False
    await app.notifications.send_pending(app)
    assert not phone.calls and not app.notifications.pending
    assert not store.get("v6.answer")
    store.close()


async def test_calendar_alerts_use_current_issue_and_shared_receipts(tmp_path):
    store = open_store(tmp_path / "synthetic")
    phone = FakePhone()
    app = configured(store, phone)
    calendar = app.trips
    calendar.sync = SimpleNamespace(status="reauthorization_required", state={"blocked": {}})
    calendar.data["resolved"]["test-drive"] = {"warning": True}
    calendar.trips.notice("test-drive", 1, "duration")
    calendar.trips.notice("test-match", 1, "match_changed")
    calendar.trips.notice("calendar", 1, "reauthorization")
    calendar.queue_notices()
    assert len(app.notifications.pending) == 3
    assert all(key.startswith("drive:") for key in app.notifications.pending)
    assert not phone.calls
    phone.fail = True
    await app.notifications.send_pending(app)
    assert len(app.notifications.pending) == 3
    calendar.sync.status = "ok"
    calendar.data["resolved"]["test-drive"].clear()
    phone.fail = False
    await app.notifications.send_pending(app)
    assert not app.notifications.pending
    assert len(phone.calls) == 1 and "referee" in phone.calls[0][2]["message"]
    assert store.get("ev_trips_v1")["notices"]["test-match:1:match_changed"]["delivered"]
    calendar.queue_notices()
    assert not app.notifications.pending
    store.close()


async def test_upgrade_transfers_unsent_peak_and_feedback_once(tmp_path):
    store = open_store(tmp_path / "synthetic")
    phone = FakePhone()
    store.put("measured_peak", {"month": "2026-10", "peak_kw": 4.1, "at": tiny().observation.at.isoformat(),
                                "pending": {"measured-peak:old": {"kind": "measured_peak", "message": "old peak"}}})
    store.put("ev_feedback", {"incident": {"id": "old", "cause": "vehicle_unavailable"},
                              "notices": {"ev-feedback:old": {"kind": "ev_feedback", "message": "old feedback"}}})
    app = configured(store, phone)
    assert "pending" not in store.get("measured_peak") and "notices" not in store.get("ev_feedback")
    assert len(app.notifications.pending) == 2
    for _ in range(2):
        app = configured(store, phone)
        await app.notifications.send_pending(app)
    assert sorted(data["message"] for _, _, data in phone.calls) == ["old feedback", "old peak"]
    assert store.get("measured_peak")["peak_kw"] == 4.1
    store.close()


async def test_redirect_is_not_a_notification_receipt(tmp_path):
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from energymanager.adapters import HomeAssistantAdapter

    async def redirect(request):
        return web.Response(status=302, headers={"Location": "/unexpected"})

    fake = web.Application()
    fake.router.add_post("/services/notify/synthetic_phone", redirect)
    store = open_store(tmp_path / "synthetic")
    async with TestServer(fake, host="127.0.0.1") as server:
        ha = HomeAssistantAdapter(str(server.make_url("")), {})
        await ha.__aenter__()
        try:
            app = configured(store, ha)
            await reject_twice(app)
            await app.notifications.send_pending(app)
            assert not store.get("notices") and len(app.notifications.pending) == 1
            assert store.get("planning_issue")["notification"] == "retrying"
            failure = next(row["body"]["error"] for row in archived(store).events() if row["kind"] == "notification_failed")
            assert "Phone alert" in failure and "HTTP 302" in failure and "unconfirmed" in failure
            assert "unexpected" not in failure
        finally:
            await ha.__aexit__()
    store.close()
