"""Synthetic Elia publications. The opt-in integration case creates a disposable loopback database."""

import io
import json
import os
from datetime import date, timedelta
from urllib.error import HTTPError
from uuid import uuid4

import psycopg
import pytest

from energymanager import elia, market
from energymanager.configuration import configured_application, create_configuration_if_missing
from energymanager.forecasts import demo_snapshot
from energymanager.postgres import PostgresSession, PostgresStore


def auction(day, source="auctionresultsqh"):
    start, end = elia.bounds(day)
    spacing = elia.HOUR if source == "auctionresults" else elia.QUARTER
    return [{"dateTime": (start + i * spacing).isoformat(), "price": -12.34, "isVisible": True}
            for i in range((end - start) // spacing)]


@pytest.mark.parametrize("day,expected", [
    ("2023-03-26", 23), ("2023-10-29", 25), ("2025-09-30", 24), ("2025-10-01", 96),
    ("2026-03-29", 92), ("2026-10-25", 100)])
def test_auction_resolution(day, expected):
    day = date.fromisoformat(day)
    source = elia.dataset("price", day, False)
    raw = auction(day, source)
    result = elia.parse(source, day, raw)
    assert len(result.rows) == expected and not result.missing
    assert result.rows[0]["payload"]["price"] == -12.34
    assert result.rows[-1]["minutes"] == (60 if expected <= 25 else 15)
    raw.pop()
    assert elia.parse(source, day, raw).missing == 1


def test_repeated_prices_and_bad_clock_change_data():
    day = date(2025, 9, 30)
    raw = auction(day)
    raw[3]["price"] = 6
    raw[4]["isVisible"] = False
    assert elia.parse("auctionresultsqh", day, raw).missing == 2
    day = date(2026, 3, 29)
    raw = auction(day)
    raw.append(dict(raw[0], dateTime=elia.bounds(day)[1].isoformat()))
    raw.append(dict(raw[1], price=5))
    result = elia.parse("auctionresultsqh", day, raw)
    assert (result.missing, result.anomalies, len(result.rows)) == (1, 2, 91)


def forecast(day, source, value=10):
    row = {"datetime": elia.bounds(day)[0].isoformat(), "mostrecentforecast": value,
           "dayaheadforecast": 8, "mostrecentconfidence10": 3, "mostrecentconfidence90": 17,
           elia.ACTUAL[source]: None if source in elia.LIVE.values() else 9}
    row["dayplustenforecast" if source in ("ods210", "ods209") else "weekaheadforecast"] = 4
    if source in ("ods209", "ods210", "ods032"):
        row["region"] = "Belgium"
        if source != "ods032":
            row["gridconnectiontype"] = "Total"
    if source in ("ods086", "ods031"):
        row.update(region="Federal", offshoreonshore="Offshore", gridconnectiontype="Elia")
    return row


def test_solar_cutover_wind_dimensions_and_validation():
    for day, source in ((date(2026, 10, 25), "ods032"), (date(2026, 10, 26), "ods209")):
        assert elia.dataset("solar", day, False) == source
        row = forecast(day, source)
        payload = elia.parse(source, day, [row]).rows[0]["payload"]
        assert ("dayplustenforecast" in payload) == (source == "ods209")
        assert payload["mostrecentconfidence90"] == 17
    row = forecast(day, "ods086")
    second = dict(row, region="Flanders", offshoreonshore="Onshore", gridconnectiontype="DSO")
    assert len(elia.parse("ods086", day, [row, row, second]).rows) == 2
    for invalid in [dict(row, resolutioncode="PT1H"), dict(row, realtime=float("nan")),
                    dict(row, mostrecentforecast="2"), dict(row, datetime="2026-10-26T00:00:00")]:
        with pytest.raises(ValueError):
            elia.parse("ods086", day, [invalid])


def test_provider_failures(monkeypatch):
    def limited(*args, **kwargs):
        raise HTTPError("synthetic", 429, "slow down", {"Retry-After": "123"}, None)

    monkeypatch.setattr(elia, "urlopen", limited)
    with pytest.raises(elia.RateLimit) as error:
        elia.fetch("synthetic")
    assert error.value.seconds == 123
    response = io.BytesIO(b'{"error":"unavailable"}')
    response.headers = {}
    monkeypatch.setattr(elia, "urlopen", lambda *a, **k: response)
    with pytest.raises(ValueError):
        elia.fetch("synthetic")


@pytest.fixture
def database():
    port = os.getenv("EM_SYNTHETIC_PG_PORT")
    if not port:
        pytest.skip("Set EM_SYNTHETIC_PG_PORT on the isolated local PostgreSQL fixture")
    name = "synthetic_market_" + uuid4().hex
    params = dict(host="127.0.0.1", port=int(port), user="fixture", autocommit=True)
    with psycopg.connect(dbname="postgres", **params) as admin:
        admin.execute(psycopg.sql.SQL("CREATE DATABASE {}").format(psycopg.sql.Identifier(name)))
        try:
            with psycopg.connect(dbname=name, **params) as conn:
                conn.execute("""
                    CREATE SCHEMA energy_manager;
                    CREATE SCHEMA energy_analysis;
                    CREATE SCHEMA ha_recorder;
                    CREATE TABLE ha_recorder.states_meta (entity_id text,metadata_id int);
                    CREATE TABLE ha_recorder.states (last_updated_ts float,state_id bigint,state text,
                                                      metadata_id int,attributes_id int);
                    CREATE TABLE ha_recorder.state_attributes (attributes_id int,shared_attrs text);
                """)
            yield f"host=127.0.0.1 port={int(port)} user=fixture dbname={name}"
        finally:
            admin.execute(psycopg.sql.SQL("DROP DATABASE {} WITH (FORCE)").format(psycopg.sql.Identifier(name)))


def test_postgres_replay_and_recovery(database, tmp_path, monkeypatch):
    day = date(2026, 10, 27)
    start, end = elia.bounds(day)
    store = PostgresStore(database, tmp_path / "synthetic")
    db = PostgresSession(database, 5)
    config = tmp_path / "synthetic.json"
    create_configuration_if_missing(config)
    settings = json.loads(config.read_text(encoding="utf-8"))
    settings["measurements"].update(heat_pump_kw="sensor.pump", heat_pump_kwh="sensor.heat")
    config.write_text(json.dumps(settings), encoding="utf-8")
    app = configured_application(config, store, addon=True)
    assert store.market and not store.market.workers
    app.ha.subscribed = True
    app.configure_input_entities()
    assert {"sensor.pump", "sensor.heat"}.isdisjoint(app.ha.subscription.entities)
    assert not app.archive_meters
    market.migrate(db)
    market.schedule(db, day)
    collector = market.Collector(database)
    raw = auction(day)
    monkeypatch.setattr(elia, "fetch", lambda url: raw)
    assert collector.collect(db, "price", day, "current")["changed"] == 96
    assert collector.collect(db, "price", day, "current")["changed"] == 0
    for stream, source in elia.LIVE.items():
        raw = [forecast(day, source)]
        assert collector.collect(db, stream, day, "current")["changed"] == 1
    snapshot = demo_snapshot(start=start, hours=30)
    store.record(snapshot, {"id": "synthetic"}, "rejected")
    cutoff, frozen = db.execute("SELECT recorded_at,decision_input FROM energy_analysis.decisions_v1").fetchone()
    assert frozen["capabilities"]["ess_capacity_kwh"] and frozen["goals"] and frozen["policy"]["billing_floor_kw"]
    assert db.execute("SELECT house_kw,pv_ac_kw FROM energy_analysis.forecasts_v1 WHERE forecast_id=?",
                      (snapshot.forecast_id,)).fetchall()
    raw = auction(day)
    raw[0]["price"] = -5
    assert collector.collect(db, "price", day, "current")["changed"] == 1
    corrected = db.execute("SELECT clock_timestamp()").fetchone()[0]
    raw[0]["price"] = -12.34
    assert collector.collect(db, "price", day, "current")["changed"] == 1
    raw = [forecast(day, "ods002", 22)]
    assert collector.collect(db, "load", day, "current")["changed"] == 1
    raw = [forecast(day, "ods001", 7)]
    collector.collect(db, "load", day, "backfill")

    def as_of(at):
        return dict(db.execute("SELECT dataset,payload FROM energy_analysis.market_v1(?,?,?) WHERE starts_at=?",
                               (start, end, at, start)).fetchall())

    then = as_of(cutoff)
    assert set(then) == {"ods002", "ods086", "ods210", "auctionresultsqh"}
    assert then["auctionresultsqh"]["price"] == -12.34 and then["ods002"]["mostrecentforecast"] == 10
    assert as_of(corrected)["auctionresultsqh"]["price"] == -5
    final = as_of("infinity")
    assert final["ods001"]["totalload"] == 9 and final["ods002"]["mostrecentforecast"] == 22
    assert final["auctionresultsqh"]["price"] == -12.34
    previous = day - timedelta(days=1)
    assert market.next_day(db, "price", day) == (previous, "backfill")
    assert market.next_day(db, "price", day, [previous]) == (previous - timedelta(days=1), "backfill")
    raw = auction(previous)[:-1]
    market.save(db, "price", previous, "backfill", elia.parse("auctionresultsqh", previous, raw), start)
    db.close()
    db = PostgresSession(database, 5)
    market.migrate(db)
    market.schedule(db, day)
    assert market.next_day(db, "price", day)[0] < previous
    assert market.coverage(db, "price")["missing"] == 1
    raw = auction(previous)
    assert collector.collect(db, "price", previous, "reconcile")["changed"] == 1
    assert not market.coverage(db, "price")["missing"]
    store.event("measurement", {"at": start, "grid_import_kw": 2, "grid_export_kw": 0, "quality": "SYNTHETIC"})
    store.event("meter_readings", {"at": start, "source_readings": {"grid_import_kwh": {"value": 42}}})
    store.close()
    assert db.execute("SELECT readings FROM energy_analysis.meters_v1").fetchone()[0]["grid_import_kwh"]["value"] == 42
    assert json.loads(db.execute("SELECT body FROM events WHERE kind='measurement'").fetchone()[0])["grid_import_kw"] == 2
    db.close()


def test_synthetic_current_worker_backoff_and_isolation(monkeypatch):
    collector = market.Collector("unused")
    calls = []

    def step(db, stream, day, capture):
        calls.append(stream)
        if len(calls) == 1:
            raise elia.RateLimit("120")
        if stream == "load":
            raise market.StorageUnavailable("synthetic private DSN")
        collector.stop.set()
        return {"state": "complete"}

    monkeypatch.setattr(market, "migrate", lambda db: None)
    monkeypatch.setattr(collector, "collect", step)
    monkeypatch.setattr(collector.stop, "wait", lambda seconds: None)
    collector.run(True)
    assert calls == ["price", "load", "wind"]
    assert collector.status["current_tomorrow"]["state"] == "retry"
    assert collector.status["current_load"]["error"] == "StorageUnavailable"
    assert "private" not in str(collector.status)
    assert collector.status["current_wind"]["state"] == "complete"


def test_heat_pump_units_archive_independent_changes(database, tmp_path):
    config = tmp_path / "synthetic.json"
    create_configuration_if_missing(config)
    settings = json.loads(config.read_bytes())
    samples = {"heat_pump_indoor_kw": ("0", "W"), "heat_pump_outdoor_kw": ("1.6", "kW")}
    retired = {"heat_pump_kw", "heat_pump_kwh", "heat_pump_indoor_kwh", "heat_pump_outdoor_kwh"}
    settings["measurements"].update({key: f"sensor.{key}" for key in retired})
    meters = {key: f"sensor.{key}" for key in samples}
    settings["measurements"].update(meters)
    config.write_text(json.dumps(settings), encoding="utf-8")
    at = elia.bounds(date(2026, 12, 19))[0]
    store = PostgresStore(database, tmp_path / "synthetic")
    old_readings = {"heat_pump_kwh": {"value": 89, "entity_id": "sensor.heat_pump_kwh"}}
    try:
        store.event("meter_readings", {"at": at - timedelta(days=1), "source_readings": old_readings})
        market.migrate(store.connection)
        app = configured_application(config, store, addon=True)
        app.ha.subscribed = app.ha.subscription.ready = True
        app.configure_input_entities()
        subscription = app.ha.subscription
        assert set(meters.values()) <= subscription.entities
        assert app.archive_meters == meters
        assert {f"sensor.{key}" for key in retired}.isdisjoint(subscription.entities)
        assert not meters.keys() & app.ha.entities.keys()
        for key, (state, unit) in samples.items():
            subscription.rows[meters[key]] = {"state": state, "last_updated": at,
                                              "attributes": {"unit_of_measurement": unit}}
        app.inputs_changed(set(meters.values()), at)
        subscription.rows[meters["heat_pump_indoor_kw"]]["state"] = "unavailable"
        subscription.rows[meters["heat_pump_outdoor_kw"]]["state"] = "2"
        app.inputs_changed({meters["heat_pump_indoor_kw"], meters["heat_pump_outdoor_kw"]}, at + timedelta(seconds=1))
        assert not app.control_changed.is_set()
    finally:
        store.close()
    db = PostgresSession(database, 5)
    try:
        previous, first, second = [row[0] for row in db.execute(
            "SELECT readings FROM energy_analysis.meters_v1 ORDER BY event_id").fetchall()]
        assert previous == old_readings
        assert {k: v["entity_id"] for k, v in first.items()} == meters
        assert {k: v["value"] for k, v in first.items()} == {
            "heat_pump_indoor_kw": 0, "heat_pump_outdoor_kw": 1.6}
        assert set(second) == {"heat_pump_indoor_kw", "heat_pump_outdoor_kw"}
        assert second["heat_pump_indoor_kw"]["error"] and second["heat_pump_indoor_kw"]["value"] is None
        assert second["heat_pump_outdoor_kw"]["value"] == 2
        assert second["heat_pump_outdoor_kw"]["reported_at"] == at.isoformat()
        assert second["heat_pump_outdoor_kw"]["received_at"] == (at + timedelta(seconds=1)).isoformat()
    finally:
        db.close()


async def test_synthetic_market_settings_are_independent_and_revisioned(tmp_path):
    from aiohttp.test_utils import TestClient, TestServer

    from energymanager.market_view import PRESET, TARIFF_KEY
    from energymanager.service import Application
    from energymanager.store import Store
    from energymanager.web import create_web

    store = Store(tmp_path / "synthetic.sqlite")
    application = Application(store)
    policy, revision = application.policy, application.revision

    async def noop():
        pass

    application.start = application.close = noop
    headers = {"X-EnergyManager": "1"}
    async with TestClient(TestServer(create_web(application))) as client:
        result = await (await client.get("/api/market")).json()
        assert not result["enabled"] and not result["days"]
        assert result["tariff"]["values"] == PRESET
        assert (await client.get("/api/market?day=2050-01-01")).status == 400
        assert (await client.get("/api/diagnostics/meters")).status == 404
        assert (await client.get("/market.js")).status == 200
        path = "/api/market/tariff"
        change = {"revision": 0, "values": {**PRESET, "margin": 1.25}}
        assert (await client.post(path, json=change)).status == 403
        for invalid in ({}, {**PRESET, "vat": 101}, {**PRESET, "excise": True}, {**PRESET, "extra": 0}):
            assert (await client.post(path, json={"values": invalid, "revision": 0}, headers=headers)).status == 400
        saved = await (await client.post(path, json=change, headers=headers)).json()
        assert saved["revision"] == 1 and saved["values"] == change["values"] and saved["saved_at"]
        assert (await client.post(path, json=change, headers=headers)).status == 400
        assert (await client.post(path, json={"values": PRESET, "revision": 1}, headers=headers)).status == 200
        assert (await (await client.get("/api/market")).json())["tariff"]["revision"] == 2
        records = store.get(TARIFF_KEY)
        assert [r["values"] for r in records] == [change["values"], PRESET]
        assert all(r["saved_at"] for r in records)
        assert application.policy == policy and application.revision == revision


def test_synthetic_market_display_archive(database, tmp_path):
    from datetime import UTC, datetime

    from energymanager.market_view import PRESET, market_view, meter_evidence, save_tariff

    store = PostgresStore(database, tmp_path / "synthetic")
    store.enable_market()
    try:
        db = store.connection
        market.migrate(db)
        day = date(2025, 9, 30)
        for delivery in (day, day + elia.DAY, date(2026, 3, 29), date(2026, 10, 25)):
            raw = auction(delivery)[:-1]
            market.save(db, "price", delivery, "current", elia.parse("auctionresultsqh", delivery, raw),
                        datetime.now(UTC))
        raw[0]["price"] = 0
        market.save(db, "price", delivery, "current", elia.parse("auctionresultsqh", delivery, raw),
                    datetime.now(UTC))
        now = datetime.now(UTC) + timedelta(days=365)
        saved = save_tariff(store, {"values": {**PRESET, "vat": 9}, "revision": 0}, now)
        historical = market_view(store, now, str(day))
        assert historical["tariff"] == saved
        hourly, quarters = historical["days"]
        assert hourly["minutes"] == 60 and hourly["eur_mwh"] == [-12.34] * 23 + [None]
        assert quarters["minutes"] == 15 and quarters["eur_mwh"] == [-12.34] * 95 + [None]
        assert len(market_view(store, now, "2026-03-29")["days"][0]["eur_mwh"]) == 92
        assert market_view(store, now, "2026-10-25")["days"][0]["eur_mwh"] == [0] + [-12.34] * 98 + [None]
        mappings = {"grid_import_kwh": "sensor.p1", "heat_pump_outdoor_kw": "sensor.outdoor",
                    "grid_export_kwh": "sensor.missing", "heat_pump_kw": "sensor.retired"}
        for entity, value in [("sensor.p1", 42), ("sensor.old", 99)]:
            readings = {"grid_import_kwh": {"entity_id": entity, "value": value},
                        "heat_pump_outdoor_kw": {"entity_id": "sensor.outdoor", "value": 0}}
            db.execute("INSERT INTO events(at,kind,body) VALUES (?, 'meter_readings', ?)",
                       (now, json.dumps({"source_readings": readings})))
        meters = meter_evidence(store, mappings)["meters"]
        assert len(meters) == 3 and meters[0]["reading"]["value"] == 42
        assert meters[0]["recorded_at"] == now.isoformat()
        assert meters[1]["recorded_at"] is None and meters[2]["reading"]["value"] == 0
    finally:
        store.close()
