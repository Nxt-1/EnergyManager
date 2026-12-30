"""SYNTHETIC go-e APIv2 readbacks; no installation or device access."""

import asyncio
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from energymanager.control import Command, GuardedActuator
from energymanager.domain import Capabilities, Observation
from energymanager.goe import GoEControl, GoEReadings


class ChargerFixture:
    def __init__(self):
        self.at = datetime(2026, 10, 25, 12, tzinfo=UTC)
        self.actuators = {key: f"select.synthetic_{key}" for key in ("force", "phase")}
        self.actuators.update(current="number.synthetic_current", ess_setpoint="number.synthetic_ess")
        self.diagnostics = {key: f"sensor.synthetic_{key}" for key in
                            ("ev_status", "charger_status", "charger_error", "heartbeat", "charge_allowed")}
        self.rows = {}
        for key, value in dict(force=1, phase=1, current=6, ev_status=3, charger_status=4, charge_allowed="off",
                               charger_error=0, heartbeat=0).items():
            entity = (self.actuators | self.diagnostics)[key]
            self.rows[entity] = {"state": str(value), "attributes": {}}
        self.rows[self.actuators["current"]]["attributes"] = {"unit_of_measurement": "A", "min": 6, "max": 16}
        self.rows[self.diagnostics["heartbeat"]]["attributes"] = {"unit_of_measurement": "s"}
        self.calls = []
        self.ignore = set()
        self.auto_model = True
        self.readings = GoEReadings(self.actuators, self.diagnostics)
        self.readings.update(deepcopy(self.rows), self.at)
        self.actuator = GuardedActuator(self, self.actuators, Capabilities(), enabled=True, charger=self.readings)
        self.incidents = []
        self.actuator.on_delivery_fault = lambda *_: self.incidents.append(self.actuator.delivery_reason)
        self.refresh(5)

    def set(self, key, value):
        self.rows[(self.actuators | self.diagnostics)[key]]["state"] = str(value)

    def refresh(self, seconds=5, *, heartbeat=True):
        self.at += timedelta(seconds=seconds)
        if heartbeat:
            self.set("heartbeat", (self.at - datetime(2026, 10, 25, 12, tzinfo=UTC)).total_seconds())
        self.readings.update(deepcopy(self.rows), self.at)

    async def service(self, domain, service, data):
        self.calls.append((domain, service, data))
        entity = data.get("entity_id")
        if entity in self.rows and entity not in self.ignore:
            self.rows[entity]["state"] = str(data.get("value", data.get("option")))
            if entity == self.actuators["force"] and self.auto_model:
                self.set("charger_status", 4 if str(data["option"]) == "1" else 3)
                self.set("ev_status", 3 if str(data["option"]) == "1" else 2)
                self.set("charge_allowed", "off" if str(data["option"]) == "1" else "on")

    async def tick(self, *, amps=6, phases=1, power=0, connected=True, generation=1, prepare=False, required=False):
        observation = Observation(self.at, 30, 7, connected, .4, 1, 0, ev_power_kw=power,
                                  ev_phases=1 if self.readings.code("phase") == 1 else 3,
                                  ev_phase_source="goe_selector")
        command = Command(generation, "SYNTHETIC", self.at, amps * phases * .23, 0, phases, amps, 4, "SYNTHETIC",
                          prepare_phase=prepare, required_stop=required)
        await self.actuator.apply(command, generation, observation)
        return command, observation

    async def advance(self, seconds, **target):
        for _ in range(seconds // 5):
            self.refresh(5)
            await self.tick(**target)

    async def start(self, *, amps=6):
        await self.tick(amps=amps)
        self.refresh(30)
        await self.tick(amps=amps)
        self.refresh()
        await self.tick(amps=amps)


async def test_negative_power_during_start_does_not_send_stop_or_latch_fault():
    f = ChargerFixture()
    await f.start()
    f.calls.clear()
    f.refresh()
    await f.tick(power=-.035)
    assert f.readings.code("force") == 2 and not f.incidents and not f.actuator.delivery_fault
    assert not any(call[2].get("entity_id") == f.actuators["force"] for call in f.calls)
    f.refresh()
    await f.tick(power=1.38)
    assert f.readings.code("force") == 2 and not f.incidents and not f.actuator.delivery_fault
    assert not any(call[2].get("entity_id") == f.actuators["force"] for call in f.calls)


async def test_controller_activity_distinguishes_restart_hold_start_ack_and_delivery_check():
    f = ChargerFixture()
    command, observation = await f.tick()
    control = f.actuator.goe_control
    deadline = f.actuator.resume_after
    calls = len(f.calls)
    view = control.view(f.at, observation, command)
    assert view["stage"] == "settling" and view["duration_seconds"] == 2
    assert view["until"] == deadline.isoformat() and view["timer"] == "Restart hold"
    # Reading the status must not change timing, write commands or confirm a pending operation.
    assert f.actuator.resume_after == deadline and len(f.calls) == calls
    f.refresh(30)
    command, observation = await f.tick()
    assert control.view(f.at, observation, command)["stage"] == "starting"
    f.refresh()
    command, observation = await f.tick()
    view = control.view(f.at, observation, command)
    assert view["stage"] == "power" and view["timer"] == "Delivery check"
    assert view["duration_seconds"] == 90
    command, observation = await f.tick(power=1.38)
    assert control.view(f.at, observation, command)["stage"] == "charging"
    command, observation = await f.tick(amps=0, required=True)
    assert control.view(f.at, observation, command)["stage"] == "stopping"
    f.refresh()
    command, observation = await f.tick(amps=0)
    assert control.view(f.at, observation, command)["stage"] == "idle"
    f.actuator.enabled = False
    assert control.view(f.at, observation, command)["stage"] == "disabled"


async def test_controller_activity_prioritizes_faults_stale_inputs_and_phase_waits():
    f = ChargerFixture()
    command, observation = await f.tick(phases=3)
    control = f.actuator.goe_control
    assert control.view(f.at, observation, command)["stage"] == "stopping"
    await f.advance(60, phases=3)
    command, observation = await f.tick(phases=3)
    assert control.view(f.at, observation, command)["stage"] == "settings"
    f.auto_model = False
    f.set("charger_status", 23)
    f.refresh()
    command, observation = await f.tick(phases=3)
    assert control.view(f.at, observation, command)["stage"] == "settings"
    f.refresh(30)
    command, observation = await f.tick(phases=3)
    view = control.view(f.at, observation, command)
    assert view["until"] is None and "readiness" in view["detail"]
    f.set("charger_error", 8)
    f.refresh()
    assert control.view(f.at, observation, command)["stage"] == "fault"
    await f.tick(phases=3)
    assert control.view(f.at, observation, command)["stage"] == "fault"
    f.actuator.delivery_fault = False
    f.refresh(31, heartbeat=False)
    assert control.view(f.at, observation, command)["stage"] == "blocked"


async def test_controller_activity_does_not_label_unfinished_stop_as_charging():
    f = ChargerFixture()
    command, observation = await f.tick(power=1.38)
    view = f.actuator.goe_control.view(f.at, observation, command)
    assert view["stage"] == "stopping" and view["until"] is None
    assert view["label"] == "Waiting for EV power to stop"


@pytest.mark.parametrize("early_power", [0, 1.38])
async def test_revisions_during_pending_start_neither_stop_nor_repeat_start(early_power):
    f = ChargerFixture()
    await f.tick()
    f.refresh(30)
    await f.tick()
    pending = f.actuator.goe_control.pending["force"]
    f.calls.clear()
    # Control ticks advance between the independent five-second readback samples.
    for generation in (2, 3, 4):
        f.at += timedelta(seconds=1)
        command, observation = await f.tick(generation=generation, power=early_power)
        assert f.actuator.goe_control.pending["force"] == pending
        assert f.actuator.goe_control.view(f.at, observation, command)["stage"] == "starting"
        assert not f.actuator.delivery_fault
    assert not [call for call in f.calls if call[2]["entity_id"] == f.actuators["force"]]
    f.refresh(2)
    await f.tick(generation=5, power=early_power)
    assert "force" not in f.actuator.goe_control.pending
    assert f.actuator.resume_after is None
    assert f.actuator.goe_control.status == "Charging command confirmed"


async def test_newer_revision_can_confirm_start_without_rewriting_an_already_matching_readback():
    f = ChargerFixture()
    await f.tick()
    f.refresh(30)
    await f.tick()
    f.refresh()
    f.calls.clear()
    await f.tick(generation=2, power=1.38)
    assert not [call for call in f.calls if call[2]["entity_id"] == f.actuators["force"]]
    assert f.actuator.resume_after is None and not f.actuator.delivery_fault


async def test_revisions_cannot_extend_an_unacknowledged_start_forever():
    f = ChargerFixture()
    f.ignore.add(f.actuators["force"])
    await f.tick()
    f.refresh(30)
    await f.tick()
    sent = f.at
    for generation in range(2, 8):
        f.refresh()
        await f.tick(generation=generation)
        assert f.actuator.delivery_fault == ((f.at - sent).total_seconds() >= 30)
    assert "force command was not confirmed within 30 seconds" in f.actuator.delivery_reason
    starts = [c for c in f.calls if c[2] == {"entity_id": f.actuators["force"], "option": "2"}]
    assert len(starts) == 1


@pytest.mark.parametrize("changed", ["stop", "phase", "fault", "stale", "disable"])
async def test_revision_continuation_does_not_bypass_real_stops_or_guards(changed):
    f = ChargerFixture()
    await f.tick()
    f.refresh(30)
    await f.tick()
    f.calls.clear()
    if changed == "disable":
        await f.actuator.stop(2)
    else:
        if changed == "fault":
            f.set("charger_error", 8)
            f.refresh(1)
        elif changed == "stale":
            f.refresh(31, heartbeat=False)
        await f.tick(generation=2, amps=0 if changed == "stop" else 6, phases=3 if changed == "phase" else 1,
                     required=True)
    writes = [c[2] for c in f.calls if c[2]["entity_id"] == f.actuators["force"]]
    assert writes and writes[0]["option"] == "1"
    assert not any(c.get("option") == "2" for c in writes)


async def test_current_only_change_during_pending_start_does_not_send_stop_or_restart_hold():
    f = ChargerFixture()
    await f.tick()
    f.refresh(30)
    await f.tick()
    pending = f.actuator.goe_control.pending["force"]
    f.calls.clear()
    await f.tick(generation=2, amps=8)
    f.refresh()
    await f.tick(generation=3, amps=8, power=1.84)
    assert not [c for c in f.calls if c[2]["entity_id"] == f.actuators["force"]]
    assert pending[1] < f.at and f.actuator.resume_after is None


async def test_revoked_unsent_start_does_not_create_a_phantom_pending_acknowledgement():
    f = ChargerFixture()
    generation = [1]
    f.actuator.generation = lambda: generation[0]
    original = f.service

    async def revoke_after_ess(domain, service, data):
        await original(domain, service, data)
        if data["entity_id"] == f.actuators["ess_setpoint"]:
            generation[0] += 1

    await f.tick()
    f.refresh(30)
    f.service = revoke_after_ess
    await f.tick()
    assert "force" not in f.actuator.goe_control.pending
    assert f.rows[f.actuators["force"]]["state"] == "1"
    f.service = original
    await f.tick(generation=2)
    assert f.rows[f.actuators["force"]]["state"] == "2"
    assert f.actuator.goe_control.pending["force"][0] == 2


@pytest.mark.parametrize("key", ["phase", "force"])
async def test_unchanged_pending_settings_and_stops_keep_original_timeout_across_revisions(key):
    f = ChargerFixture()
    f.ignore.add(f.actuators[key])
    amps, phases = (6, 3) if key == "phase" else (0, 1)
    if key == "force":
        f.set("force", 2)
        f.refresh()
    await f.tick(amps=amps, phases=phases)
    if key == "phase":
        await f.advance(60, phases=phases)
    original = f.actuator.goe_control.pending[key]
    for generation in range(2, 8):
        f.refresh()
        await f.tick(generation=generation, amps=amps, phases=phases)
        if generation < 7:
            assert f.actuator.goe_control.pending[key] == original
            assert not f.actuator.delivery_fault
    assert f.actuator.delivery_fault and key in f.actuator.delivery_reason
    values = [c[2] for c in f.calls if c[2]["entity_id"] == f.actuators[key]]
    # Escalation keeps the original deadline without repeating an accepted OFF.
    assert len(values) == 1


async def test_revoked_unsent_replacement_keeps_last_successful_current():
    f = ChargerFixture()
    f.ignore.add(f.actuators["current"])
    generation = [1]
    f.actuator.generation = lambda: generation[0]
    await f.tick(amps=8)
    control = f.actuator.goe_control
    assert control.issued_current_a == 8 and not control.pending
    original = f.service

    async def revoke_after_ess(domain, service, data):
        await original(domain, service, data)
        if data["entity_id"] == f.actuators["ess_setpoint"]:
            generation[0] += 1

    f.service = revoke_after_ess
    await f.tick(amps=6)
    assert control.issued_current_a == 8 and not control.pending
    f.service = original
    f.calls.clear()
    await f.tick(amps=6, generation=2)
    assert [c[2]["value"] for c in f.calls if c[2]["entity_id"] == f.actuators["current"]] == [6]
    assert control.issued_current_a == 6 and not control.pending


async def test_unknown_service_response_keeps_pending_evidence_for_new_revision_readback():
    f = ChargerFixture()
    await f.tick()
    f.refresh(30)
    original = f.service

    async def accepted_but_response_lost(domain, service, data):
        await original(domain, service, data)
        if data == {"entity_id": f.actuators["force"], "option": "2"}:
            raise RuntimeError("SYNTHETIC response lost after device accepted start")

    f.service = accepted_but_response_lost
    with pytest.raises(RuntimeError, match="response lost"):
        await f.tick()
    assert f.actuator.goe_control.pending["force"][0] == 2
    f.service = original
    f.calls.clear()
    f.refresh()
    await f.tick(generation=2, power=1.38)
    assert not [c for c in f.calls if c[2]["entity_id"] == f.actuators["force"]]
    assert "force" not in f.actuator.goe_control.pending


async def test_revoked_unsent_stop_cannot_erase_an_active_restart_hold():
    f = ChargerFixture()
    await f.tick()
    deadline = f.actuator.resume_after
    f.set("force", 2)  # External change while the controller is still holding a restart.
    f.refresh()
    generation = [1]
    f.actuator.generation = lambda: generation[0]
    original = f.service

    async def revoke_after_ess(domain, service, data):
        await original(domain, service, data)
        if data["entity_id"] == f.actuators["ess_setpoint"]:
            generation[0] += 1

    f.service = revoke_after_ess
    await f.tick()
    assert f.actuator.resume_after == deadline
    assert "force" not in f.actuator.goe_control.pending


async def test_missing_current_echo_does_not_hold_start_or_fault_on_new_target():
    f = ChargerFixture()
    f.ignore.add(f.actuators["current"])
    await f.tick(amps=8)
    f.refresh(1.99)
    await f.tick(amps=8)
    assert not any(c[2].get("option") == "2" for c in f.calls)
    f.refresh(.01)
    await f.tick(amps=8)
    assert f.actuator.goe_control.pending == {"force": (2, f.at)}
    await f.advance(35, amps=8, power=1.84)
    command, o = await f.tick(amps=8, power=1.84)
    control = f.actuator.goe_control
    state = control.planning_state(f.at, o)
    assert (state["current_a"], state["issued_current_a"], state["pending"]) == (6, 8, {})
    view = control.view(f.at, o, command)
    assert view["stage"] == "charging" and view["settings_reached"]
    assert view["confirmed"]["current"] == "6"
    await f.tick(amps=6, power=1.84, generation=2)
    f.refresh(5)
    await f.tick(amps=6, power=1.61, generation=3)
    assert [d["value"] for _, _, d in f.calls if "current" in d["entity_id"]] == [8, 7, 6]
    assert [d["option"] for _, _, d in f.calls if "option" in d] == ["2"]
    assert not f.incidents and not control.pending


async def test_start_confirmation_precedes_delivery_watchdog_and_current_changes_stay_live():
    f = ChargerFixture()
    await f.start(amps=8)
    await f.tick(amps=8, power=1.84)
    assert not f.actuator.delivery_fault
    f.calls.clear()
    await f.tick(amps=6, power=1.84)
    assert f.calls[-1][2] == {"entity_id": f.actuators["current"], "value": 7}
    assert not any(c[2].get("entity_id") == f.actuators["force"] for c in f.calls)


async def test_normal_two_minute_pause_and_wait_car_do_not_trigger_90_second_fault():
    f = ChargerFixture()
    await f.start()
    f.auto_model = False
    f.set("charger_status", 24)
    f.set("ev_status", 3)
    f.refresh()
    await f.tick()
    for _ in range(22):
        f.refresh()
        await f.tick()
    assert not f.actuator.delivery_fault and f.actuator.charging_since is None
    assert f.actuator.goe_control.status == "Minimum charging pause"
    f.set("charger_status", 3)
    f.set("ev_status", 2)
    f.refresh()
    await f.tick(power=1.38)
    assert not f.actuator.delivery_fault


@pytest.mark.parametrize("car,status,reason", [(2, 28, "OCPP"), (4, 3, "complete")])
async def test_waiting_has_bounded_escalation_without_reboot(car, status, reason):
    f = ChargerFixture()
    await f.start()
    f.auto_model = False
    f.set("charger_status", status)
    f.set("ev_status", car)
    f.refresh()
    await f.tick()
    f.refresh(114)  # Five seconds since the first confirmed non-delivering frame.
    await f.tick()
    assert not f.actuator.delivery_fault
    f.refresh(1)
    await f.tick()
    assert f.actuator.delivery_fault and reason in f.incidents[0]
    assert "2 minutes" in f.incidents[0]


@pytest.mark.parametrize("code", [1, 2, 3, 4, 5, 8, 9, 10, 13, 14, 16, 255])
async def test_reported_errors_stop_and_can_never_be_rebooted(code):
    f = ChargerFixture()
    f.set("charger_error", code)
    f.refresh()
    await f.tick()
    assert f.actuator.delivery_fault and str(code) in f.incidents[0]


async def test_confirmed_healthy_non_delivery_stops_without_a_reboot():
    f = ChargerFixture()
    await f.start()
    f.refresh(90)
    await f.tick()
    assert f.actuator.delivery_fault
    assert f.rows[f.actuators["force"]]["state"] == "1"
    assert not any(call[0] == "button" for call in f.calls)


@pytest.mark.parametrize("seconds,car", [(90, 2), (120, 4)])
async def test_reconnect_discards_unobserved_delivery_and_wait_time(seconds, car):
    f = ChargerFixture()
    await f.start()
    f.set("ev_status", car)
    f.refresh()
    await f.tick()
    f.actuator.ev_epoch += 1
    f.refresh(seconds + 5)
    await f.tick()
    assert not f.incidents and f.actuator.goe_control.no_power_since == f.at
    await f.advance(seconds - 5)
    assert not f.incidents
    await f.advance(5)
    assert len(f.incidents) == 1


async def test_reconnect_keeps_the_issued_command_deadline():
    f = ChargerFixture()
    f.ignore.add(f.actuators["force"])
    await f.tick()
    f.refresh(5)
    await f.tick()
    assert f.actuator.goe_control.pending["force"] == (2, f.at)
    f.actuator.ev_epoch += 1
    f.refresh(31)
    await f.tick()
    assert "force command was not confirmed" in f.incidents[0]


async def test_phase_write_timeout_alerts_and_ess_keeps_receiving_commands():
    f = ChargerFixture()
    f.ignore.add(f.actuators["phase"])
    await f.tick(phases=3)
    await f.advance(60, phases=3)
    assert f.actuator.target_phase == 3
    f.refresh(30)
    await f.tick(phases=3)
    assert f.actuator.delivery_fault and "phase" in f.incidents[0]
    count = len([c for c in f.calls if c[2].get("entity_id") == f.actuators["ess_setpoint"]])
    f.refresh()
    await f.tick(phases=3)
    assert len([c for c in f.calls if c[2].get("entity_id") == f.actuators["ess_setpoint"]]) == count + 1


async def test_phase_readback_does_not_bypass_active_transition_and_it_eventually_times_out():
    f = ChargerFixture()
    f.auto_model = False
    await f.tick(phases=3)
    await f.advance(60, phases=3)
    assert "phase" in f.actuator.goe_control.pending
    f.set("charger_status", 23)
    f.refresh()
    await f.tick(phases=3)
    assert f.actuator.awaiting_phase == 3
    assert f.rows[f.actuators["force"]]["state"] == "1"
    f.refresh(780)
    await f.tick(phases=3)
    assert f.actuator.delivery_fault and "phase change timed out" in f.incidents[0]


async def test_unchanged_device_heartbeat_expires_even_with_successful_ha_reads():
    f = ChargerFixture()
    f.set("heartbeat", 2165)
    f.refresh(heartbeat=False)
    assert f.readings.device_at == f.at and not f.readings.issue(f.at)
    f.refresh(31, heartbeat=False)
    assert "cached" in f.readings.issue(f.at)
    await f.tick()
    assert f.rows[f.actuators["force"]]["state"] == "1"
    f.refresh(30, heartbeat=False)
    await f.tick()
    assert f.actuator.delivery_fault


@pytest.mark.parametrize("key,value", [("ev_status", "Charging"), ("charger_status", "unavailable"),
                                       ("charger_error", "none"), ("heartbeat", "nan")])
async def test_missing_invalid_numeric_readings_pause_only_ev(key, value):
    f = ChargerFixture()
    f.set(key, value)
    f.refresh(heartbeat=key != "heartbeat")
    assert f.readings.issue(f.at)
    # Construct explicitly because invalid phase-independent diagnostics are the subject.
    await f.tick()
    assert f.calls[0][2]["entity_id"] == f.actuators["ess_setpoint"]
    assert not any(c[2].get("option") == "2" for c in f.calls)


async def test_charger_limits_do_not_silently_raise_or_exceed_installation_limits():
    f = ChargerFixture()
    f.rows[f.actuators["current"]]["attributes"].update(min=10, max=13)
    f.set("current", 10)
    f.refresh()
    await f.tick(amps=6)
    assert f.actuator.delivery_fault and "10–13" in f.incidents[0]
    assert not any(c[2].get("entity_id") == f.actuators["current"] for c in f.calls)


def test_coarse_uptime_is_rejected_and_new_samples_are_needed_after_missing_data():
    f = ChargerFixture()
    f.rows[f.diagnostics["heartbeat"]]["attributes"]["unit_of_measurement"] = "h"
    f.refresh()
    assert "whole hours" in f.readings.issue(f.at)
    f.rows[f.diagnostics["heartbeat"]]["attributes"]["unit_of_measurement"] = "s"
    f.refresh(0, heartbeat=False)
    assert "advancing" in f.readings.issue(f.at)
    f.refresh()
    assert f.readings.issue(f.at) is None


async def test_fault_manager_checks_current_error_before_acknowledgement(tmp_path):
    from test_ev_faults import installation, detect

    app, ha, manager, clock = installation(tmp_path)
    await detect(app, clock)
    f = ChargerFixture()
    f.at = clock[0]
    f.set("charger_error", 13)
    f.refresh(0)
    app.actuator.charger = f.readings
    app.actuator.goe_control = GoEControl(app.actuator, f.readings)
    await manager.step()
    assert manager.current["status"] == "unresolved"
    assert not any(c[0] == "button" for c in ha.calls)
    with pytest.raises(ValueError, match="fault must clear"):
        manager.acknowledge(manager.current["id"])
    app.store.close()


async def test_runtime_limits_replan_without_increasing_the_configured_maximum(tmp_path):
    from test_ev_faults import installation

    app, _, manager, clock = installation(tmp_path)
    f = ChargerFixture()
    app.actuator.charger = f.readings
    app.actuator.goe_control = GoEControl(app.actuator, f.readings)
    f.rows[f.actuators["current"]]["attributes"].update(min=10, max=32)
    f.set("current", 10)
    f.refresh()
    clock[0] = f.at
    old_revision = app.revision
    manager.update_limits()
    assert app.revision == old_revision + 1 and not app.ev_valid
    assert app.controller.c.minimum_current_a == 10
    assert app.controller.c.maximum_current_a == app.actuator.c.maximum_current_a == 16
    assert app.build_snapshot().capabilities.minimum_current_a == 10
    manager.update_limits()
    assert app.revision == old_revision + 1
    await asyncio.gather(*app.protective_tasks)
    app.store.close()


async def test_charging_can_resume_after_confirmed_phase_change():
    f = ChargerFixture()
    await f.tick(phases=3)
    await f.advance(60, phases=3)
    f.refresh()
    await f.tick(phases=3)
    f.refresh(30)
    await f.tick(phases=3)
    f.refresh()
    await f.tick(phases=3, power=4.14)
    assert f.rows[f.actuators["force"]]["state"] == "2"
    assert f.actuator.target_phase is None and not f.actuator.delivery_fault


async def test_power_continuing_after_stop_notifies_without_reboot():
    f = ChargerFixture()
    await f.tick(amps=0, power=1.38)
    f.refresh(30)
    await f.tick(amps=0, power=1.38)
    assert f.actuator.delivery_fault and "power did not stop" in f.incidents[0]
    f.refresh(12)
    command, observation = await f.tick(amps=0, power=1.38)
    assert "power still flowing" in f.actuator.goe_control.view(f.at, observation, command)["label"]
    assert sum(d.get("option") == "1" for _, _, d in f.calls) == 1


@pytest.mark.parametrize("power", [0, 1.3])
async def test_master_off_issues_one_final_command_per_device_and_releases(tmp_path, power):
    from test_ev_faults import installation

    app, ha, manager, clock = installation(tmp_path)
    f = ChargerFixture()
    app.actuator.charger = f.readings
    control = app.actuator.goe_control = GoEControl(app.actuator, f.readings)
    control.pending["force"] = 2, clock[0]
    control.start_requested_at = clock[0]
    await app.actuator.stop(app.revision)
    assert not app.actuator.enabled and "force" not in control.pending
    assert control.start_requested_at is None and control.stopped_since is None
    clock[0] += timedelta(seconds=31)
    app.observation = replace(app.observation, at=clock[0], ev_power_kw=power)
    await manager.step()
    assert manager.current is None and not app.actuator.delivery_fault
    assert [data for _, _, data in ha.calls] == [
        {"entity_id": "select.force", "option": "1"}, {"entity_id": "number.ess", "value": 0}]
    app.store.close()



async def test_stop_supersedes_an_unconfirmed_start_even_if_old_frame_shows_stopped():
    f = ChargerFixture()
    await f.tick()
    f.refresh(30)
    await f.tick()
    assert f.actuator.goe_control.pending["force"][0] == 2
    f.calls.clear()
    await f.tick(amps=0, required=True)
    assert any(c[2] == {"entity_id": f.actuators["force"], "option": "1"} for c in f.calls)


async def test_cancelled_phase_request_can_restart_without_a_cooldown_or_stale_timeout():
    f = ChargerFixture()
    await f.tick(phases=3, amps=16)
    await f.advance(60, phases=3, amps=16)
    assert "phase" in f.actuator.goe_control.pending
    f.refresh()
    await f.tick(amps=0)
    assert f.actuator.goe_control.phase_started is None
    assert f.rows[f.actuators["force"]]["state"] == "1"
    f.refresh(60)
    await f.tick(phases=3, amps=9)
    assert f.rows[f.actuators["current"]]["state"] == "9"
    # After the gap, the ordinary same-phase restart needs two fresh stopped seconds.
    assert f.rows[f.actuators["force"]]["state"] == "1"
    f.refresh(2)
    await f.tick(phases=3, amps=9)
    assert f.rows[f.actuators["force"]]["state"] == "2"
    f.refresh()
    await f.tick(phases=3, amps=9, power=5.8)
    assert not f.actuator.delivery_fault


@pytest.mark.parametrize("transition", [22, 23])
async def test_finished_charger_transition_resumes_without_waiting_another_dwell(transition):
    f = ChargerFixture()
    f.auto_model = False
    await f.tick(phases=3, amps=16)
    await f.advance(60, phases=3, amps=16)
    assert "phase" in f.actuator.goe_control.pending
    f.set("charger_status", transition)
    f.refresh()
    await f.tick(phases=3, amps=16)
    assert f.actuator.target_phase == f.actuator.awaiting_phase == 3
    assert f.rows[f.actuators["current"]]["state"] == "6"
    assert f.rows[f.actuators["force"]]["state"] == "1"
    f.set("charger_status", 4)
    f.refresh()
    await f.tick(phases=3, amps=9)
    assert f.actuator.target_phase is None
    assert f.rows[f.actuators["current"]]["state"] == "9"
    assert f.rows[f.actuators["force"]]["state"] == "2"
    f.refresh(25)
    await f.tick(phases=3, amps=9)
    assert f.rows[f.actuators["force"]]["state"] == "2"


def test_malformed_current_attributes_pause_ev_without_breaking_the_status_api():
    f = ChargerFixture()
    f.rows[f.actuators["current"]]["attributes"] = None
    f.refresh()
    assert f.readings.issue(f.at)
    assert f.readings.view(f.at)["current_limits"] == {"min": None, "max": None}


async def test_delivery_timer_restarts_at_current_write_without_waiting_for_echo():
    f = ChargerFixture()
    await f.start()
    f.ignore.add(f.actuators["current"])
    f.refresh(10)
    await f.tick(amps=8)
    assert f.actuator.charging_since == f.at
    f.refresh(89)
    await f.tick(amps=8)
    assert not f.actuator.delivery_fault
    f.refresh(1)
    await f.tick(amps=8)
    assert f.actuator.delivery_fault and "90 seconds" in f.incidents[0]


async def test_stop_after_a_current_write_cannot_leave_a_future_stale_timeout():
    f = ChargerFixture()
    f.ignore.add(f.actuators["current"])
    await f.tick(amps=8)
    await f.tick(amps=0)
    f.refresh(300)
    f.ignore.clear()
    await f.tick(amps=8)
    f.refresh()
    await f.tick(amps=8)
    assert not f.actuator.delivery_fault


async def test_acknowledgement_after_stationary_fault_does_not_create_another_incident(tmp_path):
    from test_ev_faults import installation

    app, ha, manager, clock = installation(tmp_path)
    f = ChargerFixture()
    app.actuator.charger = f.readings
    control = app.actuator.goe_control = GoEControl(app.actuator, f.readings)
    for entity in (f.actuators["force"], f.diagnostics["charge_allowed"]):
        f.rows[entity].update(last_updated=f.at, state_received_at=f.at)

    async def sample(seconds):
        f.refresh(seconds)
        clock[0] = f.at
        app.observation = replace(app.observation, at=f.at)
        command = Command(app.revision, None, f.at, 0, 0, 1, 0, 0, "SYNTHETIC", required_stop=True)
        await app.actuator.apply_ev(command, app.revision, app.observation)
        return command

    command = await sample(1)
    control.fault(command, app.observation, "SYNTHETIC earlier vehicle fault")
    await manager.step()
    assert manager.current["status"] == "unresolved"
    for seconds in (1, 11, 11, 9):
        await sample(seconds)
    manager.acknowledge(manager.current["id"])
    await asyncio.gather(*app.protective_tasks)
    for seconds in (1, 21, 12):
        await sample(seconds)
    assert manager.current["status"] == "acknowledged"
    assert not app.actuator.delivery_fault and "force" not in control.pending
    assert not [call for call in ha.calls if call[0] == "select"]
    app.store.close()


@pytest.mark.parametrize("updated", [(), ("force",), ("charge_allowed",), ("force", "charge_allowed")])
async def test_redundant_stop_during_fault_needs_no_change_to_unchanged_entities(tmp_path, updated):
    from test_ev_faults import installation

    app, ha, manager, clock = installation(tmp_path)
    f = ChargerFixture()
    app.actuator.charger = f.readings
    control = app.actuator.goe_control = GoEControl(app.actuator, f.readings)
    entities = f.actuators | f.diagnostics
    for key in ("force", "charge_allowed"):
        f.rows[entities[key]].update(last_updated=f.at, state_received_at=f.at)

    async def sample(seconds, quality="measured", dispatch=True):
        f.refresh(seconds)
        clock[0] = f.at
        app.observation = replace(app.observation, at=f.at, quality=quality)
        command = Command(app.revision, None, f.at, 0, 0, 1, 0, 0, "SYNTHETIC", required_stop=True)
        if dispatch:
            await app.actuator.apply_ev(command, app.revision, app.observation)
        return command

    original = await sample(1, dispatch=False)
    control.fault(original, app.observation, "SYNTHETIC earlier vehicle fault")
    await manager.step()
    identity = manager.current["id"]
    await sample(1, "unknown")
    assert control.pending["force"] == (1, f.at)
    for key in updated:
        stamp = f.at + timedelta(seconds=.5)
        f.rows[entities[key]].update(last_updated=stamp, state_received_at=stamp)
    await sample(1)
    assert "force" not in control.pending and control.stopped_since is None
    for _ in range(4):
        await sample(11)
    manager.acknowledge(identity)
    await asyncio.gather(*app.protective_tasks)
    await sample(.026)
    assert manager.current["id"] == identity and manager.current["status"] == "acknowledged"
    assert not app.actuator.delivery_fault
    assert [data["option"] for domain, _, data in ha.calls if domain == "select"] == ["1"]
    app.store.close()


async def test_unchanged_permission_does_not_block_a_force_change_or_skip_restart_hold():
    f = ChargerFixture()
    f.set("force", 0)
    f.rows[f.diagnostics["charge_allowed"]].update(last_updated=f.at, state_received_at=f.at)
    f.refresh(1)
    await f.tick(amps=0)
    f.refresh(1)
    await f.tick()
    assert "force" not in f.actuator.goe_control.pending
    assert [d["option"] for domain, _, d in f.calls if domain == "select"] == ["1"]
    f.refresh(2)
    await f.tick()
    assert [d["option"] for domain, _, d in f.calls if domain == "select"] == ["1", "2"]


async def test_successful_disable_while_stopped_can_reconcile_after_reenable():
    f = ChargerFixture()
    for key in ("force", "charge_allowed"):
        f.rows[(f.actuators | f.diagnostics)[key]].update(last_updated=f.at, state_received_at=f.at)
    f.refresh(1)
    await f.actuator.stop(1)
    control = f.actuator.goe_control
    control.reset()
    f.actuator.enabled = True
    await f.tick(amps=0)
    assert "force" not in control.pending and not f.incidents
    f.refresh(35)
    await f.tick(amps=0)
    assert "force" not in control.pending and not f.incidents
    assert control.stopped_since == f.at


async def test_lost_stop_response_needs_new_device_frame_and_matching_permission():
    f = ChargerFixture()
    control = f.actuator.goe_control
    f.actuator.delivery_fault = True
    for key in ("force", "charge_allowed"):
        f.rows[(f.actuators | f.diagnostics)[key]].update(last_updated=f.at, state_received_at=f.at)
    f.refresh(1)
    original = f.service

    async def lost(domain, service, data):
        if domain == "select":
            raise RuntimeError("SYNTHETIC response lost")
        await original(domain, service, data)

    f.service = lost
    with pytest.raises(RuntimeError, match="response lost"):
        await f.tick(amps=0, power=.3)
    f.service = original
    f.set("charge_allowed", "on")
    f.refresh(5)
    await f.tick(amps=0)
    assert "force" in control.pending
    f.set("charge_allowed", "off")
    f.refresh(1)
    await f.tick(amps=0)
    assert "force" not in control.pending
    f.actuator.delivery_fault = False
    control.reset()
    f.refresh(26)
    await f.tick(amps=0)
    assert not f.incidents


async def test_live_steps_do_not_depend_on_new_device_or_entity_timestamps():
    f = ChargerFixture()
    await f.start()
    control = f.actuator.goe_control
    f.rows[f.actuators["current"]].update(last_updated=f.at, state_received_at=f.at)
    await f.tick(amps=10, power=1.38)
    f.refresh(1)
    await f.tick(amps=10, power=2.3)
    assert "current" not in control.pending
    await f.tick(amps=6, power=2.3)
    f.refresh(1, heartbeat=False)
    await f.tick(amps=6, power=2.07)
    assert control.issued_current_a == 9 and not control.pending
    f.refresh(5, heartbeat=False)
    await f.tick(amps=6, power=2.07)
    assert control.issued_current_a == 8 and not control.pending
    assert [d["value"] for _, _, d in f.calls if d["entity_id"] == f.actuators["current"]] == [10, 9, 8]
    f.refresh(1)
    await f.tick(amps=6, power=1.84)
    assert "current" not in control.pending


async def test_fault_stop_after_unplug_reacts_to_neutral_then_leaves_confirmed_stop_alone():
    f = ChargerFixture()
    f.actuator.delivery_fault = True
    f.auto_model = False
    f.set("ev_status", 1)
    f.refresh()
    await f.tick(amps=0, connected=False)
    assert not f.actuator.goe_control.pending
    f.set("force", 0)
    f.set("charge_allowed", "on")
    f.set("charger_status", 15)
    f.refresh(1)
    await f.tick(amps=0, connected=False)
    assert f.actuator.goe_control.pending["force"] == (1, f.at)
    f.set("charge_allowed", "off")
    f.set("charger_status", 4)
    await f.advance(35, amps=0, connected=False)
    assert not f.actuator.goe_control.pending and f.actuator.goe_control.stopped_since is None
    assert [c[2]["option"] for c in f.calls if c[2]["entity_id"] == f.actuators["force"]] == ["1"]


@pytest.mark.parametrize("cause", ["stale", "permission", "power", "pending_start"])
async def test_fault_stop_requires_consistent_evidence(cause):
    f = ChargerFixture()
    f.actuator.delivery_fault = True
    if cause == "permission":
        f.set("charge_allowed", "on")
    if cause == "pending_start":
        f.actuator.goe_control.pending["force"] = 2, f.at
    f.refresh(31, heartbeat=cause != "stale")
    await f.tick(amps=0, power=.1 if cause == "power" else 0)
    assert f.actuator.goe_control.pending["force"] == (1, f.at)
    assert f.calls[-1][2] == {"entity_id": f.actuators["force"], "option": "1"}


async def test_a_measured_unplugged_stop_releases_the_next_independent_stop():
    f = ChargerFixture()
    await f.start()
    f.refresh(6)
    await f.tick(amps=0, power=1.38)
    f.set("ev_status", 1)
    f.refresh(5)
    await f.tick(amps=0, connected=False)
    assert f.actuator.goe_control.stop_sent is None
    f.set("force", 0)
    f.set("charge_allowed", "on")
    f.set("ev_status", 2)
    f.refresh(1)
    await f.tick(amps=0, power=1.38)
    assert sum(d.get("option") == "1" for _, _, d in f.calls) == 2


async def test_fault_stop_accepts_delayed_confirmation_without_moving_first_request():
    f = ChargerFixture()
    await f.start()
    f.calls.clear()
    f.actuator.delivery_fault = True
    f.ignore.add(f.actuators["force"])
    await f.tick(amps=0, power=1.38)
    control = f.actuator.goe_control
    first = control.pending["force"]
    f.refresh(11)
    await f.tick(amps=0, power=1.38)
    assert len([c for c in f.calls if c[2]["entity_id"] == f.actuators["force"]]) == 1
    assert control.pending["force"] == first
    f.set("force", 1)
    f.set("charge_allowed", "off")
    f.set("charger_status", 4)
    f.set("ev_status", 3)
    for entity in (f.actuators["force"], f.diagnostics["charge_allowed"]):
        f.rows[entity]["last_updated"] = first[1] + timedelta(seconds=3)
    f.refresh(1)
    await f.tick(amps=0)
    assert "force" not in control.pending
    f.calls.clear()
    await f.advance(35, amps=0)
    assert not [c for c in f.calls if c[2]["entity_id"] == f.actuators["force"]]


@pytest.mark.parametrize("fault", [True, False])
async def test_only_a_temporary_rejection_retries_off_and_preserves_deadline(fault):
    from energymanager.adapters import TemporaryServiceRejection

    f = ChargerFixture()
    await f.start()
    f.refresh()
    f.actuator.delivery_fault = fault
    first = f.at
    attempts = []
    original = f.service

    async def reject_once(domain, service, data):
        if domain == "select":
            assert data["option"] == "1"
            attempts.append(f.at)
            if len(attempts) == 1:
                raise TemporaryServiceRejection("SYNTHETIC busy")
            return  # Successful submission, no physical response.
        await original(domain, service, data)

    f.service = reject_once
    with pytest.raises(TemporaryServiceRejection):
        await f.tick(amps=0, power=1.38)
    for _ in range(31):
        f.refresh(1)
        await f.tick(amps=0, power=1.38)
    assert attempts == [first, first + timedelta(seconds=10)]
    assert f.actuator.goe_control.pending["force"] == (1, first)
    assert f.actuator.delivery_fault


@pytest.mark.parametrize("failure", [RuntimeError("SYNTHETIC bad call"), TimeoutError()])
async def test_uncertain_or_permanent_stop_failure_is_reported_once(failure):
    f = ChargerFixture()
    await f.start()
    f.refresh()
    f.actuator.delivery_fault = True
    original = f.service
    attempts = []

    async def reject(domain, service, data):
        if domain == "select":
            attempts.append(f.at)
            raise failure
        await original(domain, service, data)

    f.service = reject
    with pytest.raises(type(failure)):
        await f.tick(amps=0, power=1.38)
    await f.advance(35, amps=0, power=1.38)
    assert len(attempts) == 1


async def test_no_retry_after_measured_stop_follows_temporary_rejection():
    from energymanager.adapters import TemporaryServiceRejection

    f = ChargerFixture()
    f.actuator.delivery_fault = True
    original = f.service

    async def reject(domain, service, data):
        if domain == "select":
            raise TemporaryServiceRejection("SYNTHETIC busy")
        await original(domain, service, data)

    f.service = reject
    with pytest.raises(TemporaryServiceRejection):
        await f.tick(amps=0, power=1.38)
    await f.advance(20, amps=0)
    assert "force" not in f.actuator.goe_control.pending
    assert f.actuator.goe_control.stop_retry_at is None



@pytest.mark.parametrize("old", ["force", "charge_allowed"])
async def test_fault_reset_accepts_matching_device_frame_with_unchanged_field_timestamp(old):
    f = ChargerFixture()
    await f.start()
    f.actuator.delivery_fault = True
    f.rows[(f.actuators | f.diagnostics)[old]]["last_updated"] = f.at
    await f.tick(amps=0, power=1.38)
    control = f.actuator.goe_control
    assert "force" in control.pending
    f.refresh(11)
    await f.tick(amps=0)
    f.actuator.delivery_fault = False
    control.reset()
    assert "force" not in control.pending
    f.refresh(19)
    await f.tick(amps=0)
    assert not f.incidents


async def test_incident_storage_failure_cannot_prevent_fault_stop():
    f = ChargerFixture()
    f.set("charger_error", 13)
    f.refresh()

    def full_disk(*_):
        raise RuntimeError("SYNTHETIC evidence storage failure")

    f.actuator.on_delivery_fault = full_disk
    with pytest.raises(RuntimeError, match="storage failure"):
        await f.tick()
    assert f.actuator.delivery_fault
    assert f.calls[-1][2] == {"entity_id": f.actuators["force"], "option": "1"}


async def test_error_during_pending_start_sends_a_new_stop_immediately():
    f = ChargerFixture()
    await f.tick()
    f.refresh(30)
    f.actuator.goe_control.stop_sent = f.at
    await f.tick()
    f.set("charger_error", 13)
    f.refresh(1)
    await f.tick()
    assert f.calls[-1][2] == {"entity_id": f.actuators["force"], "option": "1"}


async def test_restart_waits_two_seconds_without_resetting_for_ticks_current_or_plan_updates():
    f = ChargerFixture()
    await f.tick()
    ready = f.actuator.resume_after
    f.refresh(.5)
    await f.tick(amps=8, generation=2)
    f.refresh(.5)
    await f.tick(amps=8, generation=2)
    f.refresh(.9)
    await f.tick(amps=8, generation=2)
    assert f.actuator.resume_after == ready
    assert f.rows[f.actuators["force"]]["state"] == "1"
    assert f.actuator.charging_since is None and not f.incidents
    assert len([c for c in f.calls if c[2]["entity_id"] == f.actuators["ess_setpoint"]]) == 4
    f.refresh(.1)
    await f.tick(amps=8, generation=2)
    assert f.rows[f.actuators["force"]]["state"] == "2"


async def test_short_stop_waits_remaining_time_but_a_long_stop_does_not_add_another_pause():
    f = ChargerFixture()
    await f.start()
    f.refresh(5)
    await f.tick(amps=0, power=1.38)
    f.refresh()
    await f.tick(amps=0)
    f.refresh(1)
    await f.tick()
    assert f.rows[f.actuators["force"]]["state"] == "1"
    f.refresh(1)
    await f.tick()
    assert f.rows[f.actuators["force"]]["state"] == "2"
    f.refresh()
    await f.tick(power=1.38)
    f.refresh(5)
    await f.tick(amps=0, power=1.38)
    f.refresh()
    await f.tick(amps=0)
    await f.advance(60, amps=0)
    await f.tick()
    assert f.rows[f.actuators["force"]]["state"] == "2"
    assert not f.incidents


@pytest.mark.parametrize("initial,target", [(1, 3), (3, 1)])
async def test_phase_change_prepares_six_then_restarts_at_requested_current(initial, target):
    f = ChargerFixture()
    for key in ("phase", "force", "current", "charge_allowed"):
        f.rows[(f.actuators | f.diagnostics)[key]].update(last_updated=f.at, state_received_at=f.at)
    f.actuator.c = replace(f.actuator.c, phase_dwell_seconds=900)
    f.set("phase", 2 if initial == 3 else 1)
    f.set("force", 2)
    f.set("current", 16)
    f.refresh()
    await f.tick(amps=16, phases=target, power=2)
    assert f.calls[-1][2] == {"entity_id": f.actuators["force"], "option": "1"}
    f.refresh()
    await f.tick(amps=16, phases=target)
    stopped = f.at
    await f.advance(55, amps=16, phases=target)
    assert not any(c[2]["entity_id"] == f.actuators["phase"] for c in f.calls)
    f.refresh(5)
    await f.tick(amps=16, phases=target)
    assert f.at - stopped == timedelta(seconds=60)
    assert "phase" in f.actuator.goe_control.pending
    assert f.rows[f.actuators["current"]]["state"] == "6"
    assert f.rows[f.actuators["force"]]["state"] == "1"
    f.calls.clear()
    f.refresh()
    await f.tick(amps=16, phases=target)
    assert [d for _, _, d in f.calls if d["entity_id"] != f.actuators["ess_setpoint"]] == [
        {"entity_id": f.actuators["current"], "value": 16},
        {"entity_id": f.actuators["force"], "option": "2"},
    ]
    f.refresh()
    await f.tick(amps=16, phases=target, power=-.02)
    assert f.rows[f.actuators["current"]]["state"] == "16"
    assert f.actuator.goe_control.restart_phase == target
    f.refresh()
    await f.tick(amps=16, phases=target, power=3.3 * target)
    assert f.actuator.goe_control.restart_phase is None
    assert not f.incidents


@pytest.mark.parametrize("target", [1, 3])
@pytest.mark.parametrize("field,bad,good", [
    ("charge_allowed", "on", "off"), ("charger_status", 3, 4), ("ev_status", 2, 4),
    ("charger_status", 22, 4), ("charger_status", 23, 4),
])
async def test_phase_selection_requires_continuous_confirmed_stop(target, field, bad, good):
    f = ChargerFixture()
    control = f.actuator.goe_control
    f.set("phase", 2 if target == 1 else 1)
    f.refresh()
    await f.tick(phases=target)
    await f.advance(50, phases=target)
    f.set(field, bad)
    f.refresh(5)
    command, observation = await f.tick(phases=target)
    assert control.planning_state(f.at, observation)["stopped_since"] is None
    assert control.view(f.at, observation, command)["until"] is None
    assert control.next_wake(f.at) is None

    f.set(field, good)
    f.refresh(5)
    command, observation = await f.tick(phases=target)
    ready = f.at + timedelta(seconds=60)
    assert control.planning_state(f.at, observation)["stopped_since"] == f.at.isoformat()
    assert control.view(f.at, observation, command)["until"] == ready.isoformat()
    assert control.next_wake(f.at + timedelta(seconds=2)) == ready
    await f.advance(55, phases=target)
    f.refresh(4.999)
    await f.tick(phases=target)
    assert not any(d["entity_id"] == f.actuators["phase"] for _, _, d in f.calls)
    f.refresh(.001)
    await f.tick(phases=target)
    assert f.at == ready
    assert [d["option"] for _, _, d in f.calls if d["entity_id"] == f.actuators["phase"]] == [
        "1" if target == 1 else "2"
    ]


async def test_phase_selection_rechecks_stop_after_setting_six_amps():
    f = ChargerFixture()
    f.set("current", 16)
    f.refresh()
    await f.tick(amps=0)
    await f.advance(60, amps=0)
    original = f.service

    async def interrupt(domain, service, data):
        await original(domain, service, data)
        if data["entity_id"] == f.actuators["current"]:
            f.set("charge_allowed", "on")
            f.refresh(.1)
            f.set("charge_allowed", "off")
            f.refresh(.1)

    f.service = interrupt
    f.actuator.clock = lambda: f.at
    command, observation = await f.tick(phases=3)
    assert f.actuator.goe_control.issued_current_a == 6
    assert not any(d["entity_id"] == f.actuators["phase"] for _, _, d in f.calls)
    assert f.actuator.goe_control.view(f.at, observation, command)["until"] is None
    await f.tick(phases=3)
    await f.advance(60, phases=3)
    assert f.actuator.goe_control.pending == {"phase": (2, f.at)}


@pytest.mark.parametrize("power_kw,expected", [(.099, ["2"]), (.100, []), (-.100, [])])
async def test_phase_change_remembers_power_sample_replaced_before_dispatch(power_kw, expected):
    from types import SimpleNamespace
    from energymanager.service import Application

    f = ChargerFixture()
    f.set("current", 16)
    f.refresh()
    await f.tick(amps=0)
    await f.advance(60, amps=0)
    command, observation = await f.tick(amps=0)
    command = replace(command, phases=3, prepare_phase=True)
    app = SimpleNamespace(actuator=f.actuator, observation=observation, revision=1, live_ha=None,
                          dispatch_active={}, dispatch_tasks={}, dispatch_pending={}, control_changed=asyncio.Event())
    app.dispatch = Application.dispatch.__get__(app)
    original = f.service

    async def sample_during_setting(domain, service, data):
        await original(domain, service, data)
        if data["entity_id"] == f.actuators["current"]:
            for power in (power_kw, 0.):
                f.refresh(.1)
                app.observation = replace(observation, at=f.at, ev_power_kw=power)
                Application.queue_dispatch(app, replace(command, at=f.at))

    f.service = sample_during_setting
    f.actuator.clock = lambda: f.at
    Application.queue_dispatch(app, command)
    await asyncio.gather(*app.dispatch_tasks.values())
    assert f.actuator.goe_control.issued_current_a == 6
    assert [d["option"] for _, _, d in f.calls if d["entity_id"] == f.actuators["phase"]] == expected


@pytest.mark.parametrize("amps", [6, 12])
async def test_current_only_adjustments_never_stop_or_start_a_settling_period(amps):
    f = ChargerFixture()
    await f.start(amps=8)
    f.calls.clear()
    await f.tick(amps=amps, power=1.84)
    f.refresh()
    await f.tick(amps=amps, power=amps * .23)
    assert [c[2] for c in f.calls if c[2]["entity_id"] == f.actuators["force"]] == []
    assert f.actuator.resume_after is None
    assert f.rows[f.actuators["current"]]["state"] == str(amps)


async def test_new_stop_cancels_settling_start_and_later_restart_still_waits():
    f = ChargerFixture()
    await f.tick()
    f.refresh(.5)
    await f.tick(amps=0)
    assert not any(c[2].get("option") == "2" for c in f.calls)
    f.refresh(.5)
    await f.tick(generation=2)
    assert f.rows[f.actuators["force"]]["state"] == "1"
    f.refresh(1)
    await f.tick(generation=2)
    assert f.rows[f.actuators["force"]]["state"] == "2"


async def test_restart_never_treats_continuing_power_as_a_settled_stop():
    f = ChargerFixture()
    await f.tick(power=1.38)
    f.refresh(30)
    await f.tick(power=1.38)
    assert f.actuator.delivery_fault
    assert "power did not stop" in f.incidents[0]
    assert not any(c[2].get("option") == "2" for c in f.calls)


async def test_phase_preparation_never_enables_energy_and_preserves_the_restart_hold():
    f = ChargerFixture()
    for _ in range(70):
        await f.tick(amps=0, phases=3, prepare=True)
        assert f.rows[f.actuators["force"]]["state"] == "1"
        f.refresh(1)
    assert f.rows[f.actuators["phase"]]["state"] == "2"
    assert not any(c[2].get("option") == "2" and c[2].get("entity_id") == f.actuators["force"] for c in f.calls)
    assert not f.incidents
    await f.tick(phases=3, amps=8)
    assert f.rows[f.actuators["current"]]["state"] == "8"
    assert f.rows[f.actuators["force"]]["state"] == "2"


async def test_unsubmitted_phase_preparation_can_return_to_acknowledged_mode():
    f = ChargerFixture()
    await f.tick(amps=0, phases=3, prepare=True)
    f.refresh(1)
    await f.tick(amps=0, phases=1, prepare=True)
    assert f.actuator.goe_control.phase_started is None
    assert f.actuator.target_phase is None
    assert not any(c[2].get("entity_id") == f.actuators["phase"] for c in f.calls)


async def test_stopping_retains_a_submitted_phase_write_until_ack_or_fault():
    f = ChargerFixture()
    f.ignore.add(f.actuators["phase"])
    await f.tick(amps=0, phases=3, prepare=True)
    await f.advance(60, amps=0, phases=3, prepare=True)
    assert "phase" in f.actuator.goe_control.pending
    f.refresh(1)
    await f.tick(amps=0, phases=1)
    command, observation = await f.tick(amps=0, phases=1)
    state = f.actuator.goe_control.planning_state(f.at, observation)
    assert state["phase_committed"] and state["phase"] == 3
    f.refresh(30)
    await f.tick(amps=0, phases=1)
    assert f.actuator.delivery_fault and "not confirmed" in f.incidents[0]
    assert not any(c[2].get("entity_id") == f.actuators["force"] and c[2].get("option") == "2" for c in f.calls)


async def test_planning_capture_distinguishes_stale_dwell_and_acknowledged_start_without_delivery():
    f = ChargerFixture()
    _, observation = await f.tick(phases=3)
    control = f.actuator.goe_control
    assert control.planning_state(f.at, observation)["stopped_since"] == f.at.isoformat()
    f.refresh(31)
    stale = control.planning_state(f.at, replace(observation, at=f.at))
    assert stale["stopped"] and stale["stopped_since"] is None

    f = ChargerFixture()
    await f.start()
    control = f.actuator.goe_control
    request = control.start_requested_at
    _, observation = await f.tick()
    captured = control.planning_state(f.at, observation)
    assert captured["force"] == 2 and "force" not in captured["pending"]
    assert captured["start_requested_at"] == request.isoformat()
    assert not captured["stopped"] and captured["stopped_since"] is None


@pytest.mark.parametrize("phases", [1, 3])
async def test_live_sixteen_to_six_uses_one_amp_per_five_seconds_without_readback(phases):
    f = ChargerFixture()
    f.set("phase", 2 if phases == 3 else 1)
    f.set("force", 2)
    f.set("current", 16)
    f.refresh()
    f.ignore.add(f.actuators["current"])
    original = f.service
    writes = []

    async def traced(domain, service, data):
        if data["entity_id"] == f.actuators["current"]:
            writes.append((f.at, data["value"]))
        await original(domain, service, data)

    f.service = traced
    for second in range(55):
        await f.tick(amps=6, phases=phases, power=16 * phases * .23, generation=second + 1)
        f.refresh(1)
    assert [value for _, value in writes] == list(range(15, 5, -1))
    assert all((b[0] - a[0]).total_seconds() >= 5 for a, b in zip(writes, writes[1:]))
    assert not [c for c in f.calls if c[2]["entity_id"] == f.actuators["force"]]
    assert not f.incidents and not f.actuator.goe_control.pending
    await f.tick(amps=16, phases=phases, power=6 * phases * .23)
    assert writes[-1][1] == 16


async def test_live_ramp_ignores_late_echo_and_delayed_tick_does_not_catch_up():
    f = ChargerFixture()
    f.set("force", 2)
    f.set("current", 16)
    f.refresh()
    f.ignore.add(f.actuators["current"])
    await f.tick(amps=6, power=3.68)
    f.refresh(20)
    await f.tick(amps=6, power=3.68)
    assert [c[2]["value"] for c in f.calls if c[2]["entity_id"] == f.actuators["current"]] == [15, 14]
    f.set("current", 15)
    f.refresh(1)
    await f.tick(amps=6, power=3.45)
    assert [c[2]["value"] for c in f.calls if c[2]["entity_id"] == f.actuators["current"]] == [15, 14]
    f.refresh(4)
    await f.tick(amps=6, power=3.22)
    assert f.calls[-1][2] == {"entity_id": f.actuators["current"], "value": 13}
    # An OFF target never waits for the next step.
    await f.tick(amps=0, power=3.45)
    assert f.calls[-1][2] == {"entity_id": f.actuators["force"], "option": "1"}


async def test_successful_inflight_reduction_counts_but_failed_write_does_not():
    f = ChargerFixture()
    await f.start(amps=12)
    f.ignore.add(f.actuators["current"])
    f.calls.clear()
    control = f.actuator.goe_control
    generation = [1]
    f.actuator.generation = lambda: generation[0]
    service = f.service

    async def retarget(domain, name, data):
        await service(domain, name, data)
        if data["entity_id"] == f.actuators["current"]:
            generation[0] += 1

    f.service = retarget
    await f.tick(amps=6, power=2.76)
    assert control.issued_current_a == 11 and control.last_downward_at == f.at
    f.service = service
    f.refresh(4)
    await f.tick(amps=9, generation=2, power=2.53)
    assert control.issued_current_a == 11

    async def failed(domain, name, data):
        if data["entity_id"] == f.actuators["current"]:
            raise OSError("synthetic rejected adjustment")
        await service(domain, name, data)

    f.refresh(1)
    f.service = failed
    with pytest.raises(OSError, match="rejected adjustment"):
        await f.tick(amps=9, generation=2, power=2.53)
    assert control.issued_current_a == 11 and not control.pending
    f.service = service
    await f.tick(amps=9, generation=2, power=2.53)
    await f.tick(amps=14, generation=2, power=2.3)
    await f.tick(amps=6, generation=2, power=2.3)
    f.refresh(5)
    await f.tick(amps=6, generation=2, power=3.22)
    assert [d["value"] for _, _, d in f.calls if d["entity_id"] == f.actuators["current"]] == [11, 10, 14, 13]
    assert not f.incidents


@pytest.mark.parametrize("handoff", ["reset", "connection", "unplug"])
async def test_current_ramp_reseeds_from_charger_on_handoff(handoff):
    f = ChargerFixture()
    await f.start(amps=8)
    await f.tick(amps=7, power=1.84)
    control = f.actuator.goe_control
    assert control.issued_current_a == 7
    if handoff == "reset":
        control.reset()
    elif handoff == "connection":
        f.actuator.ev_epoch += 1
    else:
        await f.tick(amps=0, connected=False, required=True)
        f.refresh()
        await f.tick(amps=0, connected=False)
    f.set("force", 2)
    f.set("charge_allowed", "on")
    f.set("charger_status", 3)
    f.set("ev_status", 2)
    f.set("current", 16)
    f.refresh(1)
    await f.tick(amps=6, power=3.68)
    assert f.calls[-1][2] == {"entity_id": f.actuators["current"], "value": 15}
    assert control.issued_current_a == 15 and not f.incidents


async def test_phase_restart_uses_issued_current_without_waiting_for_echo():
    f = ChargerFixture()
    await f.start(amps=16)
    f.refresh(5)  # Routine OFF is permitted five seconds after confirmed START.
    f.ignore.add(f.actuators["current"])
    f.calls.clear()
    await f.tick(phases=3, amps=10, power=3.68)
    f.refresh()
    await f.tick(phases=3, amps=10)
    await f.advance(55, phases=3, amps=10)
    assert [d["option"] for _, _, d in f.calls if "option" in d] == ["1"]
    await f.advance(5, phases=3, amps=10)
    assert f.actuator.goe_control.pending == {"phase": (2, f.at)}
    await f.advance(5, phases=3, amps=10)
    assert f.actuator.goe_control.pending == {"force": (2, f.at)}
    assert f.actuator.goe_control.issued_current_a == 10
    await f.advance(5, phases=3, amps=10, power=-.02)
    assert f.actuator.goe_control.issued_current_a == 10
    await f.advance(5, phases=3, amps=10, power=4.14)
    assert [d["value"] for _, _, d in f.calls if d["entity_id"] == f.actuators["current"]] == [6, 10]
    assert not f.incidents


async def test_failed_phase_restart_current_write_keeps_charging_off():
    f = ChargerFixture()
    await f.tick(phases=3, amps=12)
    await f.advance(60, phases=3, amps=12)
    f.refresh()
    original = f.service

    async def reject(domain, service, data):
        if data["entity_id"] == f.actuators["current"]:
            raise OSError("Synthetic current write failure")
        await original(domain, service, data)

    f.service = reject
    with pytest.raises(OSError, match="Synthetic current write failure"):
        await f.tick(phases=3, amps=12)
    assert f.actuator.goe_control.current_limit == 6
    assert f.rows[f.actuators["force"]]["state"] == "1"
    f.service = original
    f.refresh()
    await f.tick(phases=3, amps=8)
    assert f.rows[f.actuators["current"]]["state"] == "8"
    assert f.rows[f.actuators["force"]]["state"] == "2"


async def test_stale_stop_evidence_restarts_sixty_second_clock():
    f = ChargerFixture()
    await f.tick(phases=3)
    await f.advance(55, phases=3)
    f.refresh(31)
    await f.tick(phases=3)
    assert not any(c[2]["entity_id"] == f.actuators["phase"] for c in f.calls)
    await f.advance(55, phases=3)
    assert not any(c[2]["entity_id"] == f.actuators["phase"] for c in f.calls)
    await f.advance(5, phases=3)
    assert "phase" in f.actuator.goe_control.pending


async def test_phase_target_replacement_and_hands_off_cancel_old_start():
    f = ChargerFixture()
    await f.tick(phases=3)
    await f.advance(55, phases=3)
    await f.tick(phases=1, amps=0)
    await f.advance(10, phases=1, amps=0)
    assert not any(c[2]["entity_id"] == f.actuators["phase"] for c in f.calls)
    f.calls.clear()
    f.actuator.ev_enabled = False
    await f.tick(phases=3, amps=16)
    assert f.calls and all(c[2]["entity_id"] == f.actuators["ess_setpoint"] for c in f.calls)


async def test_stopped_setting_reduction_is_direct_and_invalid_phase_cannot_start():
    f = ChargerFixture()
    f.set("current", 16)
    f.refresh()
    await f.tick(amps=6)
    assert f.calls[-1][2] == {"entity_id": f.actuators["current"], "value": 6}
    await f.tick(amps=6, phases=2)
    assert f.actuator.delivery_fault and f.rows[f.actuators["force"]]["state"] == "1"


async def test_expiry_during_setting_await_never_sends_start_and_keeps_dispatched_evidence():
    f = ChargerFixture()
    clock = [f.at]
    f.actuator.clock = lambda: clock[0]
    command, observation = await f.tick(amps=0)
    f.refresh(30)
    command = replace(command, at=f.at, current_a=8, ev_kw=1.84,
                      valid_until=f.at + timedelta(seconds=1))
    clock[0] = f.at
    observation = replace(observation, at=f.at)
    original = f.service

    async def expire(domain, service, data):
        await original(domain, service, data)
        if data["entity_id"] == f.actuators["current"]:
            clock[0] += timedelta(seconds=2)

    f.service = expire
    await f.actuator.apply(command, 1, observation)
    assert f.actuator.goe_control.issued_current_a == 8 and not f.actuator.goe_control.pending
    assert not any(c[2].get("option") == "2" and c[2]["entity_id"] == f.actuators["force"] for c in f.calls)


@pytest.mark.parametrize("phases", [1, 3])
async def test_newer_off_during_inflight_setting_cancels_old_start(phases):
    f = ChargerFixture()
    if phases == 3:
        await f.tick(phases=3, amps=8)
        await f.advance(60, phases=3, amps=8)
        f.refresh()
    else:
        await f.tick(amps=0)
        f.refresh(30)
    entered, release = asyncio.Event(), asyncio.Event()
    original = f.service

    async def delayed(domain, service, data):
        await original(domain, service, data)
        if data["entity_id"] == f.actuators["current"]:
            entered.set()
            await release.wait()

    f.service = delayed
    old = asyncio.create_task(f.tick(phases=phases, amps=8))
    await asyncio.wait_for(entered.wait(), 2)
    off = asyncio.create_task(f.tick(amps=0))
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(old, off)
    assert not any(c[2].get("option") == "2" and c[2]["entity_id"] == f.actuators["force"] for c in f.calls)
    assert f.rows[f.actuators["force"]]["state"] == "1"


@pytest.mark.parametrize("revoke", ["quantity", "disconnect"])
async def test_fresh_goal_completion_or_disconnect_during_await_blocks_old_start(revoke):
    from types import SimpleNamespace
    from energymanager.domain import Policy
    from energymanager.service import Application

    f = ChargerFixture()
    command, observation = await f.tick(amps=0)
    f.refresh(30)
    observation = replace(observation, at=f.at)
    owner = SimpleNamespace(observation=observation, now=lambda: f.at, policy=Policy(),
                            accepted=None, control_permissions=lambda at:(True,True,True))
    f.actuator.ev_guard = lambda target: Application.ev_command_usable(owner, target)
    command = replace(command, at=f.at, current_a=8, ev_kw=1.84, target_kwh=31.)
    original = f.service

    async def revoke_after_current(domain, service, data):
        await original(domain, service, data)
        if data["entity_id"] == f.actuators["current"]:
            owner.observation = replace(owner.observation, **({"ev_kwh": 31.} if revoke == "quantity" else {"connected": False}))

    f.service = revoke_after_current
    await f.actuator.apply(command, 1, observation)
    assert f.actuator.goe_control.issued_current_a == 8 and not f.actuator.goe_control.pending
    assert not any(c[2].get("option") == "2" and c[2]["entity_id"] == f.actuators["force"] for c in f.calls)


async def test_ev_transport_errors_never_delay_the_next_valid_command_or_ess():
    f = ChargerFixture()
    await f.start()
    apply = f.actuator.goe_control.apply

    async def unavailable(*_):
        raise OSError("SYNTHETIC EV transport failure")

    f.actuator.goe_control.apply = unavailable
    f.calls.clear()
    for _ in range(3):
        with pytest.raises(OSError, match="EV transport"):
            await f.tick(amps=8)
    assert [c[2]["entity_id"] for c in f.calls] == [f.actuators["ess_setpoint"]] * 3
    f.actuator.goe_control.apply = apply
    await f.tick(amps=8)
    assert f.calls[-1][2] == {"entity_id": f.actuators["current"], "value": 8}
