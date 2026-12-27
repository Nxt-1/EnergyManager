"""SYNTHETIC daily subtotal/plan fixtures; no HA or installation measurements."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from pg_fixture import archived, measurement

from energymanager.energy import end_of_day_energy


def prediction_fixture():
    summary = {"as_of": "2026-10-24T21:30:00+00:00", "timezone": "Europe/Brussels", "partial": True,
               "kwh": {"import": 10, "export": 4, "solar_ac": 2, "solar_dc": 1, "solar": 3,
                       "house": 5, "ev": 2, "ess_charge": 1, "ess_discharge": 2}}
    flow=dict(import_kw=3,export_kw=1,ac_in=.5,ac_out=1.85,ev_kw=1.8)
    plan = {"id": "synthetic", "revision": 2, "valid": True, "forecast_at": summary["as_of"],
            "intervals": [{"start": "2026-10-24T21:00:00Z", "end": "2026-10-24T23:00:00Z",
                           "pv_ac_kw": 2, "pv_dc_kw": 1, "house_kw": .4}],
            "flows": {key: [value] for key, value in flow.items()}}
    return summary, plan


def test_prediction_adds_only_remaining_day_and_preserves_separate_flows():
    summary, plan = prediction_fixture()
    result = end_of_day_energy(summary, plan, 2, 7200, .95)
    assert result is not None
    assert result["import"] == pytest.approx(11.5)
    assert result["export"] == pytest.approx(4.5)
    assert result["solar_ac"] == pytest.approx(3)
    assert result["solar_dc"] == pytest.approx(1.5)
    assert result["house"] == pytest.approx(5.2)
    assert result["ev"] == pytest.approx(2.9)
    assert result["ess_charge"] == pytest.approx(1.25)
    assert result["ess_discharge"] == pytest.approx(2 + 1.85 / 2)
    assert summary["kwh"]["import"] == 10


def test_prediction_withholds_outdated_or_uncovered_plans():
    summary, plan = prediction_fixture()
    assert end_of_day_energy(summary, plan, 3, 7200, .95) is None
    assert end_of_day_energy({**summary, "kwh": None}, plan, 2, 7200, .95) is None
    assert end_of_day_energy(summary, {**plan, "forecast_at": "2026-10-24T10:00Z"}, 2, 7200, .95) is None
    plan["intervals"][0]["start"] = "2026-10-24T21:31Z"
    assert end_of_day_energy(summary, plan, 2, 7200, .95) is None
    plan["intervals"][0].update(start="2026-10-24T21:00Z", end="2026-10-24T21:45Z")
    assert end_of_day_energy(summary, plan, 2, 7200, .95) is None


@pytest.mark.parametrize(("date", "remaining"), [("2026-03-29", 22.5), ("2026-10-25", 24.5)])
def test_prediction_uses_elapsed_hours_until_local_midnight(date, remaining):
    zone = ZoneInfo("Europe/Brussels")
    local = datetime.fromisoformat(date).replace(tzinfo=zone) + timedelta(minutes=30)
    now = local.astimezone(UTC)
    end = now + timedelta(hours=30)
    summary, plan = prediction_fixture()
    summary.update(as_of=now.isoformat(), kwh=dict.fromkeys(summary["kwh"], 0))
    plan["forecast_at"] = now.isoformat()
    plan["intervals"][0].update(start=now.isoformat(), end=end.isoformat())
    plan["flows"]["import_kw"]=[1]
    result = end_of_day_energy(summary, plan, 2, 7200, .95)
    assert result is not None and result["import"] == pytest.approx(remaining)


async def test_api_keeps_recorded_totals_and_captured_estimate_survives_replanning(tmp_path):
    from dataclasses import replace
    from aiohttp.test_utils import TestClient, TestServer
    from energymanager.service import Application
    from pg_fixture import open_store
    from energymanager.web import create_web
    from test_first_slice import tiny

    summary, plan = prediction_fixture()
    now = datetime.fromisoformat(summary["as_of"])
    store = open_store(tmp_path / "synthetic")
    app = Application(store, snapshot=tiny())
    app.demo = False
    app.now = lambda: now
    app.accepted, app.revision = plan, 2
    async def no_lifecycle():
        pass
    app.start = no_lifecycle
    app.close = no_lifecycle
    app.observation = replace(app.observation, at=now, quality="unknown")
    measurement(store, replace(app.observation, at=now-timedelta(seconds=10), quality="measured"))
    archived(store)
    async with TestClient(TestServer(create_web(app))) as client:
        response = await client.get("/api/daily-energy")
        data = await response.json()
        assert data["kwh"] is not None and data["predicted_kwh"] is None
        app.observation = replace(app.observation, quality="measured")
        data = await (await client.get("/api/daily-energy")).json()
        assert data["predicted_kwh"] is None  # A restart must reconcile the persisted plan first.
        app.ess_valid = True
        await app.daily_estimates.capture()
        data = await (await client.get("/api/daily-energy")).json()
        estimate = data["estimate"]
        assert estimate["plan_id"] == "synthetic" and estimate["revision"] == 2
        assert estimate["kind"] == "first_available" and estimate["captured_at"] == now.isoformat()
        assert data["predicted_kwh"] is not None
        app.revision, app.accepted, app.ess_valid = 3, None, False
        await app.daily_estimates.capture()
        assert app.state()["daily_estimate"] == estimate
        assert (await (await client.get("/api/daily-energy")).json())["estimate"] == estimate
    store.close()


@pytest.mark.parametrize(("date", "hours"), [("2026-03-29", 23), ("2026-10-25", 25)])
async def test_midnight_estimate_is_immutable_persisted_and_mode_isolated(tmp_path, date, hours):
    from dataclasses import replace
    from energymanager.service import Application
    from pg_fixture import open_store
    from test_first_slice import tiny

    midnight = datetime.fromisoformat(date).replace(tzinfo=ZoneInfo("Europe/Brussels")).astimezone(UTC)
    _, plan = prediction_fixture()
    plan["forecast_at"] = (midnight - timedelta(minutes=5)).isoformat()
    plan["intervals"][0].update(start=midnight.isoformat(), end=(midnight + timedelta(hours=26)).isoformat())
    plan["flows"]["import_kw"]=[1]
    clock = [midnight + timedelta(seconds=1)]
    store = open_store(tmp_path / "synthetic")
    app = Application(store, snapshot=tiny(), demo=False)
    app.now = lambda: clock[0]
    app.accepted, app.revision, app.ess_valid = plan, 2, True
    app.observation = replace(app.observation, at=clock[0])
    await app.daily_estimates.capture()
    estimate = app.state()["daily_estimate"]
    assert estimate["kind"] == "midnight" and not estimate["partial"]
    assert estimate["basis_at"] == midnight.isoformat()
    assert estimate["captured_at"] == clock[0].isoformat()
    assert estimate["kwh"]["import"] == pytest.approx(hours)
    clock[0] += timedelta(hours=1)
    app.accepted = None
    await app.daily_estimates.capture()
    assert app.daily_estimates.view(clock[0]) == estimate
    store.close()
    # A fresh process reads the saved baseline even before accepting a new plan.
    reopened = open_store(tmp_path / "synthetic")
    restarted = Application(reopened, snapshot=tiny(), demo=False)
    assert restarted.daily_estimates.view(clock[0]) == estimate
    restarted.demo = True
    assert restarted.daily_estimates.view(clock[0]) is None
    restarted.demo = False
    assert restarted.daily_estimates.view(midnight + timedelta(hours=26)) is None
    reopened.close()


async def test_missing_or_future_plan_cannot_be_labelled_midnight(tmp_path):
    from dataclasses import replace
    from energymanager.service import Application
    from pg_fixture import open_store
    from test_first_slice import tiny

    summary, plan = prediction_fixture()
    now = datetime.fromisoformat(summary["as_of"])
    store = open_store(tmp_path / "synthetic")
    app = Application(store, snapshot=tiny(), demo=False)
    app.now = lambda: now
    app.accepted, app.revision, app.ess_valid = plan, 2, True
    app.observation = replace(app.observation, at=now)
    await app.daily_estimates.capture()
    assert app.daily_estimates.view(now) is None  # No measured subtotal: never invent morning energy.
    store.close()


async def test_retained_power_cannot_be_frozen_into_a_first_available_estimate(tmp_path, monkeypatch):
    from dataclasses import replace
    from energymanager.service import Application
    from pg_fixture import open_store
    from test_first_slice import tiny

    summary, plan = prediction_fixture()
    now = datetime.fromisoformat(summary["as_of"])
    store = open_store(tmp_path / "synthetic")
    app = Application(store, snapshot=tiny(), demo=False)
    app.now = lambda: now
    app.accepted, app.revision, app.ess_valid = plan, 2, True
    app.observation = replace(app.observation, at=now)
    measurement(store, replace(app.observation, at=now - timedelta(seconds=10)))
    archived(store)
    power = await app.daily_estimates.power(now)
    assert power["kwh"]["house"] > 0
    now += timedelta(seconds=5)
    app.daily_estimates.read_at = 0

    def fail(*args):
        raise TimeoutError("SYNTHETIC archive timeout")

    with monkeypatch.context() as patch:
        patch.setattr("energymanager.daily_estimates.daily_energy", fail)
        await app.daily_estimates.capture()
        assert app.daily_estimates.view(now) is None
        assert (await app.daily_estimates.recorded(now))["kwh"]["house"] == power["kwh"]["house"]
    app.daily_estimates.read_at = 0
    await app.daily_estimates.capture()
    assert app.daily_estimates.view(now)["basis_at"] == now.isoformat()
    store.close()


async def test_slow_daily_archive_reads_coalesce_without_blocking_live_state(tmp_path, monkeypatch):
    import asyncio
    import threading
    from aiohttp.test_utils import TestClient, TestServer
    from energymanager import daily_estimates
    from energymanager.service import Application
    from pg_fixture import open_store
    from energymanager.web import create_web
    from test_first_slice import tiny

    entered, release = threading.Event(), threading.Event()
    calls = 0

    def slow_archive(*args):
        nonlocal calls
        calls += 1
        entered.set()
        assert release.wait(3)
        return {"date": "2026-10-23", "kwh": None, "source": "SYNTHETIC power integration"}

    monkeypatch.setattr(daily_estimates, "daily_energy", slow_archive)
    store = open_store(tmp_path / "synthetic")
    app = Application(store, snapshot=tiny())
    async def no_lifecycle():
        pass
    app.start = app.close = no_lifecycle
    try:
        async with TestClient(TestServer(create_web(app))) as client:
            requests = [asyncio.ensure_future(client.get("/api/daily-energy")) for _ in range(3)]
            try:
                assert await asyncio.to_thread(entered.wait, 2)
                response = await asyncio.wait_for(client.get("/api/state"), 1)
                assert response.status == 200 and not any(task.done() for task in requests)
            finally:
                release.set()
            responses = await asyncio.gather(*requests)
            assert all(response.status == 200 for response in responses)
            assert calls == 1
    finally:
        release.set()
        store.close()
