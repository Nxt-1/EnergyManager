"""Synthetic vehicle values, counters and notices; no installation access."""

import asyncio
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from energymanager.domain import Goal
from energymanager.ev_progress import EVProgress, progress_warning
from energymanager.notifications import Notifications, NotificationTarget
from energymanager.service import Application
from energymanager.store import Store
from test_ev_progress import AT, C, P, meter, sample, update
from test_first_slice import tiny


def goal(seconds=7200, target=50, revision=1):
    return Goal("synthetic-goal", "SYNTHETIC next charge", AT + timedelta(seconds=seconds), target, revision=revision)


def missing(progress, seconds, total):
    return progress.update(replace(sample(seconds), ev_state_known=False), meter(seconds, total),
                           "sensor.synthetic_eto", C, P)


@pytest.mark.parametrize("crossing", [10, 1800, 7200])
def test_three_points_then_fifteen_minutes_survives_pauses_polls_and_restart(tmp_path, crossing):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    o = update(progress, crossing, 101.56)
    assert not o.ev_progress["feedback_incident"]
    threshold = o.ev_progress["feedback_threshold_at"]
    for t in (crossing + 100, crossing + 899):
        assert not update(progress, t, 101.56).ev_progress["feedback_incident"]
    store.close()
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    warned = update(progress, crossing + 900, 101.56)
    assert warned.ev_state_known and warned.ev_progress["usable"] and warned.ev_progress["uncertain"]
    assert warned.ev_kwh == pytest.approx(22.932 + 1.56 * C.ev_efficiency)
    assert not progress_warning(warned, warned.at, (goal(),))["paused"]
    assert warned.ev_progress["feedback_incident"]["cause"] == "stuck_soc"
    assert warned.ev_progress["feedback_threshold_at"] == threshold
    issue_id = warned.ev_progress["feedback_incident"]["id"]
    for t in (crossing + 901, crossing + 3600):
        assert update(progress, t, 101.56).ev_progress["feedback_incident"]["id"] == issue_id
    assert list(progress.feedback.notifications.pending) == ["ev-feedback:" + issue_id]
    store.close()


@pytest.mark.parametrize("soc,total", [(22.932, 100), (22.932, 100.52), (46.332, 110)])
def test_parked_small_topup_and_near_full_saturation_are_not_stuck_feedback(tmp_path, soc, total):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100, soc=soc)
    for t in (60, 960, 7200):
        o = update(progress, t, total, soc=soc)
        assert o.ev_state_known and not o.ev_progress["feedback_incident"]
    store.close()


@pytest.mark.parametrize("recovered_soc", [7.956, 30.0])
def test_changed_report_corrects_any_disagreement_and_resets_grace_without_convergence(tmp_path, recovered_soc):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    update(progress, 10, 101.56)
    # A delayed/rounded change just before grace expires is sufficient new evidence.
    o = update(progress, 909, 101.56, soc=recovered_soc)
    assert o.ev_state_known and o.ev_kwh == recovered_soc
    assert o.ev_observed_at is None
    assert o.ev_progress["feedback_threshold_at"] is None
    assert o.ev_progress["feedback_delivery_kwh"] == 0
    assert not update(progress, 1810, 101.56, soc=recovered_soc).ev_progress["feedback_incident"]
    store.close()


def test_counter_gaps_resets_and_source_changes_never_manufacture_threshold_energy(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    update(progress, 5, 101)
    update(progress, 10, None)
    o = update(progress, 15, 101.2)
    assert o.ev_progress["feedback_delivery_kwh"] == pytest.approx(1.08)
    o = update(progress, 20, 0)
    assert o.ev_progress["feedback_delivery_kwh"] == 0 and o.ev_progress["feedback_threshold_at"] is None
    o = update(progress, 25, 900, entity="sensor.synthetic_replacement")
    assert o.ev_progress["feedback_delivery_kwh"] == 0
    store.close()


def test_return_cannot_reset_delivery_grace_or_clear_a_stuck_soc_warning(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    threshold = update(progress, 10, 101.56).ev_progress["feedback_threshold_at"]
    update(progress, 50, 101.56, connected=False)
    assert update(progress, 909, 101.56).ev_state_known
    failed = update(progress, 910, 101.56)
    assert failed.ev_progress["feedback_threshold_at"] == threshold
    assert failed.ev_progress["feedback_incident"]["cause"] == "stuck_soc"
    update(progress, 915, 101.56, connected=False)
    back = update(progress, 920, 101.56)
    assert back.ev_state_known and back.ev_progress["uncertain"]
    assert "may have stopped" in progress_warning(back, back.at, ())["title"]
    assert update(progress, 925, 101.56, soc=18).ev_kwh == 18
    store.close()


def test_unavailable_vehicle_on_return_still_requires_feedback_recovery(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    update(progress, 5, 100, connected=False)
    invalid = progress.update(replace(sample(10), ev_state_known=False), meter(10, 100),
                              "sensor.synthetic_eto", C, P)
    assert not invalid.ev_state_known and invalid.ev_progress["reconciliation_required"]
    assert invalid.ev_progress["feedback_incident"]["cause"] == "vehicle_unavailable"
    assert not update(progress, 15, None).ev_state_known
    back = update(progress, 20, 100)
    assert back.ev_state_known and back.ev_kwh == sample().ev_kwh
    assert progress_warning(back, back.at, ()) is None
    assert update(progress, 25, 100, soc=20).ev_state_known
    store.close()


@pytest.mark.parametrize("restart", [False, True])
def test_same_value_after_outage_never_suspends_or_reanchors_measured_charging(tmp_path, restart):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    initial = .43 * C.ev_capacity_kwh
    update(progress, 0, 100, soc=initial)
    during = missing(progress, 5, 100.1)
    assert during.ev_state_known and during.ev_progress["usable"]
    warning = progress_warning(during, during.at, (goal(),), "sensor.synthetic_ford")
    assert warning["entity_id"] == "sensor.synthetic_ford" and not warning["paused"]
    assert "estimate" in warning["text"] and "paused" not in warning["text"]
    assert during.ev_kwh == pytest.approx(initial + .09)
    if restart:
        store.close()
        store = Store(tmp_path / "synthetic.sqlite")
        progress = EVProgress(store)
    back = update(progress, 10, 100.2, soc=initial)
    assert back.ev_state_known and back.ev_kwh == pytest.approx(initial + .18)
    assert back.ev_progress["baseline_revision"] == 0
    assert progress_warning(back, back.at, ()) is None
    assert [v["kind"] for v in progress.feedback.notifications.pending.values()] == ["ev_feedback_recovered"]
    assert update(progress, 15, 100.2, soc=initial).ev_kwh == back.ev_kwh
    store.close()


def test_stale_first_report_cannot_establish_stock_and_pre_trip_change_cannot_restore_it(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    assert not update(progress, 0, 100, vehicle_at=AT - timedelta(hours=1)).ev_state_known
    assert update(progress, 5, 100).ev_state_known
    update(progress, 10, 100, connected=False)
    assert not update(progress, 15, 100, soc=20, vehicle_at=AT).ev_state_known
    assert update(progress, 20, 100, soc=20).ev_kwh == 20
    store.close()


def test_stuck_warning_is_independent_of_meter_reset_and_missing_reports(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    update(progress, 5, 101.56)
    original = update(progress, 905, 101.56)
    for o in (missing(progress, 910, 101.60), update(progress, 915, 0.0), update(progress, 920, .01)):
        assert o.ev_state_known and o.ev_progress["feedback_incident"] == original.ev_progress["feedback_incident"]
        assert o.ev_progress["feedback_incident"]["cause"] == "stuck_soc"
    assert not update(progress, 925, .01, soc=24).ev_progress["feedback_incident"]
    store.close()


def test_no_vehicle_baseline_until_first_report_without_crediting_prior_energy(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    for t in (0, 60):
        unknown = missing(progress, t, 100 + t / 60)
        assert not unknown.ev_state_known and progress_warning(unknown, unknown.at, ())["paused"]
    back = update(progress, 65, 101.5)
    assert back.ev_state_known and back.ev_kwh == sample().ev_kwh
    assert back.ev_progress["credited_kwh"] == 0 and not back.ev_progress["feedback_incident"]
    assert update(progress, 70, 101.6).ev_kwh == pytest.approx(back.ev_kwh + .09)
    store.close()


def test_upgrade_discards_override_and_pending_notices_but_keeps_automatic_ledger(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    missing(progress, 5, 100.1)
    old = store.get("ev_feedback")
    old.update(manual={"enabled": True, "reference_kwh": 2}, automatic_reference_suspended=True,
               refresh={"id": "obsolete"}, counter={"source": "sensor.synthetic_eto", "kwh": 100.1})
    old["notices"] = {"ev-manual-refresh:obsolete": {"message": "Enter Manual SoC"}}
    store.put("ev_feedback", old)
    progress = EVProgress(store)
    restored = update(progress, 10, 100.2)
    assert restored.ev_state_known and restored.ev_kwh == pytest.approx(sample().ev_kwh + .18)
    assert "manual" not in restored.ev_progress
    assert not {"manual", "refresh", "automatic_reference_suspended"} & store.get("ev_feedback").keys()
    assert "notices" not in store.get("ev_feedback")
    assert not any("manual" in key for key in progress.feedback.notifications.pending)
    store.close()


async def test_feedback_alert_recovery_notifications_are_durable_and_deduplicated(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    update(progress, 5, 101.56)
    update(progress, 905, 101.56)
    calls = []
    class FakePhone:
        async def service(self, domain, service, data):
            calls.append((domain, service, data))
    app = Application(store, snapshot=tiny(), demo=False)
    app.notifications = Notifications(store, FakePhone(), NotificationTarget("notify.synthetic_phone", "action"))
    await app.notifications.send_pending(app)
    await app.notifications.send_pending(app)
    assert len(calls) == 1
    assert "paused" not in calls[0][2]["message"]
    for t in (906, 1000, 5000):
        evidence = update(app.ev_progress, t, 101.66)
        assert evidence.ev_state_known and evidence.ev_kwh == pytest.approx(22.932 + 1.66 * C.ev_efficiency)
        await app.notifications.send_pending(app)
    assert len(calls) == 1
    recovered = update(app.ev_progress, 5005, 101.66, soc=7)
    assert recovered.ev_kwh == 7 and not recovered.ev_progress["feedback_incident"]
    await app.notifications.send_pending(app)
    await app.notifications.send_pending(app)
    assert len(calls) == 2 and "restored" in calls[-1][2]["message"]
    store.close()


async def test_retired_manual_route_cannot_change_vehicle_stock(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from energymanager.web import create_web
    store = Store(tmp_path / "synthetic.sqlite")
    s = replace(tiny(), observation=sample())
    ha = SimpleNamespace(entities={"ev_total_kwh":"sensor.synthetic_eto"},
                         inputs=SimpleNamespace(readings={"ev_total_kwh":meter(0, 100)}, view=lambda *_: {}))
    app = Application(store, snapshot=s, ha=ha, demo=False)
    app.now = lambda: AT
    app.observe(sample())
    async def no_worker():
        pass
    monkeypatch.setattr(app, "start", no_worker)
    monkeypatch.setattr(app, "close", no_worker)
    body = {"enabled": True, "confirmed": True, "soc_percent": 17}
    async with TestClient(TestServer(create_web(app))) as client:
        assert (await client.get("/manual-soc.js")).status == 404
        response = await client.post("/api/ev/manual-soc", json=body, headers={"X-EnergyManager": "1"})
        assert response.status == 404
        assert app.observation.ev_kwh == sample().ev_kwh
        assert "ev_manual" not in app.state()
    await asyncio.gather(*app.protective_tasks)
    store.close()
