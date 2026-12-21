"""Synthetic washer traces, fake clock and isolated SQLite. No device or HA access."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from energymanager.appliance_profiles import ApplianceProfiles
from energymanager.store import Store
from test_first_slice import tiny


START = datetime(2026, 12, 1, tzinfo=UTC)
PROGRAM = "washing_machine/whites_60"
SPIN = 2400


@pytest.fixture
def recorder(tmp_path):
    store = Store(tmp_path / "synthetic-washer.sqlite")
    profiles = ApplianceProfiles(SimpleNamespace(store=store, demo=False, ha=object(), now=lambda: START))
    profiles.configure(dict(revision=1, machine="washing_machine", entity_id="sensor.synthetic_washer",
                            start_threshold_w=10, idle_timeout_minutes=1))
    yield profiles
    store.close()


def cycle(profiles, *, rise=60, fall=True, background=2, change=None, tail=900, program="whites_60"):
    identity = profiles.arm(dict(machine="washing_machine", program=program, notes="SYNTHETIC"))["id"]
    profiles.ingest(identity, START, background)
    for t in range(0, SPIN+tail+1, 5):
        if t < 300:
            load = 2000
        elif t < SPIN-210:
            load = 60 if t % 80 < 40 else 1
        elif t < SPIN:
            load = 240
        else:
            offset = t - SPIN
            raised = rise is not None and offset >= rise and (not fall or offset < rise+600)
            load = 90 if offset % 35 == 15 else 1 + 0.02*(offset % 3) + 0.5*raised
        power = change(t, background+load) if change else background+load
        if power == "skip":
            continue
        profiles.ingest(identity, START+timedelta(seconds=t+5), power,
                        "Synthetic missing" if power is None else None)
    return identity


async def test_ready_rise_return_relative_to_standby_and_exactly_once(recorder):
    first = cycle(recorder, background=1)
    second = cycle(recorder, background=8)
    for identity in (first, second):
        row = recorder.detail(identity)
        assert row["status"] == "saved" and row["detection"]["confidence"] == "high"
        assert row["detection"]["spin_seconds"] == SPIN
        assert row["detection"]["return_seconds"] == pytest.approx(SPIN+660, abs=6)
        assert row["summary"]["end_seconds"] == pytest.approx(SPIN+60, abs=6)
        assert row["summary"]["complete"] and row["points"][-1]["seconds"] == SPIN+900
        assert row["summary"] == recorder.preview(identity, {})
        recorder.ingest(identity, START+timedelta(hours=1), 3000)
        assert row == recorder.detail(identity)
    restored = ApplianceProfiles(recorder.app)
    assert restored.settings == recorder.settings
    assert restored.members(PROGRAM) == [first, second]
    profile = await restored.profile_detail(*PROGRAM.split("/"))
    assert profile["recording_count"] == 2 and profile["summary"]["complete"]


def test_reject_early_drop_and_short_idle_before_real_spin(recorder):
    def changes(t, w):
        if 400 <= t < 490:
            return 2
        if 1810 <= t < 2000:
            return 200
        if 2000 <= t < 2070:
            return 3
        if 2070 <= t < 2180:
            return 70
        return w
    row = recorder.get(cycle(recorder, change=changes))
    assert row["status"] == "saved" and row["detection"]["spin_seconds"] == SPIN


def test_only_high_confidence_teaches_and_cold_start_recovers(recorder):
    estimated = cycle(recorder, rise=None)
    assert recorder.get(estimated)["status"] == "excluded"
    medium = cycle(recorder, rise=90, fall=False)
    assert recorder.get(medium)["detection"]["confidence"] == "medium"
    assert recorder.members(PROGRAM) == [medium]
    high = cycle(recorder, rise=55, program="darks_30")
    assert recorder.members(PROGRAM) == [medium, estimated]
    assert recorder.get(estimated)["detection"]["confidence"] == "fallback"
    assert recorder.get(estimated)["summary"]["end_seconds"] == recorder.get(high)["summary"]["end_seconds"]


async def test_learning_respects_edits_removal_deletion_revision_and_frozen_curve(recorder):
    high = cycle(recorder, rise=55)
    auto, trimmed, removed, deleted = [cycle(recorder, rise=None) for _ in range(4)]
    raw = recorder.detail(auto)["points"]
    for identity in (auto, trimmed, removed, deleted):
        assert recorder.get(identity)["summary"]["end_seconds"] == recorder.get(high)["summary"]["end_seconds"]
    recorder.revise(trimmed, dict(revision=recorder.settings["revision"], reviewed=True, end_seconds=SPIN+35))
    recorder.select(removed, dict(revision=recorder.settings["revision"], included=False))
    recorder.delete(deleted, dict(revision=recorder.settings["revision"], confirmed=True))
    original = [recorder.detail(identity) for identity in (trimmed, removed)]
    curve = await recorder.profile_detail(*PROGRAM.split("/"))
    recorder.store.record(tiny(), {"id": "synthetic-frozen-washer", "curve": curve}, "accepted")
    query = "SELECT snapshot,result FROM decisions"
    frozen = recorder.store.connection.execute(query).fetchone()
    revision = recorder.settings["revision"]
    next_high = cycle(recorder, rise=90)
    with pytest.raises(ValueError, match="another view"):
        recorder.revise(auto, dict(revision=revision, reviewed=True, end_seconds=SPIN+40))
    assert recorder.get(auto)["summary"]["end_seconds"] == sum(
        recorder.get(i)["summary"]["end_seconds"] for i in [high,next_high])/2
    assert recorder.detail(auto)["points"] == raw
    restored = ApplianceProfiles(recorder.app)
    assert restored.settings == recorder.settings
    assert restored.members(PROGRAM) == [high, auto, trimmed, next_high]
    assert [restored.detail(identity) for identity in (trimmed, removed)] == original
    assert not restored.store.recording_samples(deleted)
    assert restored.store.connection.execute(query).fetchone() == frozen


@pytest.mark.parametrize("change,reason", [
    (lambda t,w: None if t==500 else w, "Missing"),
    (lambda t,w: "skip" if 500<=t<515 else w, "Missing"),
    (lambda t,w: None if t==SPIN+30 else w, "Missing"),
    (lambda t,w: w+1000 if 50<=t<250 else w, "dryer"),
    (lambda t,w: w+650 if 1450<=t<1700 else w, "dryer"),
    (lambda t,w: 2200 if SPIN+20<=t<SPIN+40 else w, "dryer"),
    (lambda t,w: w+200 if SPIN-160<=t<SPIN-60 else w, "Unstable"),
])
def test_unsafe_kept_outside_average_even_after_learning(recorder, change, reason):
    identity = cycle(recorder, change=change)
    original = recorder.detail(identity)
    assert original["status"] == "excluded" and reason in original["error"]
    assert original["points"] and original["sample_count"] == len(original["points"])
    with pytest.raises(ValueError):
        recorder.accept(identity, dict(revision=recorder.settings["revision"], reviewed=True))
    good = cycle(recorder)
    assert recorder.members(PROGRAM) == [good]
    assert recorder.detail(identity) == original


def test_source_loss_after_observed_rise_or_later_dryer_load(recorder):
    for change in (None, 1800):
        identity = cycle(recorder, change=lambda t,w: change if t >= SPIN+300 else w)
        row = recorder.detail(identity)
        assert row["status"] == "saved" and row["detection"]["confidence"] == "medium"
        assert row["summary"]["end_seconds"] < SPIN+100
        assert row["points"][-1]["power_w"] == change


def test_stop_restart_and_timeout_cannot_train(recorder):
    stopped = cycle(recorder, tail=100)
    assert recorder.finish(stopped)["status"] == "excluded"
    unfinished = cycle(recorder, tail=300)
    restored = ApplianceProfiles(recorder.app)
    assert "restarted" in restored.get(unfinished)["error"]
    limit = cycle(restored, tail=100)
    restored.ingest(limit, START + timedelta(hours=24), 0)
    assert "24-hour" in restored.get(limit)["error"]
    no_spin = cycle(restored, change=lambda t,w: 2 if t>=SPIN-210 else w)
    assert "spin" in restored.get(no_spin)["error"]
    assert restored.members(PROGRAM) == []
    assert all(restored.detail(i)["status"]=="excluded" for i in [stopped, unfinished, limit, no_spin])


def test_legacy_review_capture_uses_raw_curve_and_preserves_saved_trim(recorder):
    saved = cycle(recorder)
    unsaved = cycle(recorder, tail=890)
    for identity in (saved, unsaved):
        row = recorder.get(identity)
        for key in ("source", "washer_state", "background_w", "detection"):
            row.pop(key, None)
        if identity == saved:
            row["summary"] = recorder.preview(saved, {"end_seconds": SPIN+300})
        else:
            row.update(status="review", finished_at=row["last_at"])
        recorder._save(row)
    before = recorder.detail(saved)
    restored = ApplianceProfiles(recorder.app)
    assert restored.detail(saved) == before
    assert restored.members(PROGRAM) == [saved, unsaved]
    assert restored.get(unsaved)["summary"]["end_seconds"] < SPIN+100
    assert ApplianceProfiles(restored.app).settings == restored.settings
