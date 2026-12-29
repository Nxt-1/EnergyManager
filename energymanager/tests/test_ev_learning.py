"""Synthetic FordConnect Query frames and a local-only Recorder endpoint."""

import asyncio
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from energymanager.configuration import configured_application, create_configuration_if_missing
from energymanager.domain import Goal
from energymanager.ev_consumption import DAY, Consumption, estimates
from energymanager.ev_learning import events, replay, vehicle_entities
from energymanager.store import StorageUnavailable
from pg_fixture import archived, open_store
from energymanager.web import create_web
from test_trip_calendar import SyntheticRoutes, SyntheticHome, connected_calendar, drive

NOW = datetime(2026, 11, 12, 9, tzinfo=UTC)
T = NOW.timestamp()
FORD = "sensor.fcq_" + "x" * 17 + "_"
MAPPING = vehicle_entities({"ev_soc": FORD + "soc", "connected": "binary_sensor.connected",
                            "ev_total_kwh": "sensor.total"}, "")
IDS = {role: entity for entity, role in MAPPING.items()}


def row(role, t, state, **attrs):
    return {"entity_id": IDS[role], "last_updated": (NOW + timedelta(seconds=t)).isoformat(),
            "state": str(state), "attributes": {"private": "SECRET", **attrs}}


def frame(t, on, km, soc, air=4, remaining=None, plugged=False, total=1000, delay=1):
    stamp = (NOW + timedelta(seconds=t - delay)).isoformat()
    return [
        row("odometer", t, km, updateTime=stamp, unit_of_measurement="km"),
        row("ignitionstatus", t, "ON" if on else "OFF", updateTime=stamp),
        row("elveh", t + .1, 150, batteryCharge=soc, batteryActualCharge=soc * .8,
            batteryEnergyRemaining=remaining if remaining is not None else soc * .4, maximumBatteryCapacity=84),
        row("elvehcharging", t, "NOT_READY", chargingStatus="NOT_READY", chargingkW=0,
            plugStatus="CONNECTED" if plugged else "DISCONNECTED", batteryTemperature=6),
        row("outsidetemp", t, air, unit_of_measurement="°C", ambientTemp=-57),
        row("counter", t, total * 1000, unit_of_measurement="Wh"),
        row("connected", t, "off"),
    ]


def sample():
    return frame(-60, False, 100, 92) + frame(0, True, 100, 90) + frame(600, False, 110, 86)


def legacy_state(first_capacity, second_capacity):
    """6.1.10 aggregate format. Two synthetic drives lost 4 and 1 points with weights 1 and 0.2."""
    first, second = 4 * first_capacity / 100, second_capacity / 100
    cold = [0.1, 0.11, 0, 1, 1.1, 0]
    mild = [0.02, 0, 0, 1, 0, 0]
    return {"cursor": T, "stats": {
        "journeys": 2, "km": 12, "seconds": 800, "lower_confidence": 1, "weighted_km": 10.4,
        "kwh": first + second, "weighted_kwh": first + .2 * second,
        "with_air": 2, "min_air": 4, "max_air": 20,
        "rhs": [x * first + .2 * y * second for x, y in zip(cold, mild)],
        "matrix": [[x * a + .2 * y * b for a, b in zip(cold, mild)] for x, y in zip(cold, mild)],
        "bands": {"0/5/medium": {"count": 1, "km": 10, "soc": 4, "kwh": first},
                  "20/5/short": {"count": 1, "km": 2, "soc": 1, "kwh": second}},
        "signals": {"driving": {"soc": 5, "remaining": 1.9, "actual": 4}, "parked": {"soc": 1}},
        "errors": {"retrospective": {"count": 2, **{name: {"absolute": .57, "bias": -.23, "worst_shortfall": .4}
                                                     for name in ("personal", "weather", "fixed")}}},
        "excluded": {"Timing gap": 3},
    }}


@pytest.mark.parametrize("old", [46.8, 43.6])
def test_legacy_recalibration_matches_training_at_new_capacity(old):
    state = legacy_state(old, old)
    original = deepcopy(state["stats"])
    migrated = Consumption(state, 43.6, 16)
    direct = Consumption({}, 43.6, 16)
    rows = sample() + frame(1000, True, 110, 86, air=20) + frame(1200, False, 112, 85, air=20)
    replay(direct, events(rows, MAPPING), T + 1300)
    for key in ("kwh", "weighted_kwh", "weighted_soc", "rhs", "soc_rhs"):
        assert migrated.stats[key] == pytest.approx(direct.stats[key])
    assert "errors" not in migrated.stats
    assert state["score_history"] == [{"capacity_kwh": None, "errors": original["errors"]}]
    for key in ("signals", "excluded", "weighted_km", "matrix", "lower_confidence", "seconds"):
        assert migrated.stats[key] == original[key]
    for name, value in estimates(direct.stats, 16, 8).items():
        assert estimates(migrated.stats, 16, 8)[name] == pytest.approx(value)
    saved = deepcopy(state)
    assert not Consumption(state, 43.6, 16).recalibrated
    assert saved == state


def test_mixed_legacy_capacity_uses_exact_band_totals_and_pooled_fit_only_once():
    state = legacy_state(50, 40)
    prior = deepcopy(state["stats"])
    stats = Consumption(state, 45, 18).stats
    assert stats["legacy_fit"] and stats["kwh"] == 2.25
    assert stats["bands"]["0/5/medium"]["kwh"] == 1.8
    assert stats["bands"]["20/5/short"]["kwh"] == .45
    assert stats["weighted_kwh"] == pytest.approx(prior["weighted_kwh"] * 45 / 48)
    assert stats["rhs"] == pytest.approx([v * 45 / 48 for v in prior["rhs"]])
    saved = deepcopy(state)
    for capacity in (80, 35, 35, 40, 45):
        Consumption(state, capacity, 18)
    assert saved == state
    assert "errors" not in stats
    assert state["score_history"] == [{"capacity_kwh": None, "errors": prior["errors"]}]


def test_repeated_changes_include_new_drives_without_weather_or_rescreening():
    model = Consumption({}, 40, 18)
    replay(model, events([r for r in sample() if r["entity_id"] != IDS["outsidetemp"]], MAPPING), T + 700)
    updated = Consumption(model.state, 60, 18)
    assert "rhs" not in updated.stats and updated.stats["kwh"] == 2.4
    replay(updated, events(frame(950, True, 110, 86) + frame(1100, False, 112, 85), MAPPING), T + 1200)
    errors = deepcopy(updated.stats["errors"])
    for capacity in (10, 200, 46, 46):
        stats = Consumption(model.state, capacity, 18).stats
        assert stats["journeys"] == 2 and stats["km"] == 12
        assert stats["kwh"] == pytest.approx(.05 * capacity)
        assert stats["weighted_kwh"] == pytest.approx(.042 * capacity)
        assert stats["rhs"][3] == pytest.approx(.002 * capacity)
        assert "errors" not in stats and not stats.get("legacy_fit")
        assert model.state["score_history"][-1] == {"capacity_kwh": 60, "errors": errors}


def test_scoring_before_fit_parked_drift_and_forecast_separation():
    model = Consumption({}, 40, 18)
    model.predict(T - 300, [(T, 20, 7)])
    replay(model, events(sample(), MAPPING), T + 700)
    stats = model.stats
    assert (stats["journeys"], stats["km"], stats["seconds"], stats["kwh"]) == (1, 10, 600, 1.6)
    assert stats["bands"]["0/5/medium"]["air"] == 4
    assert stats["bands"]["0/5/medium"]["battery"] == 6
    assert stats["signals"]["driving"]["soc"] == 4
    assert stats["signals"]["driving"]["actual"] == pytest.approx(3.2)
    assert stats["errors"]["forecast"]["personal"]["absolute"] == pytest.approx(2)
    for key in ("actual_distance", "retrospective"):
        for name in ("personal", "weather", "fixed"):
            assert stats["errors"][key][name]["absolute"] == pytest.approx(.2)
    assert estimates(stats, 18, 4)["personal"][0] < 18
    assert estimates(stats, 18, 4)["weather"] != [18, 0]
    assert estimates(stats, 18, None)["weather"] == estimates(stats, 18, -10)["weather"] == [18, 0]
    rows = (frame(800, False, 110, 84) + frame(950, True, 110, 84)
            + frame(1100, False, 112, 83, remaining=30))
    replay(model, events(rows, MAPPING), T + 1200)
    assert stats["journeys"] == 2 and stats["lower_confidence"] == 1
    assert stats["kwh"] == 2 and stats["signals"]["parked"]["soc"] == 2
    assert stats["errors"]["forecast"]["count"] == 1
    assert stats["errors"]["retrospective"]["count"] == 2
    assert stats["errors"]["retrospective"]["personal"]["absolute"] != stats["errors"]["retrospective"]["fixed"]["absolute"]
    assert "SECRET" not in json.dumps(model.state) and FORD not in json.dumps(model.state)


@pytest.mark.parametrize("extra,reason", [
    ([row("counter", 60, 1000.1, unit_of_measurement="kWh")], "Possible charging"),
    ([row("connected", 60, "on")], "Possible charging"),
    ([row("elvehplug", 60, "CONNECTED")], "Possible charging"),
    (frame(100, True, 101, 89, plugged=True), "Possible charging"),
    (frame(100, True, 99, 89), "Odometer reset"),
    (frame(400, True, 102, 89, delay=390), "Timing gap"),
    (frame(120, True, 102, 95), "Battery increase"),
    ([row("elveh", 100, "unavailable")], "Missing readings"),
    ([row("odometer", 50, "nan", unit_of_measurement="mi")], "Missing readings"),
    ([row("ignitionstatus", 90, "unknown")], "Missing readings"),
])
def test_unreliable_drives_do_not_train(extra, reason):
    model = Consumption({}, 40, 18)
    replay(model, events(sample() + extra, MAPPING), T + 800)
    assert model.stats["excluded"] == {reason: 1}
    assert "errors" not in model.stats and "weighted_km" not in model.stats


def test_no_backdated_forecasts_or_ambiguous_matches():
    model = Consumption({}, 40, 18)
    model.predict(T - 180, [(T, 10, None), (T + 5, 15, None)])
    replay(model, events(sample(), MAPPING), T + 800)
    assert not model.pending and "forecast" not in model.stats["errors"]
    model.predict(T + 900, [(T + 1000, 20, None)])
    model.predict(T + 900 + 2 * DAY, [])
    assert not model.pending
    model = Consumption({}, 40, 18)
    model.predict(T + 10, [(T + 50, 20, None)])
    replay(model, events(sample(), MAPPING), T + 800)
    assert "forecast" not in model.stats["errors"]
    assert not vehicle_entities({"ev_soc": FORD + "soc"}, FORD.replace("x", "y") + "elvehcharging")


def test_split_poll_delayed_end_and_charging_signals():
    model = Consumption({}, 40, 18)
    rows = events(sample(), MAPPING)
    replay(model, rows, T + 600)
    assert model.state["cursor"] < T + 600 and "drive" in model.state
    replay(model, rows, T + 700)
    assert model.stats["journeys"] == 1
    charging = frame(720, False, 110, 91)
    charging[3].update(state="IN_PROGRESS")
    charging[3]["attributes"].update(plugStatus="CONNECTED", chargingStatus="IN_PROGRESS", chargingkW=4)
    replay(model, events(charging, MAPPING), T + 800)
    assert model.stats["signals"]["charging"]["soc"] == -5
    assert model.stats["kwh"] == 1.6
    delayed = sample()
    delayed[-5]["last_updated"] = (NOW + timedelta(seconds=640)).isoformat()
    model = Consumption({}, 40, 18)
    replay(model, events(delayed, MAPPING), T + 800)
    assert model.stats["excluded"] == {"Timing gap": 1}


def test_postgres_isolated_learning_write(monkeypatch):
    from energymanager import store as postgres
    from unittest.mock import Mock

    store = object.__new__(postgres.Store)
    store._dsn = "synthetic"
    store._on_disconnect = None
    worker = Mock()
    monkeypatch.setattr(postgres, "PostgresSession", lambda *args, **kwargs: worker)
    worker.execute.side_effect = StorageUnavailable("Synthetic failure")
    with pytest.raises(StorageUnavailable):
        store.save_ev_learning("shadow", {"cursor": 12})
    worker.execute.assert_called_once_with(postgres.STATE_UPSERT, ("shadow", '{"cursor":12}'))
    worker.close.assert_called_once()


@pytest.fixture
async def configured(tmp_path):
    history = []
    calls = []

    async def get(request):
        calls.append(request.path)
        assert set(request.query["filter_entity_id"].split(",")) <= MAPPING.keys()
        assert request.query["significant_changes_only"] == "0"
        start = datetime.fromisoformat(request.match_info["when"])
        end = datetime.fromisoformat(request.query["end_time"])
        return web.json_response([[r for r in history if start < datetime.fromisoformat(r["last_updated"]) <= end]])

    fake = web.Application()
    fake.router.add_get("/api/history/period/{when}", get)
    async with TestServer(fake) as server:
        path = tmp_path / "synthetic.json"
        create_configuration_if_missing(path)
        data = json.loads(path.read_bytes())
        data["home_assistant_url"] = str(server.make_url("/api"))
        data["measurements"].update(ev_soc=FORD + "soc", connected=IDS["connected"], ev_total_kwh=IDS["counter"])
        data["capabilities"]["ev_capacity_kwh"] = 40
        path.write_text(json.dumps(data))
        store = open_store(tmp_path / "synthetic")
        app = configured_application(path, store)
        app.now = lambda: NOW
        assert app.ev_learning and app.ev_learning.mapping == MAPPING
        try:
            yield app, history, calls, path
        finally:
            store.close()


def authority(app):
    archived(app.store)
    return deepcopy((app.revision, app.planning_request_id, app.requested.is_set(), app.planning_activity,
                     app.snapshot, app.goals, app.observation, app.ev_progress.state, app.controller.ev_task,
                     app.ev_valid, app.current_command, app.last_command, app.actuator.enabled,
                     app.trips.data,
                     [(g.withdrawal(app.policy), g.target(app.snapshot.capabilities, app.policy)) for g in app.goals],
                     app.store.connection.execute("SELECT * FROM state WHERE key NOT LIKE 'ev_consumption%' ORDER BY key").fetchall(),
                     app.store.connection.execute("SELECT * FROM events ORDER BY sequence").fetchall()))


async def test_capacity_upgrade_without_new_frames_is_atomic_and_passive(configured, monkeypatch):
    app, history, calls, path = configured
    original = legacy_state(50, 40)
    app.store.put(app.ev_learning.key, original)
    before = authority(app)
    async with aiohttp.ClientSession() as session:
        with monkeypatch.context() as patch:
            def failed(*args):
                raise StorageUnavailable("Synthetic failure")
            patch.setattr(app.store, "save_ev_learning", failed)
            with pytest.raises(StorageUnavailable):
                await app.ev_learning.update(session, T + 120)
        assert app.ev_learning.load() == original and authority(app) == before
        await app.ev_learning.update(session, T + 120)
        assert app.ev_learning.status["legacy_fit"] and app.ev_learning.status["capacity_kwh"] == 40
        assert app.ev_learning.status["kwh"] == 2 and not calls and authority(app) == before
        for capacity in (40, 43.6, 43.6, 46.8, 43.6):
            settings = json.loads(path.read_bytes())
            settings["capabilities"]["ev_capacity_kwh"] = capacity
            path.write_text(json.dumps(settings))
            restarted = configured_application(path, app.store)
            before = authority(restarted)
            await restarted.ev_learning.update(session, T + 120)
            stored = restarted.ev_learning.load()
            assert stored["cursor"] == T and stored["stats"]["journeys"] == 2
            assert stored["stats"]["kwh"] == pytest.approx(.05 * capacity)
            assert "errors" not in stored["stats"]
            assert stored["score_history"] == [{"capacity_kwh": None, "errors": original["stats"]["errors"]}]
            assert not calls and authority(restarted) == before
            assert json.loads(path.read_bytes()) == settings


async def test_6113_existing_capacity_starts_one_comparison_before_history_access(configured, monkeypatch):
    app, history, calls, path = configured
    learner = app.ev_learning
    model = Consumption({}, 40, 18)
    model.predict(T - 5, [(T, 12, 4)])
    replay(model, events(sample(), MAPPING), T + 700)
    model.predict(T + 750, [(T + 1000, 10, 4)])
    # 6.1.13 already recalibrated to the correct capacity, retaining mixed scores.
    original = model.state
    del original["evaluation_capacity_kwh"]
    original["stats"]["legacy_fit"] = True
    assert original["pending"]
    fields = ("errors", "distance_error", "temperature_error", "weather_pairs")
    archived = {key: original["stats"][key] for key in fields}
    assert set(archived["errors"]) == {"forecast", "actual_distance", "retrospective"}
    app.store.put(learner.key, original)
    before = authority(app)
    async with aiohttp.ClientSession() as session:
        with monkeypatch.context() as patch:
            patch.setattr(app.store, "save_ev_learning", Mock(side_effect=StorageUnavailable("synthetic")))
            with pytest.raises(StorageUnavailable):
                await learner.update(session, T + 820)
        assert learner.load() == original
        await learner.update(session, T + 820)
        saved = learner.load()
        assert not calls and authority(app) == before
        assert saved["score_history"] == [{"capacity_kwh": None, **archived}]
        assert saved["stats"] == {k: v for k, v in original["stats"].items() if k not in fields}
        assert saved["pending"] == [] and saved["cursor"] == T + 700
        assert "errors" not in learner.status and "score_history" not in learner.status
        history.extend(frame(1000, True, 110, 86) + frame(1600, False, 120, 81))
        await learner.update(session, T + 1800)
        after = learner.load()
        assert after["stats"]["journeys"] == 2
        assert set(after["stats"]["errors"]) == {"retrospective"}
        assert after["stats"]["errors"]["retrospective"]["count"] == 1
        assert after["score_history"] == saved["score_history"]
        restarted = configured_application(path, app.store).ev_learning
        await restarted.update(session, T + 1800)
        assert restarted.load() == after


def test_capacity_change_replaces_pending_even_before_first_drive():
    model = Consumption({}, 46.8, 16)
    model.predict(T - 30, [(T, 10, 4)])
    assert model.pending
    model = Consumption(model.state, 43.6, 16)
    assert not model.pending and model.new_comparison
    model.predict(T - 10, [(T, 10, 4)])
    assert model.pending[0]["made"] == T - 10
    replay(model, events(sample(), MAPPING), T + 700)
    assert model.stats["errors"]["forecast"]["count"] == 1
    assert model.stats["errors"]["forecast"]["fixed"]["absolute"] == pytest.approx(.144)
    saved = deepcopy(model.state)
    Consumption(model.state, 43.6, 16)
    assert model.state == saved
    changed = Consumption(model.state, 46.8, 16)
    assert changed.new_comparison and "errors" not in changed.stats
    assert changed.state["score_history"] == [{"capacity_kwh": 43.6, **{
        k: saved["stats"][k] for k in ("errors", "distance_error", "temperature_error", "weather_pairs")
    }}]
    changed.predict(T + 750, [(T + 1000, 10, 4)])
    replay(changed, events(frame(1000, True, 110, 86) + frame(1600, False, 120, 81), MAPPING), T + 1700)
    assert changed.stats["journeys"] == 2
    assert changed.stats["errors"]["forecast"]["count"] == 1
    assert changed.stats["errors"]["forecast"]["fixed"]["absolute"] == pytest.approx(.74)
    assert changed.stats["errors"]["retrospective"]["count"] == 1


async def test_capacity_change_keeps_open_drive_but_retires_frozen_forecasts(configured):
    app, history, calls, path = configured
    model = Consumption({}, 50, 18)
    replay(model, events(sample(), MAPPING), T + 700)
    model.predict(T + 750, [(T + 1000, 10, 4), (T + 2300, 12, 4)])
    replay(model, events(frame(1000, True, 110, 86), MAPPING), T + 1050)
    assert model.state["drive"]["match"] and model.pending
    app.store.put(app.ev_learning.key, model.state)
    async with aiohttp.ClientSession() as session:
        await app.ev_learning.update(session, T + 1170)
        stored = app.ev_learning.load()
        assert not stored["pending"]
        assert stored["drive"] == {**model.state["drive"], "match": None}
        for key in ("cache", "cursor"):
            assert stored[key] == model.state[key]
        history.extend(frame(1600, False, 120, 81))
        await app.ev_learning.update(session, T + 1800)
        await app.ev_learning.update(session, T + 1900)
    stats = app.ev_learning.load()["stats"]
    assert stats["journeys"] == 2 and stats["kwh"] == 3.6
    assert set(stats["errors"]) == {"retrospective"}
    assert stats["errors"]["retrospective"]["count"] == 1
    assert stats["errors"]["retrospective"]["fixed"]["bias"] == pytest.approx(app.ev_learning.fixed / 10 - 2)


async def test_backfill_live_overlap_storage_failure_restart_and_diagnostics(configured, monkeypatch):
    app, history, calls, path = configured
    history.extend(sample())
    learner = app.ev_learning
    assert learner.subscription is not app.ha.subscription
    app.goals = (Goal("x", "Secret destination", NOW + timedelta(hours=1), kind="trip", distance_km=50),)
    before = authority(app)
    async with aiohttp.ClientSession() as session:
        while await learner.update(session, T + 300):
            assert len(calls) <= 12
        assert "drive" in learner.load()
        assert before == authority(app)
        restarted = configured_application(path, app.store)
        learner = restarted.ev_learning
        learner.subscription.ready = True
        learner.subscription.rows = {r["entity_id"]: r for r in history}
        learner.receive(set(learner.subscription.rows), NOW + timedelta(seconds=601))
        with monkeypatch.context() as patch:
            def failed(*args):
                raise StorageUnavailable("Synthetic failure")
            patch.setattr(app.store, "save_ev_learning", failed)
            with pytest.raises(StorageUnavailable):
                await learner.update(session, T + 900)
            assert "drive" in learner.load() and learner.buffer
        assert before == authority(app)
        await learner.update(session, T + 900)
        assert learner.status["journeys"] == 1
        assert not learner.buffer and before == authority(app)
        learner.buffer = events(history, MAPPING)
        await learner.update(session, T + 1000)
        assert learner.status["journeys"] == 1
        assert "forecast" not in learner.status["errors"]
        learner.buffer.extend(events(frame(1100, True, 110, 86) + frame(1300, False, 114, 84), MAPPING))
        await learner.update(session, T + 1600)
        assert learner.status["journeys"] == 2
        assert before == authority(app)
    app.ev_learning = learner
    app.now = lambda: NOW + timedelta(seconds=2000)
    app.start = AsyncMock()
    app.close = AsyncMock()
    async with TestClient(TestServer(create_web(app))) as client:
        response = await client.get("/api/diagnostics")
        status = (await response.json())["ev_learning"]
        assert status["journeys"] == 2
        for secret in ("SECRET", "destination", FORD, "cache", "bands", "pending", "cursor"):
            assert secret not in json.dumps(status)
        url = "/api/diagnostics/ev-learning/reset"
        assert (await client.post(url, json={"confirm": True})).status == 403
        response = await client.post(url, json={"confirm": True}, headers={"X-EnergyManager": "1"})
        assert response.status == 200 and not learner.load()["stats"]
        assert learner.load()["cursor"] == T + 2000
        assert before == authority(app)


async def test_same_routes_targets_and_control_with_and_without_learning(configured, tmp_path):
    app, history, calls, path = configured
    learner = app.ev_learning
    app.now = lambda: NOW - timedelta(minutes=10)
    app.ha = SyntheticHome()
    app.trips.router = SyntheticRoutes()
    async with connected_calendar(app):
        await app.trips.edit("save", drive(start=NOW.isoformat(), end=(NOW + timedelta(minutes=45)).isoformat()))
    await asyncio.gather(*app.protective_tasks)
    assert app.goals
    app.forecast.pv = SimpleNamespace(generated_at_utc=NOW - timedelta(minutes=15))
    app.forecast.air_series = SimpleNamespace(hours=[SimpleNamespace(period_end_local=NOW, temperature_c=8),
        SimpleNamespace(period_end_local=NOW + timedelta(hours=1), temperature_c=7)])
    assert learner.departures(T - 600) == [(T, 40, 7)]
    before = authority(app)
    routes = list(app.trips.router.calls)
    assert routes
    async with aiohttp.ClientSession() as session:
        while await learner.update(session, T - 600):
            assert len(calls) <= 12
        assert before == authority(app)
        history.extend(sample())
        await learner.update(session, T + 800)
        assert learner.status["errors"]["forecast"]["count"] == 1
        history.clear()
        for i in range(1, 52):
            km = 100 + i * 10
            history.extend(frame(i * 1000, True, km, 90) + frame(i * 1000 + 600, False, km + 10, 86))
        await learner.update(session, T + 53000)
        assert learner.status["journeys"] == 52 and learner.status["errors"]["forecast"]["count"] == 1
        assert before == authority(app)
    assert app.trips.router.calls == routes
    await app.trips.refresh_routes()
    assert routes == app.trips.router.calls
    assert before == authority(app)
    control_store = open_store(tmp_path / "without-learning")
    try:
        control = configured_application(path, control_store)
        control.ev_learning = None
        control.now = app.now
        control.ha = SyntheticHome()
        control.trips.router = SyntheticRoutes()
        async with connected_calendar(control):
            await control.trips.edit("save", drive(start=NOW.isoformat(), end=(NOW + timedelta(minutes=45)).isoformat()))
        await asyncio.gather(*control.protective_tasks)
        await control.trips.refresh_routes()
        assert routes == control.trips.router.calls
        assert control.current_command == app.current_command
        assert control.goals[0].target(control.snapshot.capabilities, control.policy) == app.goals[0].target(
            app.snapshot.capabilities, app.policy)
    finally:
        control_store.close()
