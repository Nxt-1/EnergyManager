"""Offline archive regressions, including gaps, bounded payloads and worker isolation."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from threading import Event

import pytest
from aiohttp.test_utils import TestClient, TestServer

from energymanager.domain import json_data
from energymanager.energy import measurements
from energymanager.graph_history import graph_history
from energymanager.service import Application
from energymanager.store import Store
from energymanager.web import create_web
from test_first_slice import tiny


def archive(store, start, end, now=None, points=100, demo=False):
    return graph_history(store.path, start, end, now or end, points, 30, 60, 14, demo)


def test_history_loads_beyond_ring_buffer_and_bounds_output_without_hiding_peak(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    at = datetime(2026, 10, 20, tzinfo=UTC)
    for second in range(7201):
        sample = replace(tiny().observation, at=at + timedelta(seconds=second),
                         house_kw=100 if second == 123 else 0.4)
        store.event("measurement", sample)
    # The range is days old; no in-memory Application history is involved.
    result = archive(store, at, at + timedelta(hours=2), at + timedelta(days=4))
    assert result["sample_count"] == 7201
    assert all(len(series) <= 100 for series in result["series"].values())
    assert max(value for _, value in result["series"]["house"] if value is not None) == 100000
    assert result["series"]["house"][0][0] == at.timestamp() * 1000
    assert result["series"]["house"][-1][0] == (at + timedelta(hours=2)).timestamp() * 1000
    plan = store.connection.execute(
        "EXPLAIN QUERY PLAN SELECT body FROM events WHERE kind='measurement' "
        "AND julianday(json_extract(body,'$.at')) BETWEEN julianday(?) AND julianday(?) "
        "ORDER BY julianday(json_extract(body,'$.at')), sequence", (at.isoformat(), at.isoformat())
    ).fetchall()
    assert any("SEARCH" in row[3] and "measurement_time" in row[3] for row in plan)
    store.close()


def test_history_preserves_quality_gaps_unknown_ev_and_recorded_capacities(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    at = datetime(2026, 10, 24, tzinfo=UTC)
    sample = tiny().observation
    for second in (0, 5, 10, 20, 60, 65, 70):
        observation = replace(sample, at=at + timedelta(seconds=second), ev_state_known=second != 65,
                              quality="SYNTHETIC" if second == 20 else "measured")
        store.event("measurement", {**json_data(observation), "ev_capacity_kwh": 48, "ess_capacity_kwh": 7})
    result = archive(store, at, at + timedelta(seconds=100), points=400)
    assert result["capacity_fallback"] is False
    ev = dict(result["series"]["ev_soc"])
    assert ev[at.timestamp() * 1000] == 50
    assert ev[(at + timedelta(seconds=65)).timestamp() * 1000] is None
    assert any(value is None for _, value in result["series"]["house"])
    assert all(value is None or value == 400 for _, value in result["series"]["house"])
    # Every outage must lift the pen before subsequent readings, including within one bucket.
    coarse = archive(store, at, at + timedelta(hours=1))
    assert [value for _, value in coarse["series"]["house"]] == [400, 400, None, 400, 400, None]
    demo = archive(store, at, at + timedelta(seconds=100), points=400, demo=True)
    assert demo["sample_count"] == 1
    store.close()


def test_independent_power_and_local_house_gap_in_same_archive_bucket(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    at = datetime(2026, 10, 24, tzinfo=UTC)
    for second, house in [(0, .4), (5, None), (10, .6)]:
        instant = at + timedelta(seconds=second)
        store.event("measurement", {
            "at": instant, "source_readings": {"ess_kw": {"entity_id": "sensor.synthetic_ess", "reported_at": instant}},
            "quality": "unknown" if house is None else "measured",
            "house_kw": house, "grid_import_kw": .6, "grid_export_kw": 0,
            "ess_power_kw": 1, "ev_power_kw": 2, "pv_ac_kw": .4, "pv_dc_kw": .2,
        })
    result = archive(store, at, at + timedelta(minutes=5), at + timedelta(seconds=10))
    assert [value for _, value in result["series"]["house"]] == [400, None, 600]
    for key, expected in (("grid", 600), ("solar", 600), ("ess", 1000), ("ev", 2000)):
        assert [value for _, value in result["series"][key]] == pytest.approx([expected, expected])
    store.close()


def test_history_returns_empty_future_and_missing_ranges_and_rejects_unbounded_queries(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    at = datetime(2026, 10, 24, tzinfo=UTC)
    assert all(not rows for rows in archive(store, at, at + timedelta(days=1), at)["series"].values())
    with pytest.raises(ValueError, match="eight"):
        archive(store, at, at + timedelta(days=9))
    with pytest.raises(ValueError, match="points"):
        archive(store, at, at + timedelta(days=1), points=10000)
    store.event("measurement", replace(tiny().observation, at=at))
    with pytest.raises(TimeoutError):
        list(measurements(store.path, at, at + timedelta(hours=1), timeout_seconds=1e-9))
    store.close()


async def test_history_api_is_validated_and_worker_does_not_block_state(tmp_path, monkeypatch):
    from energymanager import web as module

    store = Store(tmp_path / "synthetic.sqlite")
    application = Application(store, snapshot=tiny())
    at = application.now()
    store.event("measurement", replace(application.observation, quality="SYNTHETIC"))
    query = {"start": (at - timedelta(hours=6)).isoformat(), "end": at.isoformat()}
    async with TestClient(TestServer(create_web(application))) as client:
        response = await client.get("/api/history", params=query)
        assert response.status == 200
        assert response.headers["Cache-Control"] == "no-store"
        assert (await response.json())["sample_count"] == 1
        for invalid in ({}, {**query, "points": "nan"}, {**query, "points": "0"},
                        {**query, "start": "2026-10-24T00:00"}):
            assert (await client.get("/api/history", params=invalid)).status == 400
        assert (await client.get("/api/history", params=query, headers={"Host": "outside.test"})).status == 403
        started = asyncio.Event()
        release = Event()
        loop = asyncio.get_running_loop()
        original = module.graph_history

        def held_read(*args):
            loop.call_soon_threadsafe(started.set)
            assert release.wait(timeout=5)
            return original(*args)

        monkeypatch.setattr(module, "graph_history", held_read)
        pending = asyncio.create_task(client.get("/api/history", params=query))
        try:
            async with asyncio.timeout(2):
                await started.wait()
                assert (await client.get("/api/state")).status == 200
        finally:
            release.set()
            await pending
        def timed_out(*args):
            raise TimeoutError("SYNTHETIC query deadline")

        monkeypatch.setattr(module, "graph_history", timed_out)
        response = await client.get("/api/history", params=query)
        assert response.status == 503
        assert "unavailable" in (await response.json())["error"]
    store.close()


def test_monthly_peak_keeps_exact_steps_reset_zero_and_independent_missing_values(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    at = datetime(2026, 10, 31, 22, 59, tzinfo=UTC)
    for second, value in ((0, 3.5), (10, 3.5), (17, 4), (21, 4.1), (60, 0), (70, 1.2), (80, None), (90, 2.7)):
        store.event("measurement", {"at": at + timedelta(seconds=second), "quality": "unknown",
                    "monthly_peak_valid": value is not None, "monthly_peak_kw": value})
    result = archive(store, at + timedelta(seconds=5), at + timedelta(seconds=100), points=400)
    points = dict(result["series"]["monthly_peak"])
    assert points[(at + timedelta(seconds=5)).timestamp() * 1000] == 3500
    assert points[(at + timedelta(seconds=17)).timestamp() * 1000] == 4000
    assert points[(at + timedelta(seconds=21)).timestamp() * 1000] == 4100
    assert points[(at + timedelta(seconds=60)).timestamp() * 1000] == 0
    assert points[(at + timedelta(seconds=70)).timestamp() * 1000] == 1200
    assert points[(at + timedelta(seconds=80)).timestamp() * 1000] is None
    assert points[(at + timedelta(seconds=90)).timestamp() * 1000] == 2700
    assert points[(at + timedelta(seconds=100)).timestamp() * 1000] == 2700
    assert all(value is None for _, value in result["series"]["house"])
    assert all(value is None for _, value in archive(store, at, at + timedelta(seconds=100), demo=True)["series"]["monthly_peak"])
    store.close()


def test_peak_history_coarse_buckets_never_shift_or_invent_steps_and_gaps(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    at = datetime(2026, 11, 7, tzinfo=UTC)
    for second in range(120):
        store.event("measurement", {"at": at + timedelta(seconds=second), "quality": "measured",
                                   "monthly_peak_kw": second / 10})
    result = archive(store, at, at + timedelta(hours=1))
    assert len(result["series"]["monthly_peak"]) <= 100
    assert result["series"]["monthly_peak"][0][1] is None  # Overloaded bucket stays unknown.
    store.close()
