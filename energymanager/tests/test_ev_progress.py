"""Deterministic charger totals and explicit vehicle sample times; no installation reads."""

from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from energymanager.domain import Capabilities, Observation, Policy, Snapshot
from energymanager.ev_progress import EVProgress, meter_lag_kwh
from energymanager.live_inputs import Reading
from energymanager.store import Store


AT = datetime(2026, 11, 8, 20, tzinfo=UTC)
C = Capabilities(ev_capacity_kwh=46.8)
P = Policy()


def sample(seconds=0, *, soc=22.932, vehicle_at=None, connected=True):
    return Observation(AT + timedelta(seconds=seconds), soc, 7, connected, 1, 0, 0,
                       ev_observed_at=vehicle_at)


def meter(seconds, value, unit="kWh", entity="sensor.synthetic_eto"):
    return Reading.parse(entity, {"state": str(value), "attributes": {"unit_of_measurement": unit}},
                         AT + timedelta(seconds=seconds), "kWh", 30, nonnegative=True)


def update(progress, seconds, value, *, unit="kWh", entity="sensor.synthetic_eto", **kwargs):
    return progress.update(sample(seconds, **kwargs), meter(seconds, value, unit, entity)
                           if value is not None else None, entity, C, P)


@pytest.mark.parametrize("connected,power", [(False, 0.), (False, 1.38), (True, 0.), (True, -.015), (True, .05)])
def test_idle_or_disconnected_total_never_creates_unmeasured_charge(tmp_path, connected, power):
    with closing(Store(tmp_path / "synthetic.sqlite")) as store:
        progress = EVProgress(store)
        cached = replace(meter(0, 100), maximum_read_age=None)
        progress.update(sample(), cached, cached.entity_id, C, P)
        away = replace(sample(7200, connected=connected), ev_power_kw=power)
        for ledger in (progress, EVProgress(store)):
            o = ledger.update(away, cached, cached.entity_id, C, P)
            assert o.ev_progress["counter_received_at"] == AT.isoformat()
            assert "delivery_bound_kwh" not in o.ev_progress
            assert meter_lag_kwh(o, o.at + timedelta(seconds=2), C, P) == 0
            assert o.ev_progress["credited_kwh"] == 0 and o.ev_kwh == 22.932
        back = ledger.update(sample(7205), cached, cached.entity_id, C, P)
        assert back.ev_state_known and meter_lag_kwh(back, back.at, C, P) == 0


@pytest.mark.parametrize("phase", [1, 3])
def test_meter_lag_starts_with_draw_and_resets_on_increment_or_stop(tmp_path, phase):
    with closing(Store(tmp_path / "synthetic.sqlite")) as store:
        progress = EVProgress(store)
        cached = replace(meter(0, 100), maximum_read_age=None)
        progress.update(sample(), cached, cached.entity_id, C, P)
        kw = phase * 1.38

        def observe(seconds, power, total):
            raw = replace(sample(seconds), ev_power_kw=power, ev_phases=phase)
            return progress.update(raw, total, total.entity_id, C, P)

        start = observe(3600, kw, cached)
        assert meter_lag_kwh(start, start.at, C, P) == 0
        drawing = observe(3604, kw, cached)
        assert meter_lag_kwh(drawing, drawing.at + timedelta(seconds=1), C, P) == pytest.approx(5 * kw * .9 / 3600)
        assert drawing.ev_kwh == 22.932 and drawing.ev_progress["credited_kwh"] == 0
        assert meter_lag_kwh(drawing, drawing.at + timedelta(hours=1), C, P) == pytest.approx(30 * kw * .9 / 3600)
        advanced = meter(3605, 100.002)
        mixed = observe(3606, kw, advanced)
        assert meter_lag_kwh(mixed, mixed.at, C, P) == pytest.approx(kw * .9 / 3600)
        assert mixed.ev_progress["credited_kwh"] == pytest.approx(.0018)
        stopped = observe(3607, 0., advanced)
        assert meter_lag_kwh(stopped, stopped.at, C, P) == 0
        restart = observe(3615, kw, advanced)
        assert meter_lag_kwh(restart, restart.at, C, P) == 0
        assert restart.ev_kwh == pytest.approx(22.9338)
        assert restart.ev_progress["credited_kwh"] == pytest.approx(.0018)


def test_unchanged_soc_replans_reconnections_and_restart_keep_each_increment_once(tmp_path):
    store = Store(tmp_path / "progress.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    for seconds, total in ((5, 100.1), (10, 100.2), (15, 100.2)):
        o = update(progress, seconds, total, connected=seconds != 10)
    assert o.ev_state_known and o.ev_kwh == 22.932
    assert o.ev_progress["credited_kwh"] == pytest.approx(.18)
    assert o.ev_progress["reported_kwh"] == 22.932
    assert o.ev_observed_at is None
    store.close()
    store = Store(tmp_path / "progress.sqlite")
    o = update(EVProgress(store), 20, 100.3)
    assert o.ev_kwh == pytest.approx(23.022)
    assert o.ev_progress["baseline_revision"] == 1
    assert o.ev_progress["credited_kwh"] == pytest.approx(.27)
    store.close()


def test_declared_wh_kwh_and_gaps_recover_continuous_delivery(tmp_path):
    store = Store(tmp_path / "progress.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100000, unit="Wh")
    assert update(progress, 20, None).ev_progress["usable"]
    assert not update(progress, 31, None).ev_progress["usable"]
    o = update(progress, 40, 100.4)
    assert o.ev_kwh == pytest.approx(23.292)
    assert o.ev_progress["usable"]
    store.close()


def test_resets_source_changes_and_bad_units_preserve_credit_without_inventing_gap(tmp_path):
    store = Store(tmp_path / "progress.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    update(progress, 5, 101)
    for seconds, total, entity in ((10, 0, "sensor.synthetic_eto"), (15, 900, "sensor.synthetic_replacement")):
        o = update(progress, seconds, total, entity=entity)
        assert o.ev_kwh == pytest.approx(23.832)
    o = update(progress, 20, 900.1, entity="sensor.synthetic_replacement")
    assert o.ev_kwh == pytest.approx(23.922)
    assert o.ev_progress["segments"] == 2 and o.ev_progress["uncertain"]
    assert update(progress, 51, 900.2, unit="W").ev_kwh == pytest.approx(23.922)
    assert not update(progress, 52, -1).ev_progress["usable"]
    store.close()


def test_changed_vehicle_report_corrects_stock_with_aligned_or_conservatively_omitted_overlap(tmp_path):
    store = Store(tmp_path / "progress.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    update(progress, 5, 100.2)
    # A new sample bracketed by a stationary counter replaces the old stock baseline.
    o = update(progress, 10, 100.2, soc=23.2, vehicle_at=AT + timedelta(seconds=7))
    assert o.ev_kwh == pytest.approx(23.2)
    assert not o.ev_progress["uncertain"]
    o = update(progress, 15, 100.3, soc=23.2, vehicle_at=AT + timedelta(seconds=7))
    assert o.ev_kwh == pytest.approx(23.29)
    # Do not add that increment to a repeated SoC, or align a sample across delivery.
    o = update(progress, 20, 100.4, soc=23.3, vehicle_at=AT + timedelta(seconds=17))
    assert o.ev_kwh == pytest.approx(23.3) and o.ev_progress["uncertain"]
    store.close()


def test_fresh_vehicle_fallback_never_uses_ha_read_time_as_vehicle_time(tmp_path):
    store = Store(tmp_path / "progress.sqlite")
    progress = EVProgress(store)
    assert not update(progress, 0, None).ev_progress["usable"]
    o = update(progress, 5, None, soc=23.0, vehicle_at=AT)
    assert o.ev_kwh == 23.0 and o.ev_progress["source"] == "vehicle SoC"
    assert not update(progress, 31, None, soc=23.0, vehicle_at=AT).ev_progress["usable"]
    store.close()


def test_legacy_supplied_snapshot_digest_is_unchanged():
    from test_first_slice import tiny
    from energymanager.domain import json_data
    snapshot = tiny()
    original = json_data(snapshot)
    assert "ev_progress" not in original["observation"]
    assert Snapshot.from_dict(original).digest == snapshot.digest
    assert replace(snapshot.observation, ev_progress={"usable": True}).ev_progress["usable"]


def test_new_vehicle_timestamp_with_unchanged_rounded_soc_does_not_erase_delivery(tmp_path):
    store = Store(tmp_path / "progress.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    for second in range(5, 30, 5):
        o = update(progress, second, 100 + second / 100, vehicle_at=AT + timedelta(seconds=second))
    assert o.ev_kwh == pytest.approx(22.932 + .25 * .9)
    assert o.ev_progress["credited_kwh"] == pytest.approx(.225)
    store.close()


def test_counter_before_first_soc_baseline_is_not_credited_again(tmp_path):
    store = Store(tmp_path / "progress.sqlite")
    progress = EVProgress(store)
    unknown = replace(sample(), ev_state_known=False)
    progress.update(unknown, meter(0, 100), "sensor.synthetic_eto", C, P)
    assert update(progress, 5, 100.1).ev_kwh == 22.932
    assert update(progress, 10, 100.2).ev_kwh == pytest.approx(23.022)
    store.close()


def test_fresh_soc_during_counter_gap_does_not_double_credit_overlapping_delivery(tmp_path):
    store = Store(tmp_path / "progress.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    update(progress, 5, 100.2)
    o = update(progress, 40, None, soc=23.4, vehicle_at=AT + timedelta(seconds=40))
    assert o.ev_kwh == 23.4
    o = update(progress, 45, 100.4, soc=23.4, vehicle_at=AT + timedelta(seconds=40))
    assert o.ev_kwh == 23.4 and o.ev_progress["uncertain"]
    assert update(progress, 50, 100.5, soc=23.4).ev_kwh == pytest.approx(23.49)
    store.close()


def test_known_trip_return_requires_new_vehicle_information_even_with_counter(tmp_path):
    store = Store(tmp_path / "progress.sqlite")
    progress = EVProgress(store)
    progress.update(sample(), meter(0, 100), "sensor.synthetic_eto", C, P)
    progress.update(sample(5, connected=False), meter(5, 100), "sensor.synthetic_eto", C, P)
    old = progress.update(sample(20, vehicle_at=AT), meter(20, 100), "sensor.synthetic_eto", C, P)
    assert not old.ev_state_known and not old.ev_progress["usable"]
    new = progress.update(sample(25, soc=20, vehicle_at=AT + timedelta(seconds=25)),
                          meter(25, 100), "sensor.synthetic_eto", C, P)
    assert new.ev_state_known and new.ev_kwh == 20
    assert update(progress, 30, 100.1, soc=20).ev_kwh == pytest.approx(20.09)
    store.close()


def test_progress_watchdog_stops_only_ev_and_keeps_the_task_for_recovery(tmp_path):
    from energymanager.control import FastControl
    from test_ev_live_protection import example
    s, plan = example(house=1)
    # Keep an unrelated planned ESS delivery active while EV progress goes stale.
    from energymanager.ess_delivery import windows
    plan["flows"]["ess_kw"]=[1.]*len(s.intervals)
    plan["windows"]=windows(plan["intervals"],plan["flows"])
    store = Store(tmp_path / "progress.sqlite")
    progress = EVProgress(store)
    o = progress.update(s.observation, Reading.parse("sensor.synthetic_eto",
        {"state": "100", "attributes": {"unit_of_measurement": "kWh"}}, s.observation.at, "kWh", 30),
        "sensor.synthetic_eto", s.capabilities, s.policy)
    control = FastControl(s.capabilities, s.policy)
    assert control.tick(o, o.at, plan, 1).current_a > 0
    target = control.ev_task["target"]
    middle = o.at + timedelta(seconds=15)
    assert control.tick(replace(o, at=middle, ess_kwh=7), middle, plan, 1).ess_kw > 0
    at = o.at + timedelta(seconds=31)
    stopped = control.tick(replace(o, at=at, ess_kwh=7), at, plan, 1)
    assert stopped.current_a == 0 and stopped.ess_kw > 0
    assert control.ev_task["target"] == target
    reading = Reading.parse("sensor.synthetic_eto", {"state": "100.1", "attributes": {
        "unit_of_measurement": "kWh"}}, at, "kWh", 30)
    recovered = progress.update(replace(s.observation, at=at, ess_kwh=7), reading,
                                "sensor.synthetic_eto", s.capabilities, s.policy)
    assert control.tick(recovered, at, plan, 1).current_a > 0
    store.close()


@pytest.mark.parametrize("reconnect", [False, True])
def test_stationary_total_is_valid_at_rest_but_stalled_delivery_requires_real_recovery(tmp_path, reconnect):
    store = Store(tmp_path / "progress.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    assert update(progress, 60, 100).ev_progress["usable"]
    powered = replace(sample(65), ev_power_kw=1.38)
    progress.update(powered, meter(65, 100), "sensor.synthetic_eto", C, P)
    stalled = progress.update(replace(powered, at=AT + timedelta(seconds=96)), meter(96, 100),
                              "sensor.synthetic_eto", C, P)
    assert not stalled.ev_progress["usable"]
    assert "not advancing" in stalled.ev_progress["issue"]
    assert not update(progress, 100, 100).ev_progress["usable"]  # Stopping alone is not recovery.
    if reconnect:
        update(progress, 101, 100, connected=False)
        returned = update(progress, 102, 100)
        assert not returned.ev_state_known and returned.ev_progress["counter_stalled"]
        assert returned.ev_progress["baseline_revision"] == 0
    recovered = update(progress, 105, 100.1)
    assert recovered.ev_progress["usable"] and recovered.ev_kwh == pytest.approx(22.932 if reconnect else 23.022)
    assert recovered.ev_progress["credited_kwh"] == pytest.approx(.09)
    store.close()


def test_return_uses_unchanged_soc_once_without_erasing_the_counter_ledger(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    update(progress, 5, 100.2)
    progress.update(sample(10, connected=False), meter(10, 100.2), "sensor.synthetic_eto", C, P)
    store.close()
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    returned = progress.update(sample(20), meter(20, 100.2), "sensor.synthetic_eto", C, P)
    assert returned.ev_state_known and not returned.ev_progress["reconciliation_required"]
    assert returned.ev_kwh == 22.932 and returned.ev_progress["uncertain"]
    assert returned.ev_progress["credited_kwh"] == pytest.approx(.18)
    delivered = update(progress, 25, 100.3)
    assert delivered.ev_state_known and delivered.ev_kwh == pytest.approx(23.022)
    assert delivered.ev_progress["baseline_revision"] == 1
    new = update(progress, 30, 100.3, soc=7.956)
    assert new.ev_state_known and new.ev_kwh == 7.956
    assert new.ev_observed_at is None and new.ev_progress["uncertain"]
    assert not new.ev_progress["reconciliation_required"]
    assert new.ev_progress["credited_kwh"] == pytest.approx(.27)
    store.close()
    store = Store(tmp_path / "synthetic.sqlite")
    after = update(EVProgress(store), 35, 100.4, soc=7.956)
    assert after.ev_kwh == pytest.approx(8.046)
    assert after.ev_progress["baseline_revision"] == new.ev_progress["baseline_revision"]
    store.close()


def test_new_lower_untimed_soc_corrects_the_frozen_incident_without_counting_old_delivery(tmp_path):
    # SYNTHETIC persisted ledger reproduces export 2b8665d... revision863.
    # The export has no full ledger; its stock/counter/credit fields are exact inputs.
    store = Store(tmp_path / "synthetic.sqlite")
    store.put("ev_progress", {"estimated_kwh": 23.4513, "reported_kwh": 7.956,
        "soc_reference_kwh": 22.698, "credited_kwh": .7533,
        "counter_kwh": 750.182, "entity_id": "sensor.synthetic_eto", "uncertain": True})
    progress = EVProgress(store)
    corrected = update(progress, 0, 750.182, soc=7.956)
    assert corrected.ev_state_known and corrected.ev_kwh == 7.956
    assert corrected.ev_progress["credited_kwh"] == .7533
    assert corrected.ev_observed_at is None
    assert "timing unknown" in corrected.ev_progress["reconciliation_basis"]
    for seconds, total in ((5, 750.282), (10, 750.382), (15, 750.382)):
        continued = update(progress, seconds, total, soc=7.956)
    assert continued.ev_kwh == pytest.approx(8.136)
    assert continued.ev_progress["baseline_revision"] == 1
    assert continued.ev_progress["credited_kwh"] == pytest.approx(.9333)
    store.close()


def test_lower_untimed_soc_and_return_with_missing_counter_or_pre_departure_sample(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    lower = update(progress, 5, None, soc=7.956)
    # EV-A010 treats the genuinely changed valid report as new source evidence;
    # its receipt watchdog is bounded and does not fabricate vehicle sample time.
    assert lower.ev_state_known and lower.ev_observed_at is None
    assert update(progress, 10, None, soc=7.956).ev_state_known
    recovered = update(progress, 15, 100.5, soc=7.956)
    assert recovered.ev_state_known and recovered.ev_kwh == 7.956
    update(progress, 20, 100.5, soc=7.956, connected=False)
    assert not update(progress, 25, None, soc=7.956).ev_state_known
    assert not update(progress, 30, 100.5, soc=7.956, vehicle_at=AT).ev_state_known
    # An explicit pre-departure sample remains ineligible.
    fresh = update(progress, 35, 100.5, soc=7.956, vehicle_at=AT + timedelta(seconds=35))
    assert fresh.ev_state_known and fresh.ev_kwh == 7.956
    store.close()


@pytest.mark.parametrize("counter", [None, 100.4])
def test_new_lower_timed_soc_omits_unaligned_delivery_and_rebases_future_counter_once(tmp_path, counter):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    update(progress, 5, 100.2)
    low = update(progress, 10, counter, soc=7.956, vehicle_at=AT + timedelta(seconds=7))
    assert low.ev_state_known and low.ev_kwh == 7.956 and low.ev_progress["uncertain"]
    next_total = counter if counter is not None else 100.4
    next_o = update(progress, 15, next_total, soc=7.956, vehicle_at=AT + timedelta(seconds=7))
    assert next_o.ev_kwh == 7.956
    assert update(progress, 20, next_total + .1, soc=7.956).ev_kwh == pytest.approx(8.046)
    store.close()


def test_stale_physical_sample_is_not_changed_value_evidence(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    o = update(progress, 5, 100.1, soc=7.956, vehicle_at=AT - timedelta(hours=1))
    assert o.ev_kwh == pytest.approx(23.022) and o.ev_state_known
    assert o.ev_progress["baseline_revision"] == 0
    store.close()


@pytest.mark.parametrize("upgrade", [False, True])
def test_synthetic_ford_return_and_persisted_post_trip_recover_without_a_new_sample(tmp_path, upgrade):
    from energymanager.adapters import HomeAssistantAdapter
    from energymanager.ev_progress import progress_warning
    from energymanager.service import Application
    from test_first_slice import tiny

    away = datetime.fromisoformat("2026-12-19T12:37:24+01:00")
    back = datetime.fromisoformat("2026-12-19T12:40:10+01:00")
    entities = {key: "sensor.synthetic_" + key for key in ("connected", "ev_soc", "ev_total_kwh", "ev_phases")}
    ha = HomeAssistantAdapter("http://127.0.0.1/api", entities)
    store = Store(tmp_path / "synthetic.sqlite")
    snapshot = replace(tiny(), capabilities=C)
    app = Application(store, snapshot=snapshot, ha=ha, demo=False)
    ford = {"state": "78.5", "attributes": {"unit_of_measurement": "%"}, "last_updated": (away - timedelta(hours=1)).isoformat()}
    ha.inputs.update({"ev_soc": ford, "ev_phases": {"state": "1"},
                      "ev_total_kwh": {"state": "1139.181", "attributes": {"unit_of_measurement": "kWh"}}},
                     away - timedelta(seconds=1), pushed=True)

    def observe(at, connected):
        app.now = lambda: at
        ha.inputs.update({"connected": {"state": connected}}, at, pushed=True)
        app.observe(ha.with_ev_readings(replace(sample(), at=at), C, ford), live=True)
        return app.observation

    observe(away - timedelta(seconds=1), "on")
    assert not observe(away, "off").connected
    if upgrade:
        # 6.1.0 already saw the return and persisted both halves of the pause.
        state = store.get("ev_progress")
        state.update(unknown_return=True, reconcile_after=state.pop("away_since"), uncertain=True)
        store.save_ev_progress(state)
        old = store.get("ev_feedback")
        old["incident"] = {"id": "old-return", "cause": "post_trip", "at": back.isoformat()}
        store.put("ev_feedback", old)
        app = Application(store, snapshot=snapshot, ha=ha, demo=False)
    o = observe(back, "on")
    assert o.connected and o.ev_state_known and o.ev_kwh == pytest.approx(36.738)
    assert o.ev_observed_at is None and o.ev_progress["vehicle_observed_at"] is None
    assert o.ev_progress["usable"] and o.ev_progress["uncertain"]
    assert "manual" not in o.ev_progress and not o.ev_progress["feedback_incident"]
    assert progress_warning(o, back, ()) is None
    assert app.ev_progress.state["reconciled_counter_kwh"] == 1139.181
    assert "report_changed_at" not in app.ev_progress.state
    repeat = observe(back + timedelta(seconds=5), "on")
    assert repeat.ev_progress["baseline_revision"] == 1
    assert repeat.ev_progress["credited_kwh"] == 0
    assert not store.get("ev_feedback").get("incident")
    notices = store.get("notification_queue", {})
    assert not store.get("ev_feedback").get("notices")
    assert [body["kind"] for body in notices.values()] == (["ev_feedback_recovered"] if upgrade else [])
    store.close()


def test_ford_availability_change_does_not_revoke_a_usable_plan(tmp_path):
    from energymanager.adapters import HomeAssistantAdapter
    from energymanager.service import Application
    from test_first_slice import tiny

    entities = {key: "sensor.synthetic_" + key for key in ("connected", "ev_soc", "ev_total_kwh", "ev_phases")}
    ha = HomeAssistantAdapter("http://127.0.0.1/api", entities)
    store = Store(tmp_path / "synthetic.sqlite")
    app = Application(store, snapshot=replace(tiny(), capabilities=C), ha=ha, demo=False)
    app.now = lambda: AT
    ha.inputs.update({"connected": {"state": "on"}, "ev_phases": {"state": "1"}}, AT, pushed=True)
    for seconds, percent, energy in ((0, "43", 100), (5, "unavailable", 100.1), (10, "43", 100.2)):
        at = AT + timedelta(seconds=seconds)
        ford = {"state": percent, "attributes": {"unit_of_measurement": "%"}}
        ha.inputs.update({"ev_soc": ford, "ev_total_kwh": {"state": str(energy),
                          "attributes": {"unit_of_measurement": "kWh"}}}, at, pushed=True)
        app.observe(ha.with_ev_readings(sample(seconds), C, ford), live=True)
        if not seconds:
            app.ev_valid = app.ess_valid = True
        assert app.ev_valid and app.ess_valid and app.observation.ev_state_known
        assert app.observation.ev_kwh == pytest.approx(.43 * C.ev_capacity_kwh + (energy - 100) * C.ev_efficiency)
        assert bool(app.observation.ev_progress["feedback_incident"]) == (seconds == 5)
    store.close()


@pytest.mark.parametrize("bad_total", [None, -1, "unavailable"])
def test_untimed_return_waits_for_a_valid_counter_then_anchors_once(tmp_path, bad_total):
    store = Store(tmp_path / "synthetic.sqlite")
    progress = EVProgress(store)
    update(progress, 0, 100)
    update(progress, 5, 100, connected=False)
    blocked = update(progress, 10, bad_total)
    assert not blocked.ev_state_known and blocked.ev_progress["reconciliation_required"]
    recovered = update(progress, 15, 100.2)
    assert recovered.ev_state_known and recovered.ev_kwh == 22.932
    assert recovered.ev_progress["credited_kwh"] == pytest.approx(.18)
    assert update(progress, 20, 100.3).ev_kwh == pytest.approx(23.022)
    store.close()
