"""Explicit commissioning configuration; synthetic defaults cannot silently enable commands."""

from __future__ import annotations

import json
from dataclasses import fields, replace
from importlib.resources import files
from pathlib import Path
from typing import Any

from .adapters import HomeAssistantAdapter
from .control import GuardedActuator
from .domain import Capabilities, Policy
from .ev_power import PUMA_PROFILE, PUMA_VOLTAGE
from .forecasts import demo_snapshot
from .service import Application
from .store import Store
from .notifications import NotificationTarget
from .connections import HomeAssistantConnection
from .measurements import MeasurementOptions, installation_configuration
from .forecast_service import InstallationForecast
from .pv_forecast import PlaneWeatherHour
from .open_meteo import FORECAST_URL
from .ev_faults import EVFaults
from .ev_learning import Departures, EVLearning, vehicle_entities
from .goe import GoEReadings
from .settings import ENTITY_ID, HEAT_PUMP_KEYS


def create_configuration_if_missing(path: Path) -> bool:
    """Create the packaged starter configuration without replacing any existing path."""
    if path.exists():
        return False
    template = files("energymanager").joinpath("defaults", "configuration.example.json").read_bytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as destination:
            destination.write(template)
    except FileExistsError:
        return False  # Another startup may have created it after the existence check.
    return True


def configured_application(path: Path, store: Store, *, weather_url: str = FORECAST_URL,
                           addon: bool = False) -> Application:
    data: dict[str, Any] = installation_configuration(json.loads(path.read_text(encoding="utf-8")))
    required_capabilities = {
        f.name for f in fields(Capabilities) if f.name not in ("phase_dwell_seconds", "ess_min_kwh", "ev_power_profile")
    }
    if required_capabilities - set(data.get("capabilities", {})):
        return pending_configuration(store,
            "All physical capabilities must be explicitly configured; no synthetic commissioning defaults"
        )
    required_policy = {
        "import_eur_kwh",
        "export_eur_kwh",
        "capacity_eur_kw_month",
        "billing_floor_kw",
        "automatic_peak_kw",
        "ev_value_eur_kwh",
        "ess_value_eur_kwh",
        "timezone",
    }
    if required_policy - set(data.get("policy", {})):
        return pending_configuration(store, "Tariffs, valuations, timezone and permission limits must be explicit")
    try:
        configured = data["capabilities"]
        profile = PUMA_PROFILE if configured["voltage"] == PUMA_VOLTAGE else None
        c = Capabilities(**{**configured, "ev_power_profile": profile})
        # The Overview switch is the sole authority; old commissioning flags cannot activate it.
        p = Policy(**{**data["policy"], "control_enabled": False})
        budget = p.planning_budget_seconds
        if type(budget) not in (int, float) or not 1 <= budget <= 600:
            raise ValueError("Planning budget must be between 1 and 600 seconds")
        connection = HomeAssistantConnection.resolve(data, addon=addon)
        target = NotificationTarget.from_data(data.get("notification_target"))
    except (ValueError, TypeError) as exc:
        return pending_configuration(store, str(exc))
    if not data.get("actuators", {}).get("phase"):
        return pending_configuration(store, "Select the charger phase selector")
    # Informational meters share the subscription but are never control inputs.
    measurements = dict(data["measurements"])
    heat = {key: measurements.pop(key, None) for key in HEAT_PUMP_KEYS}
    ha = HomeAssistantAdapter(
        connection.url,
        measurements,
        connection.token,
        allow_remote=connection.allow_remote,
        measurement_options=MeasurementOptions.installation(),
        phase_entity=data.get("actuators", {}).get("phase"),
        measurement_max_age_seconds=p.measurement_max_age_seconds,
        websocket_url="http://supervisor/core/websocket" if addon else None,
    )
    forecast = InstallationForecast(ha, store, allow_remote=connection.allow_remote, weather_url=weather_url,
                                    max_age_seconds=p.forecast_max_age_seconds,
                                    measurement_max_age_seconds=p.measurement_max_age_seconds)
    placeholder = demo_snapshot(policy=p, goals=())
    placeholder = replace(
        placeholder,
        capabilities=c,
        observation=replace(
            placeholder.observation, ev_kwh=c.ev_capacity_kwh * 0.5, ess_kwh=c.ess_automatic_kwh, quality="unknown"
        ),
        provenance="Inputs pending · placeholder has no measurement or command authority",
    )
    application = Application(store, policy=p, snapshot=placeholder, demo=False, ha=ha, forecast=forecast)
    learning = vehicle_entities(measurements, data.get("ev_diagnostics", {}).get("vehicle_charging", ""))
    if learning:
        def departures(now: float) -> Departures:
            hours: tuple[PlaneWeatherHour, ...] = ()
            if forecast.pv and forecast.air_series:
                age = now - forecast.pv.generated_at_utc.timestamp()
                if 0 <= age <= forecast.max_age_seconds:
                    hours = forecast.air_series.hours
            result: Departures = []
            for goal in application.goals:
                at = goal.deadline.timestamp()
                if goal.kind == "trip" and 0 < at - now <= 1800:
                    air = next((hour.temperature_c for hour in hours
                                if 0 < hour.period_end_local.timestamp() - at <= 3600), None)
                    result.append((at, goal.distance_km, air))
            return result

        application.ev_learning = EVLearning(store, ha, learning, c.ev_capacity_kwh,
                                             p.consumption_kwh_per_100km, departures)
    application.archive_meters = {key: entity for key, entity in heat.items()
                                  if isinstance(entity, str) and ENTITY_ID.fullmatch(entity)}
    if connection.allow_remote:
        store.enable_market()
    application.notifications.client = ha
    application.notifications.target = target
    actuators = {key: value for key, value in data["actuators"].items()
                 if key in ("force", "phase", "current", "ess_setpoint")}
    application.actuator = GuardedActuator(
        ha, actuators, c, enabled=False,
        generation=lambda: application.revision,
        clock=application.now,
        ev_guard=application.ev_command_usable,
        start_guard=application.ev_start_covered,
        connection_epoch=lambda: (ha.subscription.epoch if ha.subscription.ready else None) if ha.subscribed else 0,
        on_write=lambda body: store.event("actuator_service", body),
        charger=GoEReadings(actuators, data.get("ev_diagnostics", {}), p.measurement_max_age_seconds),
    )
    application.actuator.ev_enabled = store.get("ev_control_enabled", True) is True
    application.controller.ev_enabled = application.actuator.ev_enabled
    application.ev_faults = EVFaults(application, data.get("ev_diagnostics", {}))
    return application


def pending_configuration(store: Store, reason: str) -> Application:
    """Keep the editor available for incomplete files, without a live input or actuator adapter."""
    placeholder = demo_snapshot(goals=())
    placeholder = replace(placeholder, observation=replace(placeholder.observation, quality="unknown"),
                          provenance="Installation settings incomplete · no live measurements")
    application = Application(store, snapshot=placeholder, demo=False)
    application.accepted = None  # Stored decision evidence remains available through history.
    application.configuration_error = reason
    application.status, application.error = "settings_incomplete", "Complete the highlighted settings"
    store.event("configuration_incomplete", {"reason": reason})
    return application
