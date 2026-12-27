"""Synthetic washer traces, fake clock and isolated SQLite. No device or HA access."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from energymanager.appliance_profiles import ApplianceProfiles
from energymanager.notifications import Notifications, NotificationTarget
from energymanager.store import Store
from test_first_slice import tiny
from test_planning_attention import FakePhone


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


def readings(*, rise=60, fall=True, background=2, change=None, tail=900):
    yield -5, background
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
        yield t, power


def cycle(profiles, *, program="whites_60", **options):
    identity = profiles.arm(dict(machine="washing_machine", program=program, notes="SYNTHETIC"))["id"]
    for t, power in readings(**options):
        profiles.ingest(identity, START+timedelta(seconds=t+5), power,
                        "Synthetic missing" if power is None else None)
    return identity


@pytest.fixture
def phone(recorder):
    client = FakePhone()
    recorder.app.notifications = Notifications(
        recorder.store, client, NotificationTarget("notify.synthetic_phone", "action"))
    return client


async def frame(recorder, t, power, origin=START):
    row = {"state": str(power) if power is not None else "unavailable", "attributes": {"unit_of_measurement": "W"}}
    await recorder.capture_frame(origin + timedelta(seconds=t+5), {"sensor.synthetic_washer": row})


@pytest.mark.parametrize("armed", [False, True])
async def test_washer_ready_once_before_profile_finishes(recorder, phone, armed):
    revision = recorder.settings["revision"]
    if armed:
        identity = recorder.arm(dict(machine="washing_machine", program="whites_60"))["id"]
    alerts = recorder.app.notifications
    for t, power in readings():
        await frame(recorder, t, power)
        if t < SPIN+180:
            assert not alerts.pending
        elif t == SPIN+180:
            assert len(alerts.pending) == 1
            if armed:
                assert recorder.get(identity)["status"] == "recording"
                assert not recorder.members(PROGRAM)
            await alerts.send_pending(recorder.app)
            assert phone.calls == [("notify", "synthetic_phone", {
                "title": "EnergyManager", "message": "The washing machine is done. Your laundry is ready to unload."
            })]
        else:
            assert not alerts.pending

    if armed:
        assert recorder.members(PROGRAM) == [identity]
        assert recorder.detail(identity)["detection"]["confidence"] == "high"
    else:
        assert not recorder.library()["recordings"] and recorder.wash is None
        assert recorder.settings["revision"] == revision
    ApplianceProfiles(recorder.app)
    assert not alerts.pending and len(phone.calls) == 1


@pytest.mark.parametrize("change", [
    lambda t, w: 200 if 1400 <= t < 1750 else w,  # Sustained shared load.
    lambda t, w: None if t == SPIN+30 else w,
    lambda t, w: "skip" if SPIN+120 <= t < SPIN+135 else w,
    lambda t, w: 70 if t >= SPIN+165 else w,  # Washing resumes just before the check.
    lambda t, w: 5 if t >= SPIN-210 else w,  # No spin.
])
async def test_uncertain_wash_does_not_notify(recorder, phone, change):
    for t, power in readings(change=change):
        await frame(recorder, t, power)
    assert not recorder.app.notifications.pending


async def test_no_rise_requires_a_learned_delay_and_phone_retry_survives_restart(recorder, phone):
    app = recorder.app
    for t, power in readings(rise=None):
        await frame(recorder, t, power)
    assert not app.notifications.pending
    cycle(recorder)  # Saved high-confidence history alone cannot generate an alert.
    assert not app.notifications.pending
    for day in (1, 2):
        for t, power in readings(rise=None, tail=180):
            await frame(recorder, t, power, START+timedelta(days=day))
    assert len(app.notifications.pending) == 2
    phone.fail = True
    await app.notifications.send_pending(app)
    assert len(app.notifications.pending) == 2 and not phone.calls
    phone.fail = False
    app.notifications = Notifications(recorder.store, phone, app.notifications.target)
    await app.notifications.send_pending(app)
    assert len(phone.calls) == 2 and not app.notifications.pending


async def test_late_rise_can_confirm_a_wash_without_history(recorder, phone):
    def late_rise(t, power):
        if t < SPIN:
            return power
        return 3 if t < SPIN+145 else 3.5

    # With a steady higher level from +145, the detector first finds the rise at +185.
    for t, power in readings(change=late_rise, tail=225):
        await frame(recorder, t, power)
        assert len(recorder.app.notifications.pending) == int(t >= SPIN+185)


async def test_unarmed_dryer_and_meter_change_cannot_finish_a_wash(recorder, phone):
    cycle(recorder)  # A learned delay must not turn a sustained dryer load into a wash.
    for t in range(-5, 3600, 5):
        await frame(recorder, t, 500 if 0 <= t < 3000 else 2)
    assert not recorder.app.notifications.pending

    origin = START+timedelta(days=1)
    for t, power in readings(tail=175):
        await frame(recorder, t, power, origin)
    recorder.configure(dict(revision=recorder.settings["revision"], machine="washing_machine",
                            entity_id="sensor.replaced", start_threshold_w=10, idle_timeout_minutes=1))
    row = {"state": "0.0035", "attributes": {"unit_of_measurement": "kW"}}
    await recorder.capture_frame(origin+timedelta(seconds=SPIN+185), {"sensor.replaced": row})
    assert not recorder.app.notifications.pending


async def test_washer_uses_one_cached_read_per_frame_with_or_without_recording(recorder, phone):
    calls = []

    async def current_state(entity):
        calls.append(entity)
        return {"state": "2", "attributes": {"unit_of_measurement": "W"}}

    recorder.app.ha = SimpleNamespace(current_state=current_state)
    await recorder.capture_frame(START)
    assert calls == ["sensor.synthetic_washer"]
    recorder.arm(dict(machine="washing_machine", program="whites_60"))
    await recorder.capture_frame(START+timedelta(seconds=5))
    assert calls == ["sensor.synthetic_washer"] * 2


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


def legacy_saved(recorder, *, start=25, **options):
    identity = cycle(recorder, **options)
    row = recorder.get(identity)
    for key in ("source", "background_w", "detection"):
        row.pop(key, None)
    row.update(status="saved", error=None, suggested_end_seconds=SPIN+300,
               summary=recorder.preview(identity, {"start_seconds": start, "end_seconds": SPIN+300}))
    recorder._save(row, select=True)
    return identity


async def test_upgrade_replaces_only_endpoints_and_recovers_pending_review(recorder):
    estimated = legacy_saved(recorder, rise=None)
    removed = legacy_saved(recorder, fall=False)
    recorder.select(removed, dict(revision=recorder.settings["revision"], included=False))
    pending = cycle(recorder, tail=890)
    row = recorder.get(pending)
    for key in ("source", "washer_state", "background_w"):
        row.pop(key)
    row.update(status="review", finished_at=row["last_at"])
    recorder._save(row)
    before = recorder.detail(estimated)
    original = await recorder.profile_detail(*PROGRAM.split("/"))
    recorder.store.record(tiny(), {"id": "synthetic-before-upgrade", "curve": original}, "accepted")
    query = "SELECT snapshot,result FROM decisions"
    frozen = recorder.store.connection.execute(query).fetchone()

    restored = ApplianceProfiles(recorder.app)
    assert restored.members(PROGRAM) == [estimated, pending]
    assert restored.get(pending)["detection"]["confidence"] == "high"
    end = restored.get(pending)["summary"]["end_seconds"]
    for identity, confidence in [(estimated, "fallback"), (removed, "medium")]:
        row = restored.detail(identity)
        assert row["source"] == "washer" and row["detection"]["confidence"] == confidence
        assert row["summary"] == restored.preview(identity, {"start_seconds": 25, "end_seconds": end})
        assert row["suggested_end_seconds"] == row["detection"]["end_seconds"] == end
    assert all(restored.detail(estimated)[key] == before[key] for key in ("id","points","program","notes","started_at"))
    current = await restored.profile_detail(*PROGRAM.split("/"))
    assert current["summary"]["mean_duration_seconds"] == end - 12.5
    assert current["summary"]["energy_kwh"] == pytest.approx(sum(
        restored.get(i)["summary"]["energy_kwh"] for i in [estimated, pending])/2)
    assert current["selection_signature"] != original["selection_signature"]
    assert restored.store.connection.execute(query).fetchone() == frozen
    assert ApplianceProfiles(restored.app).settings == restored.settings

    cycle(restored, rise=100)
    updated = restored.get(estimated)["summary"]
    assert updated["start_seconds"] == 25 and updated["end_seconds"] > end
    restored.revise(estimated, dict(revision=restored.settings["revision"], reviewed=True,
                                     start_seconds=15, end_seconds=SPIN+120))
    corrected = restored.detail(estimated)
    cycle(restored, rise=110)
    assert ApplianceProfiles(restored.app).detail(estimated) == corrected


def test_upgrade_without_valid_replacement_keeps_selection_once(recorder):
    estimate = legacy_saved(recorder, rise=None)
    unsafe = legacy_saved(recorder, change=lambda t,w: 3000 if t == 50 else w)
    interrupted = legacy_saved(recorder)
    recorder._save({**recorder.get(interrupted), "interrupted": True})
    late_start = legacy_saved(recorder, start=SPIN+150)
    corrected = legacy_saved(recorder)
    recorder.revise(corrected, dict(revision=recorder.settings["revision"], reviewed=True, end_seconds=SPIN+90))
    removed = legacy_saved(recorder)
    recorder.select(removed, dict(revision=recorder.settings["revision"], included=False))
    other = cycle(recorder)
    recorder._save({**recorder.get(other), "entity_id": "sensor.other"})
    dishwasher = legacy_saved(recorder)
    recorder.select(dishwasher, dict(revision=recorder.settings["revision"], included=False))
    recorder._save({**recorder.get(dishwasher), "machine": "dishwasher", "program": "eco"}, select=True)
    protected = [estimate, unsafe, interrupted, late_start, corrected, other, dishwasher]
    before = [recorder.detail(i) for i in protected]
    restored = ApplianceProfiles(recorder.app)
    assert restored.get(removed)["detection"]["confidence"] == "high"
    assert restored.members(PROGRAM) == recorder.members(PROGRAM)
    assert [restored.detail(i) for i in protected] == before
    cycle(restored)
    again = ApplianceProfiles(restored.app)
    assert [again.detail(i) for i in protected] == before
    assert again.settings == restored.settings


def test_upgrade_retries_after_partial_save_without_reapplying_completed_edit(recorder, monkeypatch):
    first = legacy_saved(recorder)
    second = legacy_saved(recorder, fall=False)
    save = recorder.store.save_recording

    def fail_second(mode, row, settings, sample):
        if row["id"] == second:
            raise OSError("Synthetic write failure")
        save(mode, row, settings, sample)

    monkeypatch.setattr(recorder.store, "save_recording", fail_second)
    with pytest.raises(OSError, match="Synthetic"):
        ApplianceProfiles(recorder.app)
    assert recorder.get(first)["source"] == "washer" and "source" not in recorder.get(second)
    monkeypatch.setattr(recorder.store, "save_recording", save)
    restored = ApplianceProfiles(recorder.app)
    assert restored.get(second)["detection"]["confidence"] == "medium"
    assert restored.settings["revision"] == recorder.settings["revision"] + 2
    assert restored.members(PROGRAM) == [first, second]
    assert ApplianceProfiles(restored.app).settings == restored.settings
