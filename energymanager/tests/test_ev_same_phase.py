"""Synthetic fresh go-e readbacks and continuous-time planning contacts."""

from datetime import timedelta

import pytest
from test_goe import ChargerFixture

from energymanager.ev_timing import routine_off_remaining


def writes(f):
    return [data["option"] for _, _, data in f.calls if data["entity_id"] == f.actuators["force"]]


async def test_two_clocks_survive_replans_and_supersession():
    f = ChargerFixture()
    await f.tick()
    f.refresh(2)
    await f.tick()
    f.refresh(1)
    f.set("charge_allowed", "off")
    f.refresh(1)
    await f.tick(amps=0)
    assert writes(f) == ["2"]
    f.set("charge_allowed", "on")
    f.refresh(1)
    _, o = await f.tick(amps=0, power=-0.04)
    control = f.actuator.goe_control
    ready = f.at + timedelta(seconds=5)
    assert control.next_wake(f.at) == ready
    state = control.planning_state(f.at, o)
    assert routine_off_remaining(f.at, state) == 5
    f.refresh(4.999999)
    await f.tick(amps=0, generation=2)
    assert writes(f) == ["2"]
    f.refresh(0.000001)
    await f.tick(generation=3)
    assert writes(f) == ["2"]
    await f.tick(amps=0, generation=4)
    assert writes(f) == ["2", "1"]
    f.refresh(0.1)
    await f.tick()
    f.refresh(1.999999)
    await f.tick()
    assert writes(f) == ["2", "1"]
    f.refresh(0.000001)
    await f.tick(generation=5)
    await f.tick(generation=5)
    assert writes(f) == ["2", "1", "2"]


@pytest.mark.parametrize(
    "field,bad,good",
    [
        ("charge_allowed", "on", "off"),
        ("charger_status", 3, 4),
        ("ev_status", 2, 4),
        ("power", -0.100, -0.099),
        ("power", 0.100, 0.099),
    ],
)
async def test_interrupted_stop_gets_no_credit(field, bad, good):
    f = ChargerFixture()
    await f.tick()
    if field != "power":
        f.set(field, bad)
    f.refresh(1.9)
    await f.tick(power=bad if field == "power" else 0)
    if field != "power":
        f.set(field, good)
    f.refresh(0.1)
    await f.tick(power=good if field == "power" else 0)
    f.refresh(1.99)
    await f.tick()
    assert not writes(f)
    f.refresh(0.01)
    await f.tick()
    assert writes(f) == ["2"]


async def test_issued_stop_needs_matching_withdrawal_even_after_epoch_change():
    f = ChargerFixture()
    await f.start()
    await f.tick(amps=0, required=True)
    sent = f.at
    f.actuator.ev_epoch += 1
    f.set("charge_allowed", "on")
    f.refresh(4)
    stamps = dict.fromkeys(f.rows, f.at)
    stamps[f.diagnostics["charge_allowed"]] = sent
    f.readings.received = stamps
    await f.tick()
    assert "force" in f.actuator.goe_control.pending
    f.set("charge_allowed", "off")
    f.refresh(1)
    f.readings.received = dict.fromkeys(f.rows, f.at)
    f.readings.received[f.diagnostics["charge_allowed"]] = sent
    await f.tick()
    assert "force" not in f.actuator.goe_control.pending
    assert f.actuator.goe_control.stopped_since == f.at
    assert writes(f) == ["2", "1"]
    f.refresh(2)
    await f.tick()
    assert writes(f) == ["2", "1", "2"]


async def test_missing_allowed_and_stale_stop_do_not_enable_an_epoch():
    f = ChargerFixture()
    await f.tick()
    f.refresh(31)
    await f.tick()
    assert not writes(f)
    f.actuator.ev_epoch += 1
    f.refresh(2)
    await f.tick()
    assert not writes(f)
    f.set("charge_allowed", "unavailable")
    f.refresh(2)
    await f.tick()
    assert "2" not in writes(f)
    assert f.readings.issue(f.at)


async def test_urgent_stop_preempts_hold_but_hands_off_vetoes_every_write():
    f = ChargerFixture()
    await f.start()
    f.actuator.ev_enabled = False
    await f.tick(amps=0, required=True)
    assert writes(f) == ["2"]
    f.actuator.ev_enabled = True
    await f.tick(amps=0, required=True)
    assert writes(f) == ["2", "1"]


@pytest.mark.parametrize("offset", [-1, 0, 3])
async def test_cached_or_future_device_frame_cannot_acknowledge_a_sent_start(offset):
    f = ChargerFixture()
    await f.tick()
    f.refresh(2)
    await f.tick()
    sent = f.at
    f.at += timedelta(seconds=2)
    received = dict.fromkeys(f.rows, f.at)
    received[f.diagnostics["heartbeat"]] = sent + timedelta(seconds=offset)
    f.set("heartbeat", f.readings.heartbeat + 1)
    f.readings.update(f.rows, f.at, received)
    assert f.readings.device_at == sent + timedelta(seconds=offset)
    await f.tick(amps=0)
    control = f.actuator.goe_control
    assert control.pending["force"] == (2, sent) and not control.allowed_since
    assert writes(f) == ["2"]


@pytest.mark.parametrize("offset", [-1, 0, 9])
async def test_new_matching_frame_confirms_start_even_with_skewed_permission_time(offset):
    f = ChargerFixture()
    await f.tick()
    f.refresh(2)
    await f.tick()
    sent = f.at
    f.rows[f.diagnostics["charge_allowed"]].update(
        last_updated=sent + timedelta(seconds=offset), state_received_at=sent)
    f.refresh(2)
    await f.tick(amps=0)
    control = f.actuator.goe_control
    assert "force" not in control.pending and control.allowed_since == f.at
    assert writes(f) == ["2"]
    f.refresh(5)
    await f.tick(amps=0)
    assert writes(f) == ["2", "1"]


async def test_no_start_or_phantom_ack_after_actual_write_guard_veto():
    f = ChargerFixture()
    await f.tick()
    f.refresh(2)
    f.actuator.start_guard = lambda _: False
    await f.tick()
    assert not writes(f) and not f.actuator.goe_control.pending
    f.actuator.start_guard = lambda _: True
    await f.tick()
    assert writes(f) == ["2"]
