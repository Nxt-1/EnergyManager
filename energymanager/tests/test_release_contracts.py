import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from energymanager.domain import daily_goals
from zoneinfo import ZoneInfo
from energymanager.notifications import Notifications, NotificationTarget
from energymanager.adapters import HomeAssistantAdapter
from energymanager.service import Application
from pg_fixture import alter_evidence, archived, open_store
from test_first_slice import tiny


async def test_overlapping_alerts_keep_each_receipt_and_failed_delivery_can_retry(tmp_path):
    calls = []

    class Phone:
        async def service(self, domain, service, data):
            calls.append(data)
            await asyncio.sleep(0)
            if len(calls) == 3:
                raise TimeoutError

    store = open_store(tmp_path / "synthetic")
    notices = Notifications(store, Phone(), NotificationTarget("notify.synthetic", "action"))
    body = {"kind": "peak_precharge", "peak_kw": 3.1, "avoided_peak_kw": 5.0, "day": "2026-10-23"}
    app = Application(store, snapshot=tiny())
    for key in ("ev", "peak", "ev"):
        notices.enqueue(key, body)
    await asyncio.gather(notices.send_pending(app), notices.send_pending(app))
    assert len(calls) == 2 and set(store.get("notices")) == {"ev", "peak"}
    notices.enqueue("other", body)
    await notices.send_pending(app)
    assert list(notices.pending) == ["other"]
    await notices.send_pending(app)
    assert not notices.pending
    assert len(calls) == 4
    store.close()


async def test_peak_notice_is_deduplicated_through_real_local_ha_notify_action(tmp_path):
    delivered = []

    async def receive(request):
        delivered.append(await request.json())
        return web.json_response({"received": True})

    fake = web.Application()
    fake.router.add_post("/services/notify/mobile_app_phone", receive)
    store = open_store(tmp_path / "notices")
    async with TestServer(fake) as server:
        ha = HomeAssistantAdapter(str(server.make_url("")), {})
        await ha.__aenter__()
        notices = Notifications(store, ha, NotificationTarget("notify.mobile_app_phone", "action"))
        body = {"kind": "peak_precharge", "peak_kw": 3.1, "avoided_peak_kw": 5.0, "day": "2026-10-23"}
        app = Application(store, snapshot=tiny())
        for notice in (body, {**body, "peak_kw": 3.104, "forecast_id": "new-issue"}):
            notices.enqueue("peak-precharge", notice)
            await notices.send_pending(app)
        assert len(delivered) == 1
        notices.enqueue("peak-precharge", {**body, "peak_kw": 3.5})
        await notices.send_pending(app)
        assert len(delivered) == 2
        assert delivered[0]["message"].startswith("Battery charging")
        await ha.__aexit__()
        assert sum(e["kind"] == "notification_delivered" for e in archived(store).events()) == 2
    store.close()


def test_decision_replay_detects_snapshot_corruption(tmp_path):
    s = tiny()
    store = open_store(tmp_path / "evidence")
    store.record(s, {"id": "decision", "summary": {}}, "rejected")
    assert store.decision("decision")["snapshot"]["id"] == s.id
    alter_evidence(store, "UPDATE decisions SET snapshot='{}' WHERE id='decision'")
    with pytest.raises(ValueError, match="checksum"):
        store.decision("decision")
    store.close()


def test_local_morning_goal_remains_07_during_the_dst_transition():
    s = tiny()
    start = datetime(2026, 10, 24, tzinfo=UTC)
    goals = daily_goals(start, start + timedelta(hours=72), s.policy, ())
    assert [g.deadline.astimezone(ZoneInfo(s.policy.timezone)).hour for g in goals] == [7, 7, 7]
    assert (goals[1].deadline - goals[0].deadline).total_seconds() == 25 * 3600


def test_invalidated_ess_balances_measured_ev_without_export_or_overfilling():
    from energymanager.control import FastControl

    s = tiny(ess=14, house=0.4, pv=5)
    command = FastControl(s.capabilities, s.policy).tick(
        s.observation, s.observation.at, None, 1, ess_valid=False
    )
    assert command.ess_kw == 0
    o = replace(s.observation, ess_kwh=7, pv_ac_kw=0)
    command = FastControl(s.capabilities, s.policy).tick(o, o.at, None, 2, ess_valid=False)
    assert command.ess_kw <= o.house_kw + o.ev_power_kw
