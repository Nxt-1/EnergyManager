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


def confirm(progress, seconds=0, total=100, soc=17, g=None):
    g = g or goal()
    raw = sample(seconds)
    progress.feedback.confirm(soc, g, progress.automatic_observation or raw, meter(seconds, total),
                              "sensor.synthetic_eto", C, P, raw.at)
    return g


def manual_update(progress, seconds, total, g, **kwargs):
    return progress.update(sample(seconds, **kwargs), meter(seconds, total) if total is not None else None,
                           "sensor.synthetic_eto", C, P, (g,))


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
    failed = update(progress, crossing + 900, 101.56)
    assert not failed.ev_state_known and not failed.ev_progress["usable"]
    assert failed.ev_progress["feedback_incident"]["cause"] == "stuck_soc"
    assert failed.ev_progress["feedback_threshold_at"] == threshold
    issue_id = failed.ev_progress["feedback_incident"]["id"]
    for t in (crossing + 901, crossing + 3600):
        assert update(progress, t, 101.56).ev_progress["feedback_incident"]["id"] == issue_id
    assert len(progress.feedback.state["notices"]) == 1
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


def test_return_cannot_reset_delivery_grace_or_unblock_stuck_soc(tmp_path):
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
    blocked = update(progress, 920, 101.56)
    assert not blocked.ev_state_known and blocked.ev_progress["uncertain"]
    assert "may have stopped" in progress_warning(blocked, blocked.at, ())["title"]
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
    assert not update(progress, 20, 100).ev_state_known
    assert update(progress, 25, 100, soc=20).ev_state_known
    store.close()


def test_manual_reference_is_bounded_persistent_and_unchanged_vehicle_reads_are_not_recovery(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)  # Vehicle says49%; actual manual entry is17%.
    g = confirm(progress, g=goal(100000))
    o = manual_update(progress, 5, 100.1, g)
    assert o.ev_kwh == pytest.approx(8.046) and o.ev_state_known
    assert o.ev_progress["reported_kwh"] == 22.932 and o.ev_observed_at is None
    store.close()
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    # Waiting well beyond12hours never expires the already confirmed goal.
    o = manual_update(progress, 50000, 100.1, g)
    assert o.ev_progress["manual"]["status"] == "active" and o.ev_state_known
    assert o.ev_kwh == pytest.approx(8.046)
    assert not progress.feedback.state.get("refresh")
    o = manual_update(progress, 50005, 117.16, g)
    assert o.ev_progress["manual"]["status"] == "completed"
    assert o.ev_progress["manual"]["delivered_kwh"] == pytest.approx(15.444)
    assert o.ev_kwh == pytest.approx(23.4)
    assert o.ev_progress["manual"]["limit_kwh"] == 23.4
    store.close()


@pytest.mark.parametrize("recovered_soc", [6.0, 35.0])
def test_manual_recovers_once_to_next_changed_vehicle_value_not_to_manual_agreement(tmp_path, recovered_soc):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    update(progress, 10, 101.56)
    update(progress, 910, 101.56)
    g = confirm(progress, 910, 101.56)
    manual_update(progress, 915, 101.66, g)
    o = manual_update(progress, 920, 101.76, g, soc=recovered_soc)
    assert o.ev_kwh == recovered_soc and o.ev_state_known
    assert not o.ev_progress["manual"]["enabled"]
    assert not o.ev_progress["feedback_incident"]
    later = manual_update(progress, 925, 101.86, g, soc=recovered_soc)
    assert later.ev_kwh == pytest.approx(recovered_soc + .09)
    assert len([key for key in progress.feedback.state["notices"] if "recovered" in key]) == 1
    store.close()


@pytest.mark.parametrize("change", ["unplug", "edit", "counter_reset", "source_change", "expired"])
def test_manual_scope_and_measurement_failures_require_confirmation_without_auto_renewal(tmp_path, change):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    g = confirm(progress)
    if change == "unplug":
        o = manual_update(progress, 5, 100, g, connected=False)
        o = manual_update(progress, 10, 100, g)
        assert o.ev_progress["manual"]["status"] == "unplugged"
    elif change == "edit":
        o = manual_update(progress, 5, 100, replace(g, revision=2, target_soc_percent=80))
    elif change == "expired":
        o = manual_update(progress, 7201, 100, goal(20000, 80))
    elif change == "counter_reset":
        o = manual_update(progress, 5, 0, g)
    else:
        o = progress.update(sample(5), meter(5, 900, entity="sensor.synthetic_other"),
                            "sensor.synthetic_other", C, P, (g,))
    assert not o.ev_state_known and not o.ev_progress["usable"]
    assert o.ev_progress["manual"]["quantity_kwh"] == pytest.approx(15.444)
    assert not o.ev_progress["manual"]["delivered_kwh"]
    assert not manual_update(progress, 7210, 100.1, goal(20000, 80)).ev_state_known
    store.close()


def test_manual_idle_total_is_available_until_real_loss_or_stall(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    cached = replace(meter(0, 100), maximum_read_age=None)
    progress.update(sample(), cached, cached.entity_id, C, P)
    g = confirm(progress)
    idle = progress.update(sample(3600), cached, cached.entity_id, C, P, (g,))
    assert idle.ev_state_known and idle.ev_progress["usable"]
    assert idle.ev_progress["manual"]["delivered_kwh"] == 0
    assert idle.ev_progress["counter_received_at"] == AT.isoformat()
    assert idle.ev_progress["valid_until"] == (idle.at + timedelta(seconds=30)).isoformat()
    assert not manual_update(progress, 3631, None, g).ev_state_known
    for seconds in (3640, 3645, 3671):
        drawing = replace(sample(seconds), ev_power_kw=1.38)
        o = progress.update(drawing, cached, cached.entity_id, C, P, (g,))
        assert o.ev_state_known == (seconds < 3671)
        if o.ev_state_known:
            assert o.ev_progress["valid_until"] == (AT + timedelta(seconds=3670)).isoformat()
    assert o.ev_progress["counter_stalled"]
    restored = manual_update(progress, 3673, 100.01, g)
    assert restored.ev_state_known and restored.ev_progress["manual"]["delivered_kwh"] == pytest.approx(.009)
    store.close()


def test_manual_cannot_bypass_missing_counter_or_stall_and_continuous_gap_counts_once(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    with pytest.raises(ValueError, match="go-e Total energy sensor"):
        progress.feedback.confirm(17, goal(), sample(), None, "sensor.synthetic_eto", C, P, AT)
    g = confirm(progress)
    assert not manual_update(progress, 31, None, g).ev_state_known
    o = manual_update(progress, 40, 100.4, g)
    assert o.ev_state_known and o.ev_kwh == pytest.approx(8.316)
    o = manual_update(progress, 45, 100.4, g)
    assert o.ev_kwh == pytest.approx(8.316)
    powered = replace(sample(50), ev_power_kw=1.38)
    progress.update(powered, meter(50, 100.4), "sensor.synthetic_eto", C, P, (g,))
    stalled = progress.update(replace(powered, at=AT + timedelta(seconds=81)), meter(81, 100.4),
                              "sensor.synthetic_eto", C, P, (g,))
    assert not stalled.ev_state_known and stalled.ev_progress["manual"]["enabled"]
    store.close()


def test_manual_cloud_loss_keeps_counter_guard_and_one_shared_incident_without_resetting_authority(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    g = confirm(progress)
    raw = replace(sample(5), ev_state_known=False)
    o = progress.update(raw, meter(5, 100.1), "sensor.synthetic_eto", C, P, (g,))
    assert o.ev_state_known and o.ev_progress["manual"]["enabled"]
    warning = progress_warning(o, o.at, (g,))
    assert not warning["paused"] and "Manual SoC is active" in warning["text"]
    assert "confirmed goal" in warning["action"]
    assert len(progress.feedback.state["notices"]) == 1
    old = manual_update(progress, 10, 100.2, g)
    assert old.ev_progress["manual"]["enabled"]
    assert old.ev_progress["feedback_incident"]["id"] == o.ev_progress["feedback_incident"]["id"]
    progress.feedback.disable()
    assert not progress.feedback.apply(progress.automatic_observation, old.at, P).ev_state_known
    store.close()


async def test_feedback_alert_refresh_recovery_notifications_are_durable_and_deduplicated(tmp_path):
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
    await app.notify_ev_feedback()
    await app.notify_ev_feedback()
    assert len(calls) == 1
    g = confirm(app.ev_progress, 905, 101.56)
    for t in (906, 1000, 5000):
        app.ev_progress.feedback.request_refresh(AT + timedelta(seconds=t),
            {"manual_id":app.ev_progress.feedback.state["manual"]["id"], "would_start":(AT+timedelta(seconds=906)).isoformat(), "source":"synthetic due instruction"})
        await app.notify_ev_feedback()
    assert len(calls) == 2
    manual_update(app.ev_progress, 1005, 101.56, g, soc=7)
    await app.notify_ev_feedback()
    await app.notify_ev_feedback()
    assert len(calls) == 3
    store.close()


def test_a_fresh_confirmation_or_changed_vehicle_report_cancels_an_unsent_refresh_request(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    g = confirm(progress)
    def request(seconds):
        progress.feedback.request_refresh(AT+timedelta(seconds=seconds),
            {"manual_id":progress.feedback.state["manual"]["id"],"would_start":AT.isoformat()})
    request(5)
    assert any(key.startswith("ev-manual-refresh:") for key in progress.feedback.state["notices"])
    confirm(progress, 5, 100, soc=18, g=g)
    assert not progress.feedback.state.get("refresh")
    assert not any(key.startswith("ev-manual-refresh:") for key in progress.feedback.state["notices"])
    request(10)
    manual_update(progress, 15, 100, g, soc=12)
    assert not progress.feedback.state.get("refresh")
    assert not any(key.startswith("ev-manual-refresh:") for key in progress.feedback.state["notices"])
    assert len([key for key in progress.feedback.state["notices"] if "recovered" in key]) == 1
    store.close()


def test_manual_api_requires_explicit_current_reference_and_current_goal_confirmation(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    s = replace(tiny(), observation=sample())
    ha = SimpleNamespace(entities={"ev_total_kwh":"sensor.synthetic_eto"},
                         inputs=SimpleNamespace(readings={"ev_total_kwh":meter(0, 100)}))
    app = Application(store, snapshot=s, ha=ha, demo=False)
    app.now = lambda: AT
    app.observe(sample())
    g = app.manual_view(AT)["next_goal"]
    body = {"enabled":True, "confirmed":True, "soc_percent":17, "reference_context":app.manual_view(app.now())["context"], "goal_id":g["id"],
            "goal_revision":g["revision"], "deadline":g["deadline"], "target_kwh":g["target_kwh"]}
    for invalid in ({"enabled":True}, {**body,"confirmed":False}, {**body,"soc_percent":None},
                    {**body,"soc_percent":True}, {**body,"soc_percent":101}, {**body,"goal_revision":999}):
        with pytest.raises(ValueError):
            app.manual_soc(invalid)
    assert not app.ev_progress.feedback.state.get("manual")
    assert app.manual_soc(body)["reference"]["enabled"]
    assert app.observation.ev_kwh == pytest.approx(.17 * s.capabilities.ev_capacity_kwh)
    assert not app.ev_valid
    assert not app.manual_soc({"enabled":False})["reference"]["enabled"]
    assert not app.observation.ev_state_known  # An old vehicle value cannot acquire manual authority.
    zero = {**body,"soc_percent":100,"reference_context":app.manual_view(app.now())["context"]}
    assert app.manual_soc(zero)["reference"]["quantity_kwh"] == 0
    assert app.observation.ev_kwh == s.capabilities.ev_capacity_kwh
    store.close()


@pytest.mark.parametrize("change", ["goal", "source", "recovered", "counter_reset"])
def test_human_manual_draft_context_rejects_late_commits_after_goal_source_or_recovery_changes(tmp_path, change):
    store = Store(tmp_path / "synthetic-draft.sqlite")
    s = replace(tiny(), observation=sample())
    ha = SimpleNamespace(entities={"ev_total_kwh":"sensor.synthetic_eto"},
                         inputs=SimpleNamespace(readings={"ev_total_kwh":meter(0, 100)}))
    app = Application(store, snapshot=s, ha=ha, demo=False)
    app.now = lambda: AT
    app.observe(sample())
    view = app.manual_view(AT)
    g = view["next_goal"]
    body = {"enabled":True, "confirmed":True, "soc_percent":17, "reference_context":view["context"],
            "goal_id":g["id"], "goal_revision":g["revision"], "deadline":g["deadline"], "target_kwh":g["target_kwh"]}
    # Ordinary metered delivery changes the estimate, not the edit's source identity.
    ha.inputs.readings["ev_total_kwh"] = meter(0, 100.1)
    app.observe(sample())
    assert app.manual_view(AT)["context"] == view["context"]
    if change == "goal":
        app.revision += 1
    elif change == "source":
        ha.entities["ev_total_kwh"] = "sensor.synthetic_replacement"
    elif change == "counter_reset":
        ha.inputs.readings["ev_total_kwh"] = meter(0, 1)
        app.observe(sample())
    else:
        app.observe(sample(soc=7.956))
    with pytest.raises(ValueError, match="EV SoC or goal changed"):
        app.manual_soc(body)
    assert not app.ev_progress.feedback.state.get("manual")
    store.close()


async def test_manual_http_boundary_validation_and_confirmed_state_use_local_fake_only(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer
    from energymanager.web import create_web
    store = Store(tmp_path / "synthetic.sqlite")
    s = replace(tiny(), observation=sample())
    ha = SimpleNamespace(entities={"ev_total_kwh":"sensor.synthetic_eto"},
                         inputs=SimpleNamespace(readings={"ev_total_kwh":meter(0, 100)}))
    app = Application(store, snapshot=s, ha=ha, demo=False)
    app.now = lambda: AT
    app.observe(sample())
    async def no_worker():
        pass
    monkeypatch.setattr(app, "start", no_worker)
    monkeypatch.setattr(app, "close", no_worker)
    g = app.manual_view(AT)["next_goal"]
    body = {"enabled":True, "confirmed":True, "soc_percent":17, "reference_context":app.manual_view(app.now())["context"], "goal_id":g["id"],
            "goal_revision":g["revision"], "deadline":g["deadline"], "target_kwh":g["target_kwh"]}
    async with TestClient(TestServer(create_web(app))) as client:
        resource = await client.get("/manual-soc.js")
        assert resource.status == 200 and "class ManualSoC" in await resource.text()
        assert (await client.post("/api/ev/manual-soc", json=body)).status == 403
        headers = {"X-EnergyManager":"1"}
        assert (await client.post("/api/ev/manual-soc", json=body,
                                 headers={**headers,"Origin":"https://synthetic-other.invalid"})).status == 403
        assert (await client.post("/api/ev/manual-soc", json={"enabled":True}, headers=headers)).status == 400
        response = await client.post("/api/ev/manual-soc", json=body, headers=headers)
        assert response.status == 200
        assert (await response.json())["reference"]["soc_percent"] == 17
        off = await client.post("/api/ev/manual-soc", json={"enabled":False}, headers=headers)
        assert off.status == 200
    await asyncio.gather(*app.protective_tasks)
    store.close()
