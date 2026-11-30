"""HA state validation, input-read watchdog and independent Overview values."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .domain import Capabilities, instant, json_data
from .measurements import HousePowerMismatch, MeasurementOptions


@dataclass(frozen=True)
class Reading:
    entity_id: str
    value: float | str | None
    unit: str | None
    reported_at: datetime | None
    received_at: datetime
    maximum_read_age: float | None
    timestamp_source: str | None
    error: str | None = None
    raw_state: str | None = None
    raw_unit: str | None = None

    @classmethod
    def parse(cls, entity: str, row: dict[str, Any] | BaseException, received_at: datetime,
              unit: str | None, maximum_read_age: float | None, *, nonnegative: bool = False) -> Reading:
        value: float | str | None = None
        reported_at = None
        source = None
        error = None
        raw_state = None
        raw_unit = None
        try:
            if isinstance(row, BaseException):
                raise ValueError(f"could not read entity ({type(row).__name__})")
            raw = str(row["state"])
            raw_state = raw[:256]
            actual_unit = row.get("attributes", {}).get("unit_of_measurement")
            raw_unit = str(actual_unit)[:64] if actual_unit is not None else None
            source = "last_reported" if row.get("last_reported") else "last_updated"
            timestamp = row.get(source)
            if timestamp:
                try:
                    reported_at = instant(timestamp)
                except (ValueError, TypeError, AttributeError):
                    pass  # HA report metadata is diagnostic; availability/value checks grant authority.
            if raw.lower() in ("unknown", "unavailable", "none", ""):
                raise ValueError(f"state is {raw or 'empty'}")
            if unit is None:
                value = raw
            else:
                value = float(raw)
                if not math.isfinite(value):
                    value = None
                    raise ValueError("value is not finite")
                if unit == "%" and not 0 <= value <= 100:
                    value = None
                    raise ValueError("percentage must be between 0 and 100")
                if unit == "kW" and actual_unit == "W":
                    value /= 1000
                elif unit == "kWh" and actual_unit == "Wh":
                    value /= 1000
                elif actual_unit != unit:
                    value = None
                    raise ValueError(f"requires declared {unit} units (received {actual_unit!r})")
                if nonnegative and value < 0:
                    value = None
                    raise ValueError("value must be nonnegative")
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            error = str(exc)
        return cls(entity, value, unit, reported_at, received_at, maximum_read_age, source, error,
                   raw_state, raw_unit)

    def context(self) -> str:
        """Describe the original HA reading, even if numeric or unit validation failed."""
        return f"state={self.raw_state!r}, unit={self.raw_unit!r}, read_at={self.received_at.isoformat()}"

    def issue(self, at: datetime) -> str | None:
        reason = self.error
        if not reason:
            age = (at - self.received_at).total_seconds()
            if age < -5:
                reason = "HA input-read clock moved backwards"
            elif self.maximum_read_age is not None and age > self.maximum_read_age:
                reason = f"last read from HA {age:.1f} s ago; watchdog limit {self.maximum_read_age:g} s"
        return f"{self.entity_id}: {reason} ({self.context()})" if reason else None

    def require(self, at: datetime) -> float | str:
        issue = self.issue(at)
        if issue or self.value is None:
            raise ValueError(issue or f"{self.entity_id}: value is missing")
        return self.value


class LiveInputs:
    """Retain successful reads even when another entity prevents a control snapshot."""

    def __init__(self, entities: dict[str, str], options: MeasurementOptions, maximum_read_age: float) -> None:
        self.entities, self.options = entities, options
        self.maximum_read_age = maximum_read_age
        self.readings: dict[str, Reading] = {}

    def update(self, values: dict[str, Any], received_at: datetime, *, pushed: bool = False) -> None:
        units = {key: "kW" for key in (
            "house_kw", "pv_ac_kw", "pv_dc_kw", "ev_kw", "ess_kw", "grid_import_kw",
            "grid_export_kw", "monthly_peak_kw")}
        units.update(ev_soc="%", ess_soc="%", ev_total_kwh="kWh", grid_import_kwh="kWh", grid_export_kwh="kWh",
                     quarter_import_kwh="kWh" if self.options.quarter_source == "energy" else "kW")
        if not pushed:
            self.readings = {}
        for key, row in values.items():
            self.readings[key] = Reading.parse(self.entities[key], row, received_at, units.get(key),
                None if pushed else self.maximum_read_age, nonnegative=key in (
                    "pv_ac_kw", "pv_dc_kw", "grid_import_kw", "grid_export_kw", "quarter_import_kwh",
                    "monthly_peak_kw", "ev_total_kwh", "grid_import_kwh", "grid_export_kwh"))

    def number(self, key: str, at: datetime) -> float:
        return float(self.readings[key].require(at))

    def house_power(self, at: datetime) -> float:
        keys: tuple[str, ...]
        source = self.options.house_source
        if source == "separate_grid":
            keys = ("grid_import_kw", "grid_export_kw", "ev_kw", "pv_ac_kw", "ess_kw")
            measured = self.number("grid_import_kw", at) - self.number("grid_export_kw", at)
        else:
            keys = ("house_kw",)
            measured = self.number("house_kw", at)
        if source == "total_consumption":
            keys += ("ev_kw",)
        elif source == "signed_grid":
            keys += ("ev_kw", "pv_ac_kw", "ess_kw")
        ev, pv, ess = (self.number(key, at) if key in keys else 0.
                       for key in ("ev_kw", "pv_ac_kw", "ess_kw"))
        try:
            return self.options.house_power(measured, ev, pv, ess)
        except ValueError as exc:
            context = "; ".join(f"{self.readings[key].entity_id} ({self.readings[key].context()})" for key in keys)
            message = f"{exc}; contributing inputs: {context}"
            if isinstance(exc, HousePowerMismatch):
                raise HousePowerMismatch(message) from exc
            raise ValueError(message) from exc

    def measurement(self, at: datetime, capabilities: Capabilities) -> dict[str, Any]:
        """Archive each source on its own validity, including its original identity and times."""
        fields = {
            "pv_ac_kw": "pv_ac_kw", "pv_dc_kw": "pv_dc_kw", "ev_kw": "ev_power_kw", "ess_kw": "ess_power_kw",
            "ess_soc": "ess_kwh", "ev_soc": "ev_kwh", "monthly_peak_kw": "monthly_peak_kw",
        }
        if self.options.house_source == "separate_grid":
            fields.update(grid_import_kw="grid_import_kw", grid_export_kw="grid_export_kw")
        sources: dict[str, Any] = {}
        sample: dict[str, Any] = {"source_readings": sources, "house_source": self.options.house_source}
        for key, field in fields.items():
            reading = self.readings.get(key)
            value = None
            if reading is not None:
                issue = reading.issue(at)
                value = reading.value if issue is None else None
                sources[key] = {"entity_id": reading.entity_id, "value": value, "unit": reading.unit,
                                "raw_unit": reading.raw_unit, "reported_at": json_data(reading.reported_at),
                                "received_at": json_data(reading.received_at),
                                "timestamp_source": reading.timestamp_source, "issue": issue}
            if isinstance(value, float) and key in ("ev_soc", "ess_soc"):
                value *= (capabilities.ev_capacity_kwh if key == "ev_soc" else capabilities.ess_capacity_kwh) / 100
            sample[field] = value
        sample["monthly_peak_valid"] = sample["monthly_peak_kw"] is not None
        try:
            sample["house_kw"] = self.house_power(at)
        except (KeyError, ValueError):
            sample["house_kw"] = None
        if self.options.house_source != "separate_grid" and "house_kw" in self.readings:
            sources["house_kw"] = json_data(self.readings["house_kw"])
        return sample

    def view(self, at: datetime, capabilities: Capabilities) -> dict[str, Any]:
        if not self.readings:
            return {"readings": {}, "cards": {}}
        readings = {
            key: {**json_data(reading), "issue": reading.issue(at),
                  "report_age_seconds": (at - reading.reported_at).total_seconds() if reading.reported_at else None,
                  "read_age_seconds": (at - reading.received_at).total_seconds(),
                  "display_current": reading.maximum_read_age is None and reading.issue(at) is None}
            for key, reading in self.readings.items()
        }

        def card(keys: tuple[str, ...], calculate: Callable[..., float]) -> dict[str, Any]:
            selected = [self.readings[key] for key in keys]
            issues = [issue for reading in selected if (issue := reading.issue(at))]
            value = None
            numbers = [reading.value for reading in selected if isinstance(reading.value, float)
                       and (reading.maximum_read_age is not None or reading.issue(at) is None)]
            if len(numbers) == len(selected):
                try:
                    value = calculate(*numbers)
                    if not math.isfinite(value):
                        value = None
                        raise ValueError("Calculated value is not finite")
                except ValueError as exc:
                    issues.append(str(exc))
            return {"value": value, "issues": issues}

        def display(key: str) -> str:
            value = self.readings[key].value
            return f"{value:.2f}" if isinstance(value, float) else "unavailable"

        power_keys = ("ev_kw", "pv_ac_kw", "ess_kw")
        house_keys: tuple[str, ...]
        if self.options.house_source == "separate_grid":
            house_keys = ("grid_import_kw", "grid_export_kw", *power_keys)
            house = card(house_keys, lambda imported, exported, ev, pv, ess:
                         self.options.house_power(imported - exported, ev, pv, ess))
            grid = card(("grid_import_kw", "grid_export_kw"), lambda imported, exported: imported - exported)
        else:
            house_keys = ("house_kw", *power_keys)
            house = card(house_keys, self.options.house_power)
            grid = card(house_keys, lambda measured, ev, pv, ess:
                        self.options.house_power(measured, ev, pv, ess) + ev - pv - ess)
        solar = card(("pv_ac_kw", "pv_dc_kw"), lambda ac, dc: ac + dc)
        ess = card(("ess_soc",), lambda soc: soc)
        ev = card(("ev_soc",), lambda soc: soc)
        quarter = self.readings["quarter_import_kwh"]
        quarter_kwh = None
        if isinstance(quarter.value, float):
            try:
                quarter_kwh = self.options.quarter_energy(
                    quarter.value, at if quarter.maximum_read_age is None else quarter.received_at
                )
            except ValueError as exc:
                grid["issues"].append(f"{quarter.entity_id}: {exc}")
        if issue := quarter.issue(at):
            grid["issues"].append(issue)
        grid["label"] = (f"Quarter-hour import {quarter_kwh:.2f} kWh" if quarter_kwh is not None
                         else "Quarter-hour import unavailable")
        solar["label"] = f"AC {display('pv_ac_kw')} · DC {display('pv_dc_kw')} kW"
        # A stale explicit read can remain visible with its issue. Pushed readings
        # are already unavailable when their subscription epoch ends.
        if self.options.house_source in ("direct", "total_consumption"):
            keys = ("house_kw",) if self.options.house_source == "direct" else ("house_kw", "ev_kw")
            house = card(keys, lambda measured, ev=0.: self.options.house_power(measured, ev, 0., 0.))
        house["label"] = "Household demand estimate"
        automatic = capabilities.ess_automatic_kwh / capabilities.ess_capacity_kwh * 100
        lower = capabilities.ess_lower_kwh / capabilities.ess_capacity_kwh * 100
        ess["label"] = f"Automatic {automatic:.1f}% · lower {lower:.1f}% · {display('ess_kw')} kW"
        if issue := self.readings["ess_kw"].issue(at):
            ess["issues"].append(issue)
        connected = self.readings["connected"]
        ev["label"] = ("Connection unavailable" if connected.issue(at) else "Connected"
                       if str(connected.value).lower() in ("on", "true", "connected") else "Away / disconnected")
        if issue := connected.issue(at):
            ev["issues"].append(issue)
        return {"readings": readings, "quarter": {"at": quarter.received_at.isoformat(),
                "energy_kwh": quarter_kwh, "issue": quarter.issue(at)},
                "cards": {"grid": grid, "solar": solar, "house": house, "ess": ess, "ev": ev}}
