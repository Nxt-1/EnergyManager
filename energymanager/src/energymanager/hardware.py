"""Persisted master and EV authority; observation and planning remain independent."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import aiohttp

from .control import GuardedActuator
from .settings import ConfigurationFile, SETTING_FIELDS
from .store import StorageUnavailable

if TYPE_CHECKING:
    from .service import Application


EV_ACTUATORS = frozenset(("actuators.force", "actuators.phase", "actuators.current"))


class HardwareControl:
    def __init__(self, application: Application, configuration: ConfigurationFile) -> None:
        self.application, self.configuration = application, configuration
        self.requested = application.store.get("hardware_control_enabled", False) is True
        self.ev_requested = application.store.get("ev_control_enabled", True) is True
        self.ev_changing = False
        self.ev_lock = asyncio.Lock()
        self.ev_epoch = 0
        self.lock = asyncio.Lock()
        self.epoch = 0
        self.error: str | None = None
        self.task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self.task = asyncio.create_task(self.resume())

    def ev_state(self) -> dict[str, Any]:
        readiness = self.readiness_reason()
        effective = (self.ev_requested and not self.ev_changing and readiness is None
                     and bool(getattr(self.application.actuator, "enabled", False)))
        return {"requested": self.ev_requested, "enabled": effective, "changing": self.ev_changing,
                "revision": self.application.revision,
                "reason": ("EV commands are settling" if self.ev_changing else
                           "Hands-off: observe only; plans are advisory" if not self.ev_requested else
                           readiness or (None if effective else "Master hardware control is off"))}

    async def set_ev_requested(self, enabled: bool) -> dict[str, Any]:
        app = self.application
        if enabled and not self.ev_requested and getattr(app.actuator, "enabled", False):
            previous = self.ev_epoch
            await self.check_ev_actuators()
            if previous != self.ev_epoch:
                return self.ev_state()
        self.ev_epoch += 1
        epoch = self.ev_epoch
        # Persist before acknowledging; revocation itself is synchronous before the first await.
        if not enabled:
            self.ev_requested = False
            app.controller.ev_enabled = False
            if isinstance(app.actuator, GuardedActuator):
                app.actuator.ev_enabled = False
                app.actuator.ev_epoch += 1
        app.store.put("ev_control_enabled", enabled)
        self.ev_requested = enabled
        self.ev_changing = True
        try:
            async with self.ev_lock:
                if isinstance(app.actuator, GuardedActuator):
                    async with app.actuator.lock:
                        if epoch != self.ev_epoch:
                            return self.ev_state()
                        actuator = app.actuator
                        actuator.ev_epoch += 1
                        actuator.target_phase = actuator.awaiting_phase = None
                        actuator.zero_since = actuator.resume_after = None
                        actuator.charging_since = None
                        if actuator.goe_control:
                            actuator.goe_control.reset()
                        actuator.ev_enabled = enabled
                self.ev_requested = enabled
                app.controller.ev_enabled = enabled
                app.changed("ev_control_enabled" if enabled else "ev_control_disabled", ev=True)
                app.store.event("ev_control", {"requested": enabled})
        finally:
            if epoch == self.ev_epoch:
                self.ev_changing = False
        return self.ev_state()

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    def readiness_reason(self) -> str | None:
        app = self.application
        if app.shutdown:
            return "EnergyManager is stopping"
        if app.demo:
            return "Demo mode: select configured mode in the HA app"
        try:
            settings = self.configuration.read()
        except (OSError, ValueError, TypeError, KeyError):
            return "Settings could not be read"
        if settings["issues"]:
            return "Complete the highlighted settings"
        if settings["restart_required"]:
            return "Restart EnergyManager to apply saved settings"
        if app.ha is None or not isinstance(app.actuator, GuardedActuator):
            return "Home Assistant is not connected"
        observation = app.observation
        age = (app.now() - observation.at).total_seconds()
        if observation.quality != "measured" or not -5 <= age <= app.policy.measurement_max_age_seconds:
            return "Waiting for valid live measurements"
        return None

    def state(self) -> dict[str, Any]:
        enabled = bool(getattr(self.application.actuator, "enabled", False))
        reason = self.readiness_reason()
        return {"requested": self.requested, "enabled": enabled, "can_enable": reason is None,
                "reason": self.error or reason, "changing": self.lock.locked()}

    def update_policy(self, enabled: bool) -> None:
        app = self.application
        app.policy = replace(app.policy, control_enabled=enabled)
        app.snapshot = replace(app.snapshot, policy=app.policy)
        app.controller.p = app.policy
        app.changed("hardware_control_enabled" if enabled else "hardware_control_disabled", ev=True, ess=True)
        if enabled:
            app.plan_recovery.attempt()

    async def check_ev_actuators(self) -> None:
        """Check only the charger controls on return from hands-off mode."""
        ha = self.application.ha
        if ha is None:
            raise ValueError("Home Assistant is not connected")
        values = self.configuration.read()["values"]
        for field in SETTING_FIELDS:
            if field.path not in EV_ACTUATORS:
                continue
            entity = values[field.path]
            try:
                row = await ha.current_state(entity)
            except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
                raise ValueError(f"{field.label} could not be checked in Home Assistant") from exc
            if (not isinstance(row, dict) or row.get("entity_id") != entity
                    or row.get("state") in (None, "unknown", "unavailable")
                    or not isinstance(row.get("attributes", {}), dict)):
                raise ValueError(f"{field.label} is unavailable")
            unit = row.get("attributes", {}).get("unit_of_measurement")
            if field.units and unit and unit not in field.units:
                raise ValueError(f"{field.label} has an incompatible unit")

    async def set_requested(self, enabled: bool) -> dict[str, Any]:
        self.epoch += 1
        epoch = self.epoch
        app = self.application
        actuator = app.actuator
        if not enabled:
            # Revoke synchronously, including a queued enable or an in-flight multi-write dispatch.
            was_enabled = isinstance(actuator, GuardedActuator) and actuator.enabled
            self.requested = False
            if isinstance(actuator, GuardedActuator):
                actuator.enabled = False
            self.update_policy(False)
            persistence_error = None
            try:
                app.store.put("hardware_control_enabled", False)
            except (OSError, StorageUnavailable) as exc:
                persistence_error = exc
            async with self.lock:
                try:
                    if was_enabled and isinstance(actuator, GuardedActuator):
                        self.error = None
                        await actuator.stop(app.revision)
                    if persistence_error:
                        raise RuntimeError("Hardware control is off; its saved state could not be updated")
                except RuntimeError as exc:
                    self.error = str(exc)
                    raise
            app.store.event("hardware_control", {"enabled": False})
            return self.state()

        async with self.lock:
            if epoch != self.epoch:
                raise ValueError("Hardware control request was superseded")
            reason = self.readiness_reason()
            if reason:
                raise ValueError(reason)
            if not isinstance(actuator, GuardedActuator):
                raise ValueError("No hardware adapter is available")
            app.store.put("hardware_control_enabled", True)
            self.requested, self.error = True, None
            if actuator.goe_control:
                actuator.goe_control.reset()
            actuator.enabled = True
            self.update_policy(True)
            app.store.event("hardware_control", {"enabled": True})
            return self.state()

    async def resume(self) -> None:
        while not self.application.shutdown:
            if (self.requested and not getattr(self.application.actuator, "enabled", False)
                    and self.readiness_reason() is None):
                try:
                    await self.set_requested(True)
                except (ValueError, RuntimeError, OSError) as exc:
                    self.error = str(exc)
            await asyncio.sleep(5)
