"""Persisted EV delivery incidents, notifications and read-only diagnostic exports."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import aiohttp

from .control import Command, GuardedActuator
from .domain import Observation, instant, json_data
from .store import StorageUnavailable, Store, read_history, recorded_at

if TYPE_CHECKING:
    from .service import Application

CLOSED = ("recovered", "acknowledged")


class EVFaults:
    def __init__(self, application: Application, diagnostics: dict[str, str] | None = None) -> None:
        self.app = application
        self.diagnostics = diagnostics or {}
        self.current: dict[str, Any] | None = application.store.get("ev_incident")
        self.pending_save = False
        self.tasks: list[asyncio.Task[None]] = []
        self.sample_changed = asyncio.Event()
        self.next_notification: datetime | None = None
        actuator = application.actuator
        if not isinstance(actuator, GuardedActuator):
            raise ValueError("EV recovery requires the guarded actuator")
        self.actuator = actuator
        self.actuator.on_delivery_fault = self.capture
        if self.current and self.current["status"] not in CLOSED:
            self.actuator.delivery_fault = True
            self.actuator.delivery_fault_at = instant(self.current["detected_at"])
            if self.current["status"] in ("pending", "rebooting", "verifying"):
                # Older versions could exit mid-recovery. Preserve the incident for inspection.
                self.current.update(status="unresolved", reason="Previous charging fault requires inspection")
                self.save()

    def start(self) -> None:
        self.tasks = [asyncio.create_task(self.loop()), asyncio.create_task(self.sample_loop())]

    async def close(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def save(self) -> None:
        assert self.current is not None
        try:
            self.app.store.save_ev_incident(self.current)
        except StorageUnavailable:
            self.pending_save = True
            raise
        self.pending_save = False

    def capture(self, command: Command, observation: Observation, since: datetime) -> None:
        if self.current and self.current["status"] not in CLOSED:
            return
        self.current = {"id": uuid4().hex, "started_at": since.isoformat(),
                        "detected_at": command.at.isoformat(), "status": "unresolved",
                        "reason": self.actuator.delivery_reason,
                        "charger": self.actuator.charger.view(command.at) if self.actuator.charger else None,
                        "resolved_at": None,
                        "notification": "pending", "command": json_data(command),
                        "observation": json_data(observation)}
        self.next_notification = None
        self.save()
        self.exclude_from_plan()

    def exclude_from_plan(self) -> None:
        # Keep the generation of the protective OFF currently being dispatched.
        # Replace the calculation by request ID and revoke only EV work.
        self.app.ev_valid = False
        self.app.revoked_members.add("ev")
        self.app.ev_phase_request = None
        self.app.plan_recovery.cancel("EV fault requires a fresh household schedule")
        self.app.request_plan("ev_fault", restart=True)
        self.app.control_changed.set()

    def fresh(self) -> bool:
        o = self.app.observation
        age = (self.app.now() - o.at).total_seconds()
        return ((self.actuator.charger is None or self.actuator.charger.issue(self.app.now()) is None)
                and o.quality == "measured" and -5 <= age <= self.app.policy.measurement_max_age_seconds
                and o.connected and o.ev_phase_known and o.ev_state_known)

    async def loop(self) -> None:
        while not self.app.shutdown:
            try:
                if self.pending_save:
                    self.save()
                await self.step()
            except StorageUnavailable as exc:
                self.app.error = str(exc)
            except (RuntimeError, OSError, ValueError, aiohttp.ClientError) as exc:
                self.app.error = f"EV incident processing failed: {exc}"
            await asyncio.sleep(1)

    async def step(self) -> None:
        if not self.actuator.ev_enabled:
            return
        self.check_disabled_stop()
        incident = self.current
        if not incident or incident["status"] in CLOSED:
            return
        at = self.app.now()
        if incident["status"] == "unresolved" and (self.next_notification is None or at >= self.next_notification):
            self.next_notification = at + timedelta(seconds=60)
            detected = instant(incident["detected_at"]).astimezone(ZoneInfo(self.app.policy.timezone))
            message = (f"EV charging stopped. Fault detected {detected:%d %b %H:%M:%S}. {incident['reason'].rstrip('.')}. "
                       "Open the EV tab for the five-minute report.")
            delivered = await self.app.notifications.inform("ev-delivery:" + incident["id"],
                {"kind": "ev_delivery_fault", "message": message, "incident_id": incident["id"]})
            notification = ("delivered" if delivered else "retrying") if self.app.notifications.target else "phone not configured"
            if incident["notification"] != notification:
                incident["notification"] = notification
                self.save()

    def check_disabled_stop(self) -> None:
        control, charger = self.actuator.goe_control, self.actuator.charger
        if control is None or charger is None or control.disabled_stop_at is None or self.actuator.enabled:
            return
        at, sent = self.app.now(), control.disabled_stop_at
        # This watchdog verifies physical cessation. It never retires a
        # submitted stop or supplies restart credit to the sequencer.
        if (charger.device_at is not None and charger.device_at > sent and self.app.observation.at > sent
                and control.measured_stop(at, self.app.observation)):
            control.disabled_stop_at = None
        elif (at - sent).total_seconds() >= 30:
            control.disabled_stop_at = None
            command = Command(self.app.revision, None, at, 0, 0, self.app.observation.ev_phases, 0, 0,
                              "Hardware control disabled")
            control.fault(command, self.app.observation, "EV stop after disabling hardware could not be verified")

    def acknowledge(self, identity: str) -> None:
        if not self.current or self.current["id"] != identity or self.current["status"] != "unresolved":
            raise ValueError("Only the current unresolved EV incident can be acknowledged")
        if not self.fresh():
            raise ValueError("Fresh connected EV inputs are required before acknowledging recovery")
        if self.actuator.charger and self.actuator.charger.error():
            raise ValueError("The go-e fault must clear before acknowledging recovery")
        reported_vehicle_fault = any((frame or {}).get("vehicle_charging", {}).get("error")
                                     for frame in (self.current.get("charger"), self.current.get("recovery_charger")))
        if (self.actuator.charger and self.actuator.charger.vehicle.entity and reported_vehicle_fault
                and self.actuator.charger.vehicle.issue(self.app.now())):
            raise ValueError("Fresh vehicle charging status is required to confirm the reported fault has cleared")
        if self.actuator.charger and self.actuator.charger.vehicle.fault(self.app.now()):
            raise ValueError("The reported vehicle charging fault must clear before acknowledging recovery")
        previous = self.current
        self.current = {**previous, "status": "acknowledged", "resolved_at": self.app.now().isoformat(),
                        "reason": "Acknowledged by user; normal planning and input guards still apply"}
        try:
            self.save()
        except StorageUnavailable:
            self.current = previous
            raise
        self.actuator.delivery_fault = False
        self.actuator.delivery_fault_at = self.actuator.charging_since = None
        if self.actuator.goe_control:
            self.actuator.goe_control.reset()
        self.app.changed("ev_fault_acknowledged", ev=True)

    async def sample_loop(self) -> None:
        last_archive = None
        while not self.app.shutdown:
            self.sample_changed.clear()
            at = self.app.now()
            archive = last_archive is None or (at - last_archive).total_seconds() >= 5
            await self.sample(archive=archive)
            if archive:
                last_archive = at
            try:
                await asyncio.wait_for(self.sample_changed.wait(), 5)
            except TimeoutError:
                pass

    def inputs_changed(self, entities: set[str]) -> None:
        if self.actuator.charger and entities.intersection(self.actuator.charger.entities.values()):
            self.sample_changed.set()

    async def sample(self, *, archive: bool = True) -> None:
        ha = self.app.ha
        if ha is None:
            return
        entities = {ha.entities.get(key) for key in ("ev_soc", "connected", "ev_kw", "ev_phases")}
        entities.update(self.actuator.entities.get(key) for key in ("force", "phase", "current"))
        entities.update(self.diagnostics.values())
        if self.actuator.charger:
            entities.update(self.actuator.charger.entities.values())
        readings = {}
        raw_rows = {}
        received = dict(ha.subscription.received) if ha.subscribed else None

        def record(entity: str, row: dict[str, Any]) -> None:
            raw_rows[entity] = row
            state = str(row.get("state", "unknown"))
            readings[entity] = {"state": state[:256], "truncated": len(state) > 256,
                                "reported_at": row.get("last_reported") or row.get("last_updated"),
                                "unit": row.get("attributes", {}).get("unit_of_measurement")}
            if entity == self.actuator.entities.get("current"):
                readings[entity]["limits"] = {key: row.get("attributes", {}).get(key) for key in ("min", "max")}

        async def read(entity: str) -> None:
            try:
                record(entity, await ha.current_state(entity))
            except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, TypeError, KeyError, AttributeError) as exc:
                readings[entity] = {"state": None, "error": type(exc).__name__}

        if received is not None:
            for entity in filter(None, entities):
                try:
                    record(entity, ha.subscription.state(entity))
                except (ValueError, TypeError, AttributeError) as exc:
                    readings[entity] = {"state": None, "error": str(exc)[:120]}
        else:
            await asyncio.gather(*(read(entity) for entity in entities if entity))
        if self.actuator.charger:
            self.actuator.charger.update(raw_rows, self.app.now(), received)
            self.update_limits()
            if received is not None:
                self.app.control_changed.set()
            vehicle = self.actuator.charger.vehicle.view(self.app.now())
            if vehicle["entity_id"] in readings:
                readings[vehicle["entity_id"]]["attributes"] = vehicle["attributes"]
                readings[vehicle["entity_id"]]["vehicle_observed_at"] = None
        if archive:
            self.app.store.event("ev_diagnostics", {"at": self.app.now().isoformat(), "entities": readings})

    def update_limits(self) -> None:
        """Replan against the intersection; never increase the configured installation maximum."""
        charger = self.actuator.charger
        if charger is None or charger.issue(self.app.now()):
            return
        minimum, maximum = charger.limits(self.actuator.c.minimum_current_a, self.actuator.c.maximum_current_a)
        if minimum > maximum:
            return  # The EV dispatch guard reports a disjoint range without inventing capabilities.
        current = self.app.snapshot.capabilities
        if (minimum, maximum) != (current.minimum_current_a, current.maximum_current_a):
            effective = replace(current, minimum_current_a=minimum, maximum_current_a=maximum)
            self.app.snapshot = replace(self.app.snapshot, capabilities=effective)
            self.app.controller.c = effective
            self.app.changed("goe_current_limits", ev=True)


def incident_report(path: Path | Store, incident: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Read from five minutes before onset through ten minutes after detection, if recorded."""
    detected = instant(incident["detected_at"])
    started = instant(incident.get("started_at") or incident["detected_at"])
    start = min(started, detected) - timedelta(minutes=5)
    end = min(now, detected + timedelta(minutes=10))
    deadline = monotonic() + 5
    postgres = isinstance(path, Store) and path.postgres
    order = "at" if postgres else "julianday(at)"
    instant_param = "?" if postgres else "julianday(?)"
    with read_history(path) as connection:
        rows = connection.execute(
            f"SELECT at,kind,body FROM events WHERE {order} BETWEEN {instant_param} AND {instant_param} "
            "AND kind IN ('measurement','command_intent','commanded_dry_run',"
            f"'actuator_service','actuator_error','ev_diagnostics','ev_incident') ORDER BY {order},sequence LIMIT 10001",
            (start.isoformat(), end.isoformat()))
        events = []
        for at, kind, body in rows:
            if monotonic() > deadline:
                raise TimeoutError("EV incident archive read exceeded five seconds")
            events.append({"at": recorded_at(at), "kind": kind, "body": json.loads(body)})
        truncated = len(events) > 10000
        note = ("Only actually recorded data is included. Additional go-e states are available only after "
                "diagnostic collection was installed/configured.")
        if truncated:
            note += (" Report limit reached: only the first 10,000 chronological events are included; "
                     "later events in the requested window are omitted.")
        return {"incident": incident, "window_start": start.isoformat(), "window_end": end.isoformat(),
                "events": events[:10000], "truncated": truncated, "note": note}
