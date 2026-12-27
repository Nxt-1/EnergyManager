"""Deterministic archive fixtures; no installation database or HA access."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
import sqlite3

import pytest
from aiohttp.test_utils import TestClient, TestServer

from energymanager.domain import encode
from energymanager.energy import daily_energy
from energymanager.service import Application
from energymanager.store import Store
from energymanager.web import create_web
from test_first_slice import tiny


def test_daily_energy_uses_legacy_archive_and_survives_restart(tmp_path):
    path = tmp_path / "synthetic.sqlite"
    start = datetime(2026, 10, 23, 22, tzinfo=UTC)  # Brussels midnight.
    observation = replace(tiny().observation, at=start, house_kw=2, pv_ac_kw=1,
                          pv_dc_kw=0.5, ev_power_kw=3, ess_power_kw=-1)
    # Existing releases already wrote these events. Creating the index must include them.
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE events (sequence INTEGER PRIMARY KEY, at TEXT, kind TEXT, body TEXT)")
        for seconds in range(-5, 61, 5):
            sample = replace(observation, at=start + timedelta(seconds=seconds))
            for _ in range(5):
                connection.execute("INSERT INTO events(at,kind,body) VALUES (?, 'measurement',?)",
                                   (start.isoformat(), encode(sample)))
    store = Store(path)
    store.close()
    result = daily_energy(path, start + timedelta(seconds=60), "Europe/Brussels", 30, False)
    assert not result["partial"]
    assert result["covered_seconds"] == 60
    assert result["kwh"]["import"] is None
    assert result["kwh"]["solar"] == pytest.approx(1.5 / 60)
    assert result["kwh"]["ess_charge"] == pytest.approx(1 / 60)
    assert result["kwh"]["ev"] == pytest.approx(3 / 60)
    assert result["kwh"]["export"] is None
    assert result["kwh"]["ess_discharge"] == 0


def test_signed_ev_measurement_keeps_other_energy_coverage_without_grid_integration(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    start = datetime(2026, 10, 27, tzinfo=UTC)
    for seconds, power in ((0, -.035), (5, 1.38), (10, 1.38)):
        store.event("measurement", replace(tiny().observation, at=start + timedelta(seconds=seconds),
                    ev_power_kw=power))
    result = daily_energy(store.path, start + timedelta(seconds=10), "UTC", 30, False)
    assert result["covered_seconds"] == 10 and not result["partial"]
    assert result["kwh"]["ev"] == pytest.approx((-.035 + 1.38) * 5 / 3600)
    assert result["kwh"]["house"] == pytest.approx(.4 * 10 / 3600)
    assert result["kwh"]["import"] is None
    store.close()


def test_daily_energy_leaves_out_gaps_invalid_and_synthetic_measurements(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    start = datetime(2026, 10, 24, 0, tzinfo=UTC)
    observation = replace(tiny().observation, at=start, house_kw=0.5, pv_ac_kw=2, ess_power_kw=1)
    for seconds, quality in ((0, "measured"), (10, "unknown"), (20, "SYNTHETIC"), (30, "measured")):
        store.event("measurement", replace(observation, at=start + timedelta(seconds=seconds), quality=quality))
    store.event("measurement", replace(observation, quality="unknown"))  # Cached failure must not erase read.
    result = daily_energy(store.path, start + timedelta(seconds=100), "UTC", 30, False)
    assert result["partial"]
    assert result["covered_seconds"] == 40
    assert result["kwh"]["export"] is None
    assert result["kwh"]["ess_discharge"] == pytest.approx(40 / 3600)
    demo = daily_energy(store.path, start + timedelta(seconds=100), "UTC", 30, True)
    assert demo["covered_seconds"] == 10
    store.close()


@pytest.mark.parametrize(("date", "hours"), [("2026-03-30", 23), ("2026-10-26", 25)])
def test_local_day_handles_dst_and_missing_data(tmp_path, date, hours):
    from zoneinfo import ZoneInfo

    store = Store(tmp_path / "synthetic.sqlite")
    end = datetime.fromisoformat(date).replace(tzinfo=ZoneInfo("Europe/Brussels"))
    now = end.astimezone(UTC) - timedelta(seconds=1)
    result = daily_energy(store.path, now, "Europe/Brussels", 30, False)
    assert result["elapsed_seconds"] == hours * 3600 - 1
    assert result["partial"] and result["kwh"] is None
    store.close()


def test_live_partial_frames_preserve_independent_readings_and_true_zero(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    start = datetime(2026, 12, 27, tzinfo=UTC)
    frame = {"quality": "unknown", "source_readings": {"pv_ac_kw": {"entity_id": "sensor.synthetic_ac"}},
             "house_kw": None, "pv_ac_kw": 1.5, "pv_dc_kw": 0, "ev_power_kw": -.014, "ess_power_kw": -2}
    store.event("measurement", {**frame, "at": start})
    store.event("measurement", {**frame, "at": start + timedelta(seconds=10), "quality": "measured",
                                "house_kw": -1, "pv_dc_kw": False, "ess_power_kw": 1})
    store.event("measurement", {**frame, "at": start + timedelta(seconds=20), "quality": "SYNTHETIC"})
    store.close()
    result = daily_energy(store.path, start + timedelta(seconds=20), "UTC", 30, False)
    channels = result["channels"]
    assert result["partial"] and result["covered_seconds"] == 0
    assert channels["house"]["kwh"] is None and channels["house"]["as_of"] is None
    assert channels["solar_ac"]["kwh"] == pytest.approx(1.5 * 20 / 3600)
    assert not channels["solar_ac"]["partial"]
    assert channels["solar_dc"] == {"kwh": 0, "covered_seconds": 10, "partial": True,
                                     "as_of": (start + timedelta(seconds=10)).isoformat()}
    assert channels["solar"]["covered_seconds"] == 10
    assert result["kwh"]["ev"] == pytest.approx(-.014 * 20 / 3600)
    assert result["kwh"]["ess_charge"] == pytest.approx(2 * 10 / 3600)
    assert result["kwh"]["ess_discharge"] == pytest.approx(10 / 3600)
    assert not any(channels[name]["partial"] for name in ("ev", "ess_charge", "ess_discharge"))
    demo = daily_energy(store.path, start + timedelta(seconds=25), "UTC", 30, True)
    assert demo["channels"]["solar_ac"]["covered_seconds"] == 5


def test_incremental_replays_only_recent_samples_and_matches_restart(tmp_path, monkeypatch):
    from energymanager import energy

    store = Store(tmp_path / "synthetic.sqlite")
    start = datetime(2026, 12, 27, tzinfo=UTC)
    base = replace(tiny().observation, house_kw=1)
    for second in (-5, 5, 10, 15, 20, 25, 30, 35, 40, 50, 60):
        sample = replace(base, at=start + timedelta(seconds=second))
        store.event("measurement", sample)
        store.event("measurement", replace(sample, quality="unknown"))
    calls = []
    original = energy.measurements

    def track(path, left, right, **kwargs):
        calls.append(left)
        yield from original(path, left, right, **kwargs)

    monkeypatch.setattr(energy, "measurements", track)
    monkeypatch.setattr(energy, "DAILY_BATCH_SECONDS", 0)
    checkpoint = energy.PowerTotals()
    first = daily_energy(store, start + timedelta(seconds=65), "UTC", 30, False, checkpoint)
    assert len(calls) >= 4
    assert first["covered_seconds"] == 65 and first["kwh"]["house"] == pytest.approx(65 / 3600)
    # A late change inside the last read and a new observation both alter the open interval.
    for second in (45, 62):
        store.event("measurement", replace(base, at=start + timedelta(seconds=second), house_kw=3))
    calls.clear()
    end = start + timedelta(seconds=100)
    updated = daily_energy(store, end, "UTC", 30, False, checkpoint)
    assert min(calls) == start + timedelta(seconds=35)
    assert updated["covered_seconds"] == 92
    assert updated["kwh"]["house"] == pytest.approx((92 + 2 * (5 + 30)) / 3600)
    assert updated["channels"]["house"]["as_of"] == (start + timedelta(seconds=92)).isoformat()
    store.close()
    monkeypatch.undo()
    assert daily_energy(store.path, end, "UTC", 30, False) == updated


async def test_daily_energy_endpoint_is_read_only_and_protected(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    application = Application(store, snapshot=tiny())
    store.event("measurement", replace(application.observation, quality="SYNTHETIC"))
    async with TestClient(TestServer(create_web(application))) as client:
        response = await client.get("/api/daily-energy")
        assert response.status == 200
        assert response.headers["Cache-Control"] == "no-store"
        result = await response.json()
        assert result["source"] == "P1 cumulative energy counters; other channels: SYNTHETIC power integration"
        assert result["kwh"]["import"] is None and result["kwh"]["export"] is None
        assert result["kwh"]["house"] >= 0
        response = await client.get("/api/daily-energy", headers={"Host": "outside.test"})
        assert response.status == 403
        assert (await client.post("/api/daily-energy", json={}, headers={"X-EnergyManager": "1"})).status == 405
    store.close()
