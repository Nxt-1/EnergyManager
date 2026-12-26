"""go-e APIv2 status interpretation and asynchronous command confirmation."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from .domain import instant
from .ev_timing import CURRENT_STEP_SECONDS, PERMISSION_HOLD_SECONDS, PHASE_STOP_SECONDS, RESTART_SETTLE_SECONDS
from .vehicle_charging import VehicleCharging

if TYPE_CHECKING:
    from .control import Command, GuardedActuator
    from .domain import Observation


WAITING = {
    0: "No charge-controller data", 2: "Waiting for authorization", 5: "Charger schedule",
    6: "Charger energy limit", 16: "Charger tariff", 17: "Charger tariff",
    18: "Charger automatic stop", 22: "Simulated unplugging", 23: "Phase switching",
    24: "Minimum charging pause", 27: "Load management", 28: "OCPP control",
    29: "Reconnect delay", 30: "Adapter blocking", 31: "Frequency protection",
    32: "Unbalanced-load protection", 34: "Grid monitoring", 35: "OCPP fallback",
}
CHARGING = {3, 7, 8, 9, 10, 11, 12, 13, 14, 15, 19, 20, 33}
WAITING_TIMEOUT_SECONDS = 120
ACKNOWLEDGEMENT_TIMEOUT_SECONDS = 30
STUCK_STOP_TIMEOUT_SECONDS = 30
PHASE_TIMEOUT_SECONDS = 180
NON_DELIVERY_TIMEOUT_SECONDS = 90


class GoEReadings:
    """A validated sampler frame; HA read success alone is not a device heartbeat."""

    def __init__(self, actuators: dict[str, str], diagnostics: dict[str, str], maximum_age: float = 30) -> None:
        self.entities = {key: actuators.get(key, "") for key in ("force", "current", "phase")}
        self.entities.update({key: diagnostics.get(key, "") for key in
                              ("ev_status", "charger_status", "charger_error", "charge_allowed", "heartbeat", "vehicle_charging")})
        self.vehicle = VehicleCharging(diagnostics.get("vehicle_charging", ""), maximum_age)
        self.maximum_age = maximum_age
        self.rows: dict[str, dict[str, Any]] = {}
        self.at: datetime | None = None
        self.device_at: datetime | None = None
        self.heartbeat: float | None = None
        self.received: dict[str, datetime] | None = None
        self.problem = "Waiting for go-e readings"
        self.permission_lost: datetime | None = None
        self.stop_lost: datetime | None = None

    def allowed(self) -> bool:
        state = str(self.rows.get("charge_allowed", {}).get("state")).lower()
        if state not in ("on", "off", "true", "false"):
            raise ValueError("Check the go-e charging allowed readback")
        return state in ("on", "true")

    def stopped(self, *, allow_no_car: bool = False) -> bool:
        car = self.code("ev_status")
        return (self.code("force") == 1 and not self.allowed() and self.code("charger_status") == 4
                and (car in (3, 4) or allow_no_car and car == 1))

    def number(self, key: str) -> float:
        row = self.rows.get(key, {})
        try:
            value = float(row.get("state", "nan"))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"{key}: numeric go-e [CODE] reading required") from exc
        if not math.isfinite(value):
            raise ValueError(f"{key}: numeric go-e [CODE] reading required")
        return value

    def code(self, key: str) -> int:
        value = self.number(key)
        if value != int(value) or not 0 <= value <= 255:
            raise ValueError(f"{key}: invalid go-e code")
        return int(value)

    def attributes(self, key: str) -> dict[str, Any]:
        attributes = self.rows.get(key, {}).get("attributes")
        return attributes if isinstance(attributes, dict) else {}

    def update(self, rows: dict[str, dict[str, Any]], at: datetime,
               received: dict[str, datetime] | None = None) -> None:
        if self.issue(at):
            self.stop_lost = self.permission_lost = at
        self.rows = {key: row if isinstance(row := rows.get(entity), dict) else {}
                     for key, entity in self.entities.items()}
        self.at = at
        self.received = dict(received) if received is not None else None
        self.vehicle.update(self.rows.get("vehicle_charging", {}), at)
        try:
            for key, entity in self.entities.items():
                if key != "vehicle_charging" and not entity:
                    raise ValueError(f"Select go-e {key.replace('_', ' ')} for EV control")
            for key in ("ev_status", "charger_status", "charger_error"):
                self.code(key)
            if self.code("force") not in (0, 1, 2) or self.code("phase") not in (1, 2):
                raise ValueError("go-e force/phase selector is unknown or automatic")
            if not self.allowed() or self.code("force") != 2:
                self.permission_lost = at
            if not self.stopped():
                self.stop_lost = at
            attrs = self.attributes("current")
            current, lower, upper = self.number("current"), float(attrs["min"]), float(attrs["max"])
            if (attrs.get("unit_of_measurement") != "A" or not all(math.isfinite(v) for v in (lower, upper))
                    or not 0 < lower <= current <= upper or current != int(current)):
                raise ValueError("Check the go-e current reading and limits")
            heartbeat = self.number("heartbeat")
            if heartbeat < 0 or self.attributes("heartbeat").get("unit_of_measurement") != "s":
                raise ValueError("Use go-e last Status change age in seconds; uptime in whole hours is unsuitable")
            if self.heartbeat is not None and heartbeat != self.heartbeat:
                self.device_at = self.received.get(self.entities["heartbeat"]) if self.received is not None else at
            self.heartbeat = heartbeat
            self.problem = ""
        except (ValueError, TypeError, KeyError) as exc:
            self.stop_lost = self.permission_lost = at
            self.problem = str(exc)
            self.device_at = None
            self.heartbeat = None

    def confirmed_after(self, key: str, at: datetime) -> bool:
        if self.device_at is None or not self.at or not at < self.device_at <= self.at:
            return False
        row = self.rows[key]
        for field in ("last_updated", "state_received_at"):
            if field in row:
                try:
                    if not row[field] or not at < instant(row[field]) <= self.at:
                        return False
                except (TypeError, ValueError, AttributeError):
                    return False
        if self.received is None:
            return True
        received = self.received.get(self.entities[key])
        return received is not None and at < received <= self.at

    def issue(self, at: datetime) -> str | None:
        if self.problem:
            return self.problem
        if self.at is None or not -5 <= (at - self.at).total_seconds() <= self.maximum_age:
            return "go-e read watchdog expired"
        if self.device_at is None or not -5 <= (at - self.device_at).total_seconds() <= self.maximum_age:
            return "Waiting for advancing go-e status age; charger data may be cached"
        return None

    def waiting(self) -> str | None:
        car, model = self.code("ev_status"), self.code("charger_status")
        if car == 4:
            return "Car reports charging complete"
        if car == 1:
            return "Charger reports no car"
        if model == 4:
            return "Charger reports forced stop"
        if model in WAITING:
            return WAITING[model]
        if car == 3:
            return "Waiting for car"
        if car not in (1, 2) or model not in CHARGING | {4}:
            return "Unknown go-e charging state"
        return None

    def error(self) -> str | None:
        code = self.code("charger_error")
        if code or self.code("ev_status") == 5 or self.code("charger_status") in (1, 26):
            return f"go-e fault code {code}, car {self.code('ev_status')}, status {self.code('charger_status')}"
        return None

    def reboot_issue(self, at: datetime) -> str | None:
        if issue := self.issue(at):
            return issue
        if issue := self.vehicle.reboot_issue(at):
            return issue
        if issue := self.error():
            return issue + "; automatic reboot is not permitted"
        stopped_after_request = self.code("charger_status") == 4 and self.code("ev_status") == 3
        if (self.code("ev_status") != 2 and not stopped_after_request
                or self.code("charger_status") not in CHARGING | {4}):
            return "go-e is waiting, complete or unknown; automatic reboot is not permitted"
        return None

    def limits(self, configured_minimum: int, configured_maximum: int) -> tuple[int, int]:
        attrs = self.attributes("current")
        return max(configured_minimum, math.ceil(float(attrs["min"]))), min(configured_maximum, math.floor(float(attrs["max"])))

    def view(self, at: datetime) -> dict[str, Any]:
        issue = self.issue(at)
        return {"issue": issue, "at": self.at.isoformat() if self.at else None,
                "device_at": self.device_at.isoformat() if self.device_at else None,
                "states": {key: row.get("state") for key, row in self.rows.items()},
                "current_limits": {key: self.attributes("current").get(key)
                                   for key in ("min", "max")},
                "waiting": self.waiting() if not issue else None,
                "vehicle_charging": self.vehicle.view(at)}


class GoEControl:
    """Non-blocking EV sequencing; all waits span sampler frames, never control-loop sleeps."""

    def __init__(self, actuator: GuardedActuator, readings: GoEReadings) -> None:
        self.actuator, self.readings = actuator, readings
        self.pending: dict[str, tuple[int, datetime]] = {}
        self.uncertain: set[str] = set()
        self.stop_changes: tuple[str, ...] | None = None
        self.live_increase: datetime | None = None
        self.phase_started: datetime | None = None
        self.waiting_since: datetime | None = None
        self.no_power_since: datetime | None = None
        self.unhealthy_since: datetime | None = None
        self.stop_sent: datetime | None = None
        self.stopping_since: datetime | None = None
        self.disabled_stop_at: datetime | None = None
        self.observed_phase: int | None = None
        self.last_downward_at: datetime | None = None
        self.stop_observed_at: datetime | None = None
        self.restart_phase: int | None = None
        self.start_requested_at: datetime | None = None
        self.allowed_since: datetime | None = None
        self.stopped_since: datetime | None = None
        self.connection = actuator.ev_epoch
        self.selector_requested_at: datetime | None = None
        self.desired: Command | None = None
        self.status = "Waiting for charger inputs"

    def reset(self) -> None:
        self.status = ""
        self.live_increase = None
        # A fresh matching response may have arrived while control was
        # disabled. Reconcile it without sending or earning timer credit.
        r = self.readings
        if r.at and not r.issue(r.at):
            for key, (value, sent) in list(self.pending.items()):
                if r.code(key) != value or not r.confirmed_after(key, sent):
                    continue
                if key == "force" and (r.allowed() != (value == 2) or not r.confirmed_after("charge_allowed", sent)):
                    continue
                self.pending.pop(key)
                self.uncertain.discard(key)
        # Acknowledging an incident may precede the next charger frame. Keep
        # the evidence for an accepted OFF, without carrying over timer credit.
        if self.connection != self.actuator.ev_epoch or "force" not in self.pending:
            self.stop_changes = None
        self.uncertain.update(key for key in self.pending if key != "force" or self.stop_changes is None)
        self.phase_started = self.waiting_since = self.no_power_since = self.unhealthy_since = self.stop_sent = None
        self.stopping_since = self.disabled_stop_at = None
        self.observed_phase = None
        self.last_downward_at = self.stop_observed_at = None
        self.restart_phase = None
        if "force" not in self.pending:
            self.start_requested_at = None
        if "phase" not in self.pending:
            self.selector_requested_at = None
        self.desired = None
        self.lose_evidence()
        self.actuator.last = None

    def lose_evidence(self) -> None:
        self.stopped_since = self.allowed_since = self.stop_observed_at = None
        self.actuator.zero_since = self.actuator.resume_after = None

    def next_wake(self, at: datetime) -> datetime | None:
        times = [self.actuator.resume_after]
        for origin, seconds in ((self.allowed_since, PERMISSION_HOLD_SECONDS),
                                (self.last_downward_at, CURRENT_STEP_SECONDS),
                                (self.actuator.zero_since, PHASE_STOP_SECONDS)):
            if origin:
                times.append(origin + timedelta(seconds=seconds))
        return min((time for time in times if time and time > at), default=None)

    def planning_state(self, at: datetime, observation: Observation) -> dict[str, Any]:
        """Capture acknowledged state and submitted transitions without extending a command."""
        a, r = self.actuator, self.readings
        fresh = r.issue(at) is None and self.connection == a.ev_epoch
        force = r.code("force") if fresh else None
        pending_force = self.pending.get("force")
        power_fresh = -5 <= (at - observation.at).total_seconds() <= r.maximum_age
        stopped = bool(fresh and r.stopped() and power_fresh and abs(observation.ev_power_kw) < .1
                       and pending_force is None and observation.connected)
        contiguous = bool(stopped and self.stop_observed_at is not None
                          and 0 <= (at - self.stop_observed_at).total_seconds() <= r.maximum_age)
        stopped_since = self.stopped_since if contiguous else None
        if stopped_since and r.stop_lost and stopped_since < r.stop_lost:
            stopped_since = None
        allowed_since = self.allowed_since if fresh and force == 2 and r.allowed() and not pending_force else None
        if allowed_since and r.permission_lost and allowed_since < r.permission_lost:
            allowed_since = None
        acknowledged = {1: 1, 2: 3}[r.code("phase")] if fresh else observation.ev_phases
        selector_transitioning = fresh and r.code("charger_status") in (22, 23)
        phase = acknowledged
        committed = "phase" in self.pending or a.awaiting_phase is not None or self.phase_started is not None
        if committed:
            phase = ({1: 1, 2: 3}[self.pending["phase"][0]] if "phase" in self.pending
                     else a.target_phase or a.awaiting_phase or observation.ev_phases)
        return {"phase": phase, "acknowledged_phase": acknowledged,
                "current_a": int(r.number("current")) if fresh else None, "force": force, "stopped": stopped,
                "last_downward_at": self.last_downward_at.isoformat() if self.last_downward_at else None,
                "stopped_since": stopped_since.isoformat() if stopped_since else None,
                "allowed": r.allowed() if fresh else None,
                "allowed_since": allowed_since.isoformat() if allowed_since else None,
                "connection_epoch": a.ev_epoch,
                "device_at": r.device_at.isoformat() if fresh and r.device_at else None,
                "phase_committed": committed or self.restart_phase is not None,
                "phase_restart": self.restart_phase, "selector_transitioning": selector_transitioning,
                "start_requested_at": self.start_requested_at.isoformat() if self.start_requested_at else None,
                "selector_requested_at": self.selector_requested_at.isoformat() if self.selector_requested_at else None,
                "pending": {key: {"value": value, "requested_at": when.isoformat()}
                            for key, (value, when) in self.pending.items()},
                "read_at": r.at.isoformat() if r.at else None}

    def view(self, at: datetime, observation: Observation, command: Command | None) -> dict[str, Any]:
        """Read-only display of controller intent, separate from charger measurements."""
        a, r = self.actuator, self.readings

        def activity(stage: str, label: str, detail: str = "", *,
                     until: datetime | None = None, seconds: int = 0, timer: str = "") -> dict[str, Any]:
            settings_reached = bool(command and r.issue(at) is None
                and str(r.rows.get("phase", {}).get("state")) == str(2 if command.phases == 3 else 1)
                and str(r.rows.get("force", {}).get("state")) == str(2 if command.current_a and not command.prepare_phase else 1)
                and (command.prepare_phase or not command.current_a
                     or str(r.rows.get("current", {}).get("state")) == str(command.current_a))
                and not self.pending)
            return {"as_of": at.isoformat(), "stage": stage, "label": label, "detail": detail,
                    "until": until.isoformat() if until else None, "duration_seconds": seconds, "timer": timer,
                    "desired": {"current_a": command.current_a, "phases": command.phases,
                                "prepare_phase": command.prepare_phase} if command else None,
                    "confirmed": {key: r.rows.get(key, {}).get("state") for key in ("force", "current", "phase", "charge_allowed")},
                    "target_status": "fault" if stage == "fault" else "blocked" if stage in ("blocked", "disabled")
                        else "reached" if settings_reached else "pending",
                    "accepted": bool(command and command.phases in a.c.phases and (command.prepare_phase
                        or command.current_a == 0 or a.c.minimum_current_a <= command.current_a <= a.c.maximum_current_a)),
                    "settings_reached": settings_reached,
                    "delivery_confirmed": observation.ev_power_kw >= .1
                        and -5 <= (at - observation.at).total_seconds() <= r.maximum_age,
                    "blocking_reason": detail, "next_eligible_at": until.isoformat() if until else None}

        if not a.ev_enabled:
            return activity("disabled", "EV hands-off", "Monitoring only. Charging is controlled elsewhere.")
        if not a.enabled:
            return activity("disabled", "Automatic EV control off")
        if a.delivery_fault:
            return activity("fault", "Charging stopped", a.delivery_reason)
        if observation.connected and (error := r.vehicle.fault(at)):
            return activity("fault", "Stopping for vehicle fault", error)
        if issue := r.issue(at):
            return activity("blocked", "Waiting for charger inputs", issue)
        if error := r.error():
            return activity("fault", "Stopping for charger fault", error)
        if command is None or not -5 <= (at - command.at).total_seconds() <= r.maximum_age:
            return activity("blocked", "Waiting for a charging instruction")
        pending_force = self.pending.get("force")
        if self.status == "Waiting for confirmed start before routine stop":
            ready = self.allowed_since + timedelta(seconds=PERMISSION_HOLD_SECONDS) if self.allowed_since else None
            return activity("starting", self.status, until=ready, seconds=PERMISSION_HOLD_SECONDS,
                            timer="Confirmed permission")
        if pending_force:
            starting = pending_force[0] == 2
            return activity("starting" if starting else "stopping",
                            "Confirming start" if starting else "Confirming stop",
                            "Waiting for the charger to confirm the change.")
        if (not command.current_a and not command.prepare_phase and self.phase_started is None
                or not observation.connected):
            return activity("idle", "Stopped as requested", command.reason)
        if self.phase_started is not None:
            target = a.target_phase or command.phases
            if "phase" in self.pending:
                return activity("settings", f"Selecting {target}-phase mode", "Waiting for charger confirmation.")
            if a.awaiting_phase is not None:
                return activity("settings", "Waiting for charger phase transition", "Waiting for device readiness.")
            if observation.ev_power_kw >= .1:
                return activity("stopping", "Waiting for EV power to stop", "Charging must stop before changing phases.")
            ready = a.zero_since + timedelta(seconds=PHASE_STOP_SECONDS) if a.zero_since else None
            return activity("stopping", "Preparing phase change", "Waiting for charging to stay stopped and the charger to confirm 6 A.",
                            until=ready, seconds=PHASE_STOP_SECONDS, timer="Confirmed stop")
        if self.stopping_since is not None:
            return activity("stopping", "Waiting for EV power to stop", "Confirming stopped power before the restart hold.")
        if not command.current_a and not command.prepare_phase:
            return activity("idle", "Stopped as requested", command.reason)
        if (command.prepare_phase and "phase" not in self.pending
                and r.code("force") == 1 and observation.ev_power_kw < .1):
            return activity("idle", "Waiting to charge", command.reason)
        if a.resume_after is not None and at < a.resume_after:
            return activity("settling", "Settling before restart", "Charging is deliberately held off before starting.",
                            until=a.resume_after, seconds=RESTART_SETTLE_SECONDS, timer="Restart hold")
        if self.last_downward_at is not None and command.current_a < r.number("current"):
            return activity("settings", "Reducing live current", "Allow at least 5 seconds for the charger to confirm each 1 A step.",
                            until=self.last_downward_at + timedelta(seconds=CURRENT_STEP_SECONDS),
                            seconds=CURRENT_STEP_SECONDS, timer="Current ramp")
        if "current" in self.pending:
            return activity("settings", f"Confirming {command.current_a} A limit", "Current changes do not require a restart hold.")
        if self.waiting_since is not None:
            return activity("waiting", "Waiting for car or charger", self.status,
                            until=self.waiting_since + timedelta(seconds=WAITING_TIMEOUT_SECONDS),
                            seconds=WAITING_TIMEOUT_SECONDS, timer="Charging wait")
        if observation.ev_power_kw >= .1:
            return activity("charging", "Charging", "Measured power is reaching the car.")
        if a.charging_since is not None:
            delivery_deadline = a.charging_since + timedelta(seconds=NON_DELIVERY_TIMEOUT_SECONDS)
            waiting_deadline = self.no_power_since + timedelta(seconds=WAITING_TIMEOUT_SECONDS) if self.no_power_since else delivery_deadline
            blocked_first = waiting_deadline < delivery_deadline
            return activity("power", "Waiting for charging power", "Start confirmed; checking measured delivery.",
                            until=min(delivery_deadline, waiting_deadline),
                            seconds=WAITING_TIMEOUT_SECONDS if blocked_first else NON_DELIVERY_TIMEOUT_SECONDS,
                            timer="Charging wait" if blocked_first else "Delivery check")
        return activity("waiting", "Waiting to start", self.status)

    def observe_stopped(self, command: Command, observation: Observation, confirmed: bool) -> None:
        """Start one settling interval when force off and low power are confirmed."""
        a = self.actuator
        if not confirmed or not self.stopped_since or abs(observation.ev_power_kw) >= .1:
            a.resume_after = None
        else:
            a.resume_after = self.stopped_since + timedelta(seconds=RESTART_SETTLE_SECONDS)
        self.waiting_since = self.no_power_since = None

    def fault(self, command: Command, observation: Observation, reason: str, *, reboot: bool = False) -> None:
        a = self.actuator
        a.delivery_fault, a.delivery_fault_at = True, command.at
        a.delivery_reason, a.delivery_reboot_allowed = reason, reboot
        if a.on_delivery_fault:
            since = (self.no_power_since or a.charging_since or self.phase_started or self.unhealthy_since
                     or self.waiting_since or self.stopping_since or command.at)
            a.on_delivery_fault(command, observation, since)

    def stop_transitions(self, at: datetime) -> tuple[str, ...] | None:
        """Only settings that actually need changing can generate new HA state timestamps."""
        r = self.readings
        if "force" in self.pending or r.issue(at) or r.error():
            return None
        return tuple(key for key, changed in (("force", r.code("force") != 1), ("charge_allowed", r.allowed()))
                     if changed)

    def measured_stop(self, at: datetime, observation: Observation) -> bool:
        r = self.readings
        return (r.issue(at) is None and not r.error()
                and -5 <= (at - observation.at).total_seconds() <= r.maximum_age
                and observation.quality == "measured" and abs(observation.ev_power_kw) < .1
                and r.stopped(allow_no_car=not observation.connected))

    def reconcile_force(self, at: datetime, observation: Observation) -> None:
        r = self.readings
        pending = self.pending.get("force")
        if not pending or r.code("force") != pending[0] or r.allowed() != (pending[0] == 2):
            return
        keys: tuple[str, ...] = ("force", "charge_allowed")
        # A fresh physical stop also resolves a successful redundant OFF. It
        # cannot cancel a submitted START or grant time toward a restart.
        if (pending[0] == 1 and self.stop_changes is not None and "force" not in self.uncertain
                and r.device_at and pending[1] < r.device_at <= at and observation.at > pending[1]
                and self.measured_stop(at, observation)):
            keys = self.stop_changes
        if all(r.confirmed_after(key, pending[1]) for key in keys):
            self.pending.pop("force")
            self.uncertain.discard("force")
            self.stop_changes = None

    async def stop(self, command: Command, observation: Observation) -> None:
        self.no_power_since = None
        pending = self.pending.get("force")
        if self.measured_stop(command.at, observation):
            self.reconcile_force(command.at, observation)
            if "force" not in self.pending:
                self.stop_sent = None
                return
        # A stop must still be attempted when the readbacks themselves are unavailable.
        if self.stop_sent is None or (command.at - self.stop_sent).total_seconds() >= 10:
            self.lose_evidence()
            sent = self.actuator.clock() if self.actuator.clock else command.at
            # A protective retry must not move the acknowledgement boundary past a delayed response.
            request = pending if pending and pending[0] == 1 else (1, sent)
            changes = self.stop_changes if pending and pending[0] == 1 else self.stop_transitions(command.at)
            from .control import StaleDispatch

            try:
                await self.actuator.write("select", "select_option", "force", "option", "1")
            except StaleDispatch:
                if self.actuator.write_dispatched:
                    self.pending["force"] = request
                    self.uncertain.add("force")
                raise
            except (OSError, RuntimeError):
                self.pending["force"] = request
                self.uncertain.add("force")
                raise
            self.stop_sent = sent
            self.pending["force"] = request
            self.stop_changes = changes
            self.start_requested_at = None

    async def fail(self, command: Command, observation: Observation, reason: str, *, reboot: bool = False) -> None:
        try:
            self.fault(command, observation, reason, reboot=reboot)
        finally:
            await self.stop(command, observation)  # Failed evidence storage must not prevent the stop attempt.

    async def confirm(self, key: str, value: int, command: Command, observation: Observation) -> bool:
        r, a = self.readings, self.actuator
        pending = self.pending.get(key)
        # A revision changes authority, not an already submitted identical device command.
        same_request = pending is not None and pending[0] == value
        matches = r.number(key) == value
        if key == "force" and same_request and pending:
            matches = matches and r.allowed() == (value == 2) and r.confirmed_after("charge_allowed", pending[1])
        # A successful live increase only needs the matching limit on a later
        # charger frame. Keep explicit readback for reductions and preparation.
        live_match = (key == "current" and pending is not None and self.live_increase == pending[1]
                      and r.device_at is not None and pending[1] < r.device_at <= command.at
                      and r.code("force") == 2 and r.allowed() and command.phases == observation.ev_phases
                      and value <= command.current_a and "current" not in self.uncertain)
        if matches and (pending is None or same_request and (live_match or r.confirmed_after(key, pending[1]))):
            self.pending.pop(key, None)
            self.uncertain.discard(key)
            return True
        a.charging_since = None
        if same_request:
            assert pending is not None
            if (command.at - pending[1]).total_seconds() >= ACKNOWLEDGEMENT_TIMEOUT_SECONDS:
                await self.fail(command, observation, f"go-e {key} command was not confirmed within 30 seconds")
            return False
        if pending is not None and key != "force":
            if r.number(key) == pending[0] and r.confirmed_after(key, pending[1]):
                self.pending.pop(key)
            else:
                if (command.at - pending[1]).total_seconds() >= ACKNOWLEDGEMENT_TIMEOUT_SECONDS:
                    await self.fail(command, observation, f"go-e {key} command was not confirmed within 30 seconds")
                return False
        domain, service, value_key = ("number", "set_value", "value") if key == "current" else ("select", "select_option", "option")
        previous_resume, previous_stop = a.resume_after, self.stop_sent
        previous_start, previous_selector = self.start_requested_at, self.selector_requested_at
        sent = a.clock() if a.clock else command.at
        changes = self.stop_transitions(command.at) if key == "force" and value == 1 else None
        increasing = (key == "current" and value > r.number(key) and r.code("force") == 2 and r.allowed()
                      and self.phase_started is None and not command.prepare_phase)
        self.pending[key] = value, sent
        if key == "force" and value == 1:
            a.resume_after = None
            self.start_requested_at = None
        if key == "force" and value == 2:
            self.stop_sent = None
            self.start_requested_at = sent
        if key == "phase":
            self.selector_requested_at = sent
        # Import here because the actuator module also imports this sequencer.
        from .control import StaleDispatch

        try:
            await a.write(domain, service, key, value_key, value if key == "current" else str(value))
        except StaleDispatch:
            # A revoked write never reached the device; do not await a phantom acknowledgement.
            if getattr(a, "write_dispatched", False):
                raise
            a.resume_after, self.stop_sent = previous_resume, previous_stop
            self.start_requested_at, self.selector_requested_at = previous_start, previous_selector
            if pending is None:
                self.pending.pop(key, None)
            else:
                self.pending[key] = pending
            raise
        except (OSError, RuntimeError):
            self.uncertain.add(key)
            raise
        finally:
            if key == "force" and self.pending.get(key) == (value, sent):
                self.lose_evidence()
        if key == "force":
            self.stop_changes = changes
        if key == "current":
            self.live_increase = sent if increasing else None
        self.status = f"Confirming go-e {key}"
        return False

    async def apply(self, command: Command, observation: Observation) -> None:
        a, r = self.actuator, self.readings
        if self.connection != a.ev_epoch:
            self.lose_evidence()
            self.stop_changes = None
            self.live_increase = None
            self.connection = a.ev_epoch
        if a.clock:
            command = replace(command, at=max(command.at, a.clock()))
        if a.delivery_fault:
            self.status = "EV fault; stopped"
            await self.stop(command, observation)
            return
        if observation.connected and (error := r.vehicle.fault(command.at)):
            await self.fail(command, observation, error)
            return
        issue = r.issue(command.at)
        if not -5 <= (command.at - observation.at).total_seconds() <= r.maximum_age:
            issue = "EV power read watchdog expired"
        if issue:
            self.lose_evidence()
            a.charging_since = None
            self.status = issue
            await self.stop(command, observation)
            if (command.current_a or command.prepare_phase) and observation.connected:
                self.unhealthy_since = self.unhealthy_since or command.at
                if (command.at - self.unhealthy_since).total_seconds() >= 30:
                    await self.fail(command, observation, issue)
            return
        self.unhealthy_since = None
        if error := r.error():
            await self.fail(command, observation, error + "; inspect before restart")
            return
        # Stop evidence belongs to continuous observations, not a plan/target identity.
        self.reconcile_force(command.at, observation)
        pending_force = self.pending.get("force")
        stopped = not pending_force and r.code("force") == 1 and abs(observation.ev_power_kw) < .1
        fresh_power = -5 <= (command.at - observation.at).total_seconds() <= r.maximum_age
        contiguous = (self.stop_observed_at is not None
                      and 0 <= (observation.at - self.stop_observed_at).total_seconds() <= r.maximum_age)
        if stopped and fresh_power and observation.connected:
            if not contiguous:
                a.zero_since = None
            a.zero_since = a.zero_since or command.at
            self.stop_observed_at = observation.at
        else:
            a.zero_since = self.stop_observed_at = None
        if (not contiguous or not a.zero_since or not r.stopped()
                or r.stop_lost and self.stopped_since and r.stop_lost > self.stopped_since):
            self.stopped_since = None
        if a.zero_since and r.stopped():
            self.stopped_since = self.stopped_since or command.at
        if (pending_force or not observation.connected or r.code("force") != 2 or not r.allowed()
                or r.permission_lost and self.allowed_since and r.permission_lost > self.allowed_since):
            self.allowed_since = None
        if not pending_force and observation.connected and r.code("force") == 2 and r.allowed():
            self.allowed_since = self.allowed_since or command.at
        phase = {1: 1, 2: 3}[r.code("phase")]
        self.observed_phase = r.code("phase")
        a.phase = phase
        self.desired = command
        off = (not command.current_a and not command.prepare_phase) or not observation.connected
        if ((off or command.prepare_phase or command.phases != phase) and observation.connected
                and self.start_requested_at and not command.required_stop
                and (not command.valid_until or command.at < command.valid_until)
                and (not self.allowed_since or (command.at - self.allowed_since).total_seconds() < PERMISSION_HOLD_SECONDS)):
            if pending_force:
                await self.confirm("force", 2, command, observation)
            elif not self.allowed_since and (command.at - self.start_requested_at).total_seconds() >= ACKNOWLEDGEMENT_TIMEOUT_SECONDS:
                await self.fail(command, observation, "go-e permission was not confirmed within 30 seconds")
            self.status = "Waiting for confirmed start before routine stop"
            return
        if off:
            # OFF pre-empts every start/setting. Dispatched settings remain tracked for reconciliation.
            self.restart_phase = None
            self.phase_started = None
            a.target_phase = a.awaiting_phase = None
            a.charging_since = None
            self.waiting_since = self.no_power_since = None
            self.status = "EV stopped"
            confirmed = await self.confirm("force", 1, command, observation)
            self.observe_stopped(command, observation, confirmed)
            if confirmed and self.stopped_since and "current" not in self.uncertain:
                # The obsolete setting is inert while stopped. Re-read it before any later start.
                self.pending.pop("current", None)
            if confirmed and (pending_phase := self.pending.get("phase")):
                await self.confirm("phase", pending_phase[0], command, observation)
            if abs(observation.ev_power_kw) >= .1:
                self.stopping_since = self.stopping_since or command.at
                if confirmed and (command.at - self.stopping_since).total_seconds() >= STUCK_STOP_TIMEOUT_SECONDS:
                    await self.fail(command, observation, "EV power did not stop after the confirmed stop request")
            else:
                self.stopping_since = None
            return
        minimum, maximum = r.limits(a.c.minimum_current_a, a.c.maximum_current_a)
        if (command.phases not in a.c.phases or type(command.current_a) is not int
                or not command.prepare_phase and (not minimum <= command.current_a <= maximum
                    or command.ev_kw + 1e-8 < command.current_a * command.phases * a.c.voltage / 1000)):
            self.status = f"Invalid EV target: fixed supported phase and current within charger limits {minimum}–{maximum} A required"
            await self.fail(command, observation, self.status)
            return
        # Reconcile an already-dispatched selector before acting on a replacement target.
        pending_phase = self.pending.get("phase")
        if pending_phase and not await self.confirm("phase", pending_phase[0], command, observation):
            return
        if command.phases != phase or self.phase_started is not None:
            self.status = "Preparing charger phase change"
            self.no_power_since = None
            a.charging_since = None
            self.phase_started = self.phase_started or command.at
            a.target_phase = command.phases
            if (command.at - self.phase_started).total_seconds() >= PHASE_TIMEOUT_SECONDS:
                await self.fail(command, observation, "go-e phase change timed out; EV remains stopped")
                return
            if not await self.confirm("force", 1, command, observation):
                return
            if not stopped or not fresh_power:
                self.status = "Waiting for EV power to stop"
                return
            self.observe_stopped(command, observation, True)
            if not minimum <= 6 <= maximum:
                await self.fail(command, observation, "Phase preparation requires a permitted 6 A setting")
                return
            if not await self.confirm("current", 6, command, observation):
                return
            if command.phases != phase:
                if a.zero_since is None or (command.at - a.zero_since).total_seconds() < PHASE_STOP_SECONDS:
                    return
                if not await self.confirm("phase", 2 if command.phases == 3 else 1, command, observation):
                    return
            if r.code("charger_status") in (22, 23):
                a.awaiting_phase = command.phases
                self.status = "Waiting for charger phase transition"
                return
            a.phase = command.phases
            a.target_phase = a.awaiting_phase = None
            self.phase_started = None
            self.restart_phase = command.phases
        if command.prepare_phase:
            confirmed = await self.confirm("force", 1, command, observation)
            self.observe_stopped(command, observation, confirmed)
            if confirmed:
                self.status = command.reason if observation.ev_power_kw < .1 else "Waiting for EV power to stop"
            return
        if (self.no_power_since is not None and observation.ev_power_kw < .1
                and (command.at - self.no_power_since).total_seconds() >= WAITING_TIMEOUT_SECONDS):
            reason = r.waiting() or "Requested charging delivered less than 100 W across changing states"
            await self.fail(command, observation, reason + "; waiting exceeded 2 minutes")
            return
        # Current-only changes stay live. Every actual restart waits for a settled stop.
        pending_force = self.pending.get("force")
        starting = (pending_force is not None and pending_force[0] == 2
                    and (a.resume_after is None or command.at >= a.resume_after))
        needs_resume = a.resume_after is not None or r.code("force") != 2 or pending_force is not None
        if needs_resume and not starting:
            confirmed = await self.confirm("force", 1, command, observation)
            self.observe_stopped(command, observation, confirmed)
            if not confirmed:
                return
            if abs(observation.ev_power_kw) >= .1:
                self.status = "Waiting for EV power below 100 W before restart"
                self.stopping_since = self.stopping_since or command.at
                if (command.at - self.stopping_since).total_seconds() >= STUCK_STOP_TIMEOUT_SECONDS:
                    await self.fail(command, observation, "EV power did not stop after the confirmed stop request")
                return
            self.stopping_since = None
            if self.restart_phase is None and not self.stopped_since:
                self.status = "Waiting for confirmed stopped charger, car and withdrawn permission"
                return
        target_current = command.current_a
        if self.restart_phase is not None:
            if observation.ev_power_kw >= .1 and r.code("force") == 2 and "force" not in self.pending:
                self.restart_phase = None
            else:
                target_current = 6
        pending_current = self.pending.get("current")
        if pending_current and not await self.confirm("current", pending_current[0], command, observation):
            return
        current = int(r.number("current"))
        if target_current < current and not (stopped and fresh_power):
            if self.last_downward_at is not None and (command.at - self.last_downward_at).total_seconds() < CURRENT_STEP_SECONDS:
                self.status = "Waiting for next live 1 A reduction"
                return
            target_current = current - 1
            # Reserve the clock before the await; a target/generation change cannot erase a dispatched step.
            self.last_downward_at = command.at
        if not await self.confirm("current", target_current, command, observation):
            return
        if not starting and self.restart_phase is None and a.resume_after is not None and command.at < a.resume_after:
            remaining = math.ceil((a.resume_after - command.at).total_seconds())
            self.status = f"EV restart settling: {remaining} seconds remaining"
            return
        if not await self.confirm("force", 2, command, observation):
            return
        a.resume_after = None
        self.stopping_since = None
        self.stop_sent = None
        self.no_power_since = (self.no_power_since or command.at) if observation.ev_power_kw < .1 else None
        waiting = r.waiting()
        if waiting or not r.allowed():
            a.charging_since = None
            self.status = waiting or "Charger does not allow charging"
            if observation.ev_power_kw >= .1:
                self.waiting_since = None  # Actual delivery ends a non-delivery wait, despite a lagging status.
                return
            self.waiting_since = self.no_power_since
            return
        self.waiting_since = None
        self.status = "Charging command confirmed"
        if observation.ev_power_kw < .1:
            a.charging_since = a.charging_since or command.at
            if (command.at - a.charging_since).total_seconds() >= NON_DELIVERY_TIMEOUT_SECONDS:
                await self.fail(command, observation, "Confirmed charging request delivered less than 100 W for 90 seconds",
                                reboot=r.vehicle.reboot_issue(command.at) is None)
        else:
            a.charging_since = None
