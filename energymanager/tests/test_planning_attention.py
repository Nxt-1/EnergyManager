"""Synthetic rejection recovery and phone notices; no installation endpoint is used."""

import asyncio
from dataclasses import replace

from energymanager.notifications import Notifications, NotificationTarget
from energymanager.service import Application
from energymanager.publication import admit
from pg_fixture import archived, open_store
from test_first_slice import tiny,week


class FakePhone:
    def __init__(self):
        self.calls = []
        self.fail = False

    async def service(self, domain, service, data):
        if self.fail:
            raise RuntimeError("SYNTHETIC phone unavailable")
        self.calls.append((domain, service, data))


async def test_rejected_plan_retries_once_then_escalates_without_inventing_permission(tmp_path):
    store = open_store(tmp_path / "synthetic")
    app = Application(store, snapshot=tiny())
    phone = FakePhone()
    app.notifications = Notifications(store, phone, NotificationTarget("notify.synthetic_phone", "action"))
    app.accepted = {"id": "previous-accepted"}
    app.ev_valid = True
    errors = ["Unapproved EV peak SYNTHETIC: 5532 W exceeds 5490 W allowance"]
    await app.reject_plan({"id": "candidate-one"}, errors)
    issue = app.state()["issues"][0]
    assert issue["state"] == "retrying" and app.requested.is_set()
    assert not phone.calls
    assert "first_at" in issue and issue["decision_id"] == "candidate-one"
    assert not issue.get("proposed_peak_kw")
    app.requested.clear()
    await app.reject_plan({"id": "candidate-two"}, errors)
    assert not app.requested.is_set()
    assert not phone.calls and len(app.notifications.pending) == 1
    await app.notifications.send_pending(app)
    issue = app.state()["issues"][0]
    assert issue["state"] == "attention_required" and issue["notification"] == "delivered"
    assert len(phone.calls) == 1
    notice = phone.calls[0][2]["message"]
    assert "after an automatic retry" in notice and "Open Diagnostics" in notice
    assert "Decisions needing attention" not in notice and "No higher peak" in notice
    app.revision += 1  # Ordinary measurement progress must not reset the retry budget.
    await app.reject_plan({"id": "candidate-three"}, ["Unapproved EV peak SYNTHETIC changed quarter"])
    await app.notifications.send_pending(app)
    assert len(phone.calls) == 1  # Changing solver IDs/quarters do not spam this incident.
    assert not app.requested.is_set()
    assert app.state()["issues"][0]["attempts"] == 3
    assert app.accepted["id"] == "previous-accepted" and app.ev_valid
    assert not store.get("issues", {})  # No fictional approval request.
    restarted = Application(store, snapshot=tiny())
    assert restarted.state()["issues"][0]["id"] == issue["id"]
    app.resolve_planning_issue("accepted-recovery")
    assert app.state()["issues"] == []
    assert any(e["kind"] == "planning_recovered" for e in archived(store).events())
    store.close()


async def test_failed_phone_delivery_remains_retryable_and_local_only_is_honest(tmp_path):
    store = open_store(tmp_path / "synthetic")
    app = Application(store, snapshot=tiny())
    phone = FakePhone()
    phone.fail = True
    app.notifications = Notifications(store, phone, NotificationTarget("notify.synthetic_phone", "action"))
    await app.planning_retry_failed("SYNTHETIC startup inputs unavailable")
    assert not app.state()["issues"]
    await app.reject_plan({"id": "first"}, ["SYNTHETIC validation failure"])
    await app.planning_retry_failed("SYNTHETIC retry inputs unavailable")
    await app.notifications.send_pending(app)
    assert app.state()["issues"][0]["notification"] == "retrying"
    phone.fail = False
    await app.notifications.send_pending(app)
    assert app.state()["issues"][0]["attempts"] == 2
    assert app.state()["issues"][0]["notification"] == "delivered"
    assert len(phone.calls) == 1
    app.resolve_planning_issue("recovered")
    app.notifications = Notifications(store)
    for identity in ("local-first", "local-retry"):
        await app.reject_plan({"id": identity}, ["SYNTHETIC local-only failure"])
    await app.notifications.send_pending(app)
    assert app.state()["issues"][0]["notification"] == "local_only"
    store.close()


async def test_real_permission_proposals_get_materially_deduplicated_phone_notices(tmp_path):
    store = open_store(tmp_path / "synthetic")
    app = Application(store, snapshot=tiny())
    phone = FakePhone()
    app.notifications = Notifications(store, phone, NotificationTarget("notify.synthetic_phone", "action"))
    app.now=lambda: app.observation.at
    for limit in (6.1,6.1,6.4):
        offer = dict(id=str(limit), members=["ev", "appliance/run"], state="review", limit_kw=limit,
                     expiry=app.snapshot.intervals[-1].end.isoformat(), caps=[[app.now().isoformat(), 1.125]])
        await app.publish_choices(app.snapshot,dict(proposal=offer,id=str(limit)))
        await app.notifications.send_pending(app)
    assert len(phone.calls) == 2
    notice = phone.calls[0][2]["message"]
    assert "6100 W for EV and dishwasher" in notice and "4500 W" in notice
    assert "Open Diagnostics" in notice and "+00:00" not in notice and "appliance/run" not in notice
    store.close()


async def test_moving_meter_limits_review_to_one_follow_up(tmp_path, monkeypatch):
    s = tiny()
    store = open_store(tmp_path / "synthetic")
    app = Application(store, snapshot=s, policy=s.policy)
    app.now = lambda: app.observation.at
    app.build_snapshot = lambda: replace(s, observation=app.observation)
    attempts = []

    async def calculate(snapshot, request_id, deadline):
        attempts.append(request_id)
        assert len(attempts) <= 2
        app.observation = replace(snapshot.observation, quarter_import_kwh=len(attempts) * .001)
        offer = dict(id=request_id, members=["ev"], state="review", limit_kw=4.5,
                     expiry=s.intervals[-1].end.isoformat())
        return dict(id=request_id, request_id=request_id, valid=False, status="review", proposal=offer)

    async def recorded(*args):
        return True

    async def after_publication():
        assert not app.current_choices(app.now())
        assert app.visible_choices(app.now())[0]["state"] == "rechecking"
        if len(attempts) == 2:
            app.shutdown = True

    monkeypatch.setattr(app, "calculate_plan", calculate)
    monkeypatch.setattr(app, "record_decision", recorded)
    monkeypatch.setattr(app, "notify_permission_issues", after_publication)
    app.request_plan("periodic")
    await asyncio.wait_for(app.planning_loop(), 3)
    assert len(set(attempts)) == 2 and not app.requested.is_set()
    assert not store.get("v6.answer") and not app.accepted
    store.close()


async def test_publication_loop_recovers_once_and_clears_attention_without_phone_alert(tmp_path, monkeypatch):
    s=week(tiny(planning_budget_seconds=6))
    store = open_store(tmp_path / "synthetic")
    app = Application(store, snapshot=s, policy=s.policy)
    phone = FakePhone()
    app.notifications = Notifications(store, phone, NotificationTarget("notify.synthetic_phone", "action"))
    monkeypatch.setattr(app, "build_snapshot", lambda: s)
    monkeypatch.setattr(app, "now", lambda: s.observation.at)
    attempts = []

    async def calculate(snapshot, request_id, deadline):
        attempts.append(len(attempts))
        return await app.engine.calculate(snapshot,request_id,deadline,lambda _:None)

    def reconcile(snapshot, result, observation, at, **kwargs):
        if len(attempts) == 1:
            return result, ["SYNTHETIC current-input admission failure"]
        return admit(snapshot, result, observation, at, **kwargs)

    async def accepted():
        app.shutdown = True

    monkeypatch.setattr(app, "calculate_plan", calculate)
    monkeypatch.setattr("energymanager.service.admit", reconcile)
    monkeypatch.setattr(app, "notify_permission_issues", accepted)
    app.requested.set()
    await asyncio.wait_for(app.planning_loop(), 15)
    assert len(attempts) == 2 and app.status == "ready"
    assert app.accepted["request_id"] == app.planning_request_id
    assert store.get("planning_issue") is None
    assert not phone.calls
    assert {row["disposition"] for row in store.decisions()} >= {"accepted", "rejected"}
    store.close()
