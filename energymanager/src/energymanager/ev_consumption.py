"""Passive Ford journey reconstruction and scoring before training."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

import numpy as np

Record = dict[str, Any]
DAY = 86400
MATCH_WINDOW = 20 * 60


def timestamp(value: Any) -> float | None:
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if isinstance(value, datetime) and value.utcoffset() is not None:
            return value.timestamp()
    except (ValueError, OverflowError, OSError):
        pass
    return None


def number(value: Any, low: float = 0, high: float = 100) -> float | None:
    try:
        parsed = float(value)
        if not isinstance(value, bool) and low <= parsed <= high:
            return parsed
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def reading(role: str, row: Record) -> Record:
    """Allowlist individual fields before buffering or persisting any HA data."""
    state = row.get("state")
    attrs = row.get("attributes")
    if not isinstance(attrs, dict) or state in (None, "unknown", "unavailable"):
        return {}
    unit = attrs.get("unit_of_measurement")
    if role == "ignitionstatus":
        return {"on": state == "ON", "sample": timestamp(attrs.get("updateTime"))} if state in ("ON", "OFF") else {}
    if role == "odometer" and unit == "km":
        return {"km": number(state, high=1e7), "sample": timestamp(attrs.get("updateTime"))}
    if role == "elveh":
        return {"soc": number(attrs.get("batteryCharge")), "actual": number(attrs.get("batteryActualCharge")),
                "remaining": number(attrs.get("batteryEnergyRemaining"), high=500)}
    if role == "elvehcharging":
        safe = (state == attrs.get("chargingStatus") == "NOT_READY" and attrs.get("plugStatus") == "DISCONNECTED"
                and number(attrs.get("chargingkW")) == 0)
        return {"safe": safe, "charging": attrs.get("chargingStatus") == "IN_PROGRESS",
                "battery": number(attrs.get("batteryTemperature"), -50, 80)}
    if role == "outsidetemp" and unit == "°C":
        return {"air": number(state, -50, 60)}
    if role == "elvehplug":
        return {"safe": state == "DISCONNECTED"}
    if role == "connected":
        return {"safe": str(state).lower() in ("off", "false", "disconnected")}
    if role == "counter" and unit in ("Wh", "kWh"):
        value = number(state, high=1e12)
        if value is not None:
            return {"total": value / 1000 if unit == "Wh" else value}
    return {}


def features(km: float, air: float) -> np.ndarray:
    cold, hot = max(15 - air, 0) / 10, max(air - 23, 0) / 10
    return np.array([km / 100, cold * km / 100, hot * km / 100, 1, cold, hot])


def estimates(stats: Record, fixed: float, air: float | None) -> Record:
    """Freeze rates and start costs so the same forecast can be evaluated at actual km."""
    personal = (stats.get("weighted_kwh", 0) * 100 + fixed * 100) / (stats.get("weighted_km", 0) + 100)
    result = {"fixed": [fixed, 0.0], "personal": [personal, 0.0], "weather": [fixed, 0.0]}
    if air is None or "matrix" not in stats or not stats["min_air"] <= air <= stats["max_air"]:
        return result
    # Fit total kWh jointly. A fixed-rate prior and stronger start penalty limit drift on short samples.
    penalty = np.diag([0.25, 1, 1, 16, 16, 16])
    prior = np.array([fixed, 0, 0, 0, 0, 0])
    fit = np.linalg.solve(stats["matrix"] + penalty, stats["rhs"] + penalty @ prior)
    terms = features(100, air) * fit
    rate, start = float(sum(terms[:3])), float(sum(terms[3:]))
    if 0 < rate <= 80 and math.isfinite(start):
        result["weather"] = [rate, max(0.0, start)]
    return result


def score(stats: Record, group: str, models: Record, km: float, observed: float) -> None:
    scores = stats.setdefault("errors", {}).setdefault(group, {"count": 0})
    scores["count"] += 1
    for name, (rate, start) in models.items():
        error = km * rate / 100 + start - observed
        row = scores.setdefault(name, {"absolute": 0.0, "bias": 0.0, "worst_shortfall": 0.0})
        row["absolute"] += abs(error)
        row["bias"] += error
        row["worst_shortfall"] = max(row["worst_shortfall"], -error)


def add(bucket: Record, **values: float) -> None:
    for key, value in values.items():
        bucket[key] = bucket.get(key, 0) + value


class Consumption:
    def __init__(self, state: Record, capacity: float, fixed: float) -> None:
        if not math.isfinite(capacity) or capacity <= 0:
            raise ValueError("Invalid EV learning capacity")
        self.state = state
        self.capacity = capacity
        self.fixed = fixed
        self.stats = state.setdefault("stats", {})
        self.cache = state.setdefault("cache", {})
        self.pending: list[Record] = state.setdefault("pending", [])
        self.recalibrated = bool(self.stats.get("journeys")) and state.get("capacity_kwh") != capacity
        if self.recalibrated:
            self.recalibrate()
        state["capacity_kwh"] = capacity

        # Through 6.1.14 even a matching applied capacity could hide mixed scores.
        self.new_comparison = state.get("evaluation_capacity_kwh") != capacity and bool(
            self.stats.get("journeys") or self.pending or state.get("drive")
        )
        if self.new_comparison:
            self.start_comparison()
        state["evaluation_capacity_kwh"] = capacity

    def start_comparison(self) -> None:
        """Keep old aggregate evidence separate from scores at the current capacity."""
        fields = ("errors", "distance_error", "temperature_error", "weather_pairs")
        previous = {key: self.stats.pop(key) for key in fields if key in self.stats}
        if previous:
            previous["capacity_kwh"] = self.state.get("evaluation_capacity_kwh")
            self.state.setdefault("score_history", []).append(previous)
        self.pending.clear()
        if drive := self.state.get("drive"):
            drive["match"] = None

    def recalibrate(self) -> None:
        """Rebuild energy from displayed percentage points without replaying or rescoring drives."""
        stats = self.stats
        loss = stats["signals"]["driving"]["soc"]
        if "capacity_kwh" not in self.state:
            # 6.1.10–12 retained only kWh for the weighted sums. The pooled conversion is
            # exact for one historical capacity, approximate if settings varied between drives.
            if loss <= 0 or stats["kwh"] <= 0:
                raise ValueError("Missing EV learning conversion basis")
            points_per_kwh = loss / stats["kwh"]
            stats["weighted_soc"] = stats["weighted_kwh"] * points_per_kwh
            if "rhs" in stats:
                stats["soc_rhs"] = [value * points_per_kwh for value in stats["rhs"]]
            stats["legacy_fit"] = stats["journeys"] > 1

        stats["kwh"] = loss * self.capacity / 100
        for bucket in stats["bands"].values():
            bucket["kwh"] = bucket["soc"] * self.capacity / 100
        self.update_model_energy()

    def update_model_energy(self) -> None:
        stats = self.stats
        stats["weighted_kwh"] = stats["weighted_soc"] * self.capacity / 100
        if "soc_rhs" in stats:
            stats["rhs"] = [value * self.capacity / 100 for value in stats["soc_rhs"]]

    def predict(self, now: float, departures: list[tuple[float, float, float | None]]) -> None:
        # A cancelled or revised projection before departure must not survive as a stale match.
        self.pending[:] = [p for p in self.pending if now - p["made"] < 2 * DAY and (
            p["at"] <= now or [km for at, km, _ in departures if p["at"] == at] == [p["km"]])]
        for at, km, air in departures:
            if 0 < at - now <= 1800 and km > 0 and not any(p["at"] == at for p in self.pending):
                if sum(t == at for t, _, _ in departures) == 1:
                    self.pending.append({"at": at, "made": now, "km": km, "air": air,
                                         "models": estimates(self.stats, self.fixed, air)})

    def exclude(self, reason: str) -> None:
        reasons = self.stats.setdefault("excluded", {})
        reasons[reason] = reasons.get(reason, 0) + 1

    def observe(self, at: float, changes: Record) -> None:
        previous = self.cache.get("odometer", {}).get("km")
        prior_on = self.cache.get("ignitionstatus", {}).get("on")
        prior_energy = self.cache.get("elveh", {})
        self.cache.update(changes)
        ignition = self.cache.get("ignitionstatus", {})
        on, sample = ignition.get("on"), ignition.get("sample")
        odometer = self.cache.get("odometer", {})
        km, measured = odometer.get("km"), odometer.get("sample")
        charge = self.cache.get("elvehcharging", {})
        power = self.cache.get("elveh", {})
        soc = power.get("soc")
        counter = self.cache.get("counter", {}).get("total")
        unsafe = any(key in self.cache and not self.cache[key].get("safe")
                     for key in ("elvehcharging", "elvehplug", "connected"))
        drive = self.state.get("drive")
        if (drive is None and on is False and prior_on is False and km is not None
                and km == previous and "elveh" in changes):
            group = "charging" if charge.get("charging") else "plugged" if unsafe else "parked"
            self.compare_signals(group, prior_energy, power)
        if drive is None and not on:
            return
        if drive is None:
            start = sample if sample is not None else at
            matches = [p for p in self.pending if abs(p["at"] - start) <= MATCH_WINDOW and p["made"] < start]
            for match in matches:
                self.pending.remove(match)
            air = self.cache.get("outsidetemp", {})
            drive = self.state["drive"] = {
                "start": start, "km": km, "power": power, "counter": counter,
                "air": air.get("air") if at - air.get("at", 0) <= 900 else None,
                "battery": charge.get("battery") if at - charge.get("at", 0) <= 300 else None,
                "match": matches[0] if len(matches) == 1 else None,
            }
            if prior_on is not False or previous is None or previous != km:
                drive["reason"] = "Uncertain start"
        if unsafe or counter != drive["counter"]:
            drive.setdefault("reason", "Possible charging")
        if (on is None or km is None or soc is None or sample is None or measured is None
                or "safe" not in charge or ("counter" in self.cache and counter is None)):
            drive.setdefault("reason", "Missing readings")
        elif "ignitionstatus" in changes:
            if (not -5 <= at - sample <= 300 or abs(sample - measured) > 120
                    or at - power["at"] > 300 or at - charge["at"] > 300
                    or ((prior_on != on) and ("elveh" not in changes or "odometer" not in changes))
                    or sample < drive.get("last", sample) or sample - drive.get("last", sample) > 900):
                drive.setdefault("reason", "Timing gap")
            drive["last"] = sample
        if km is not None and previous is not None and km < previous:
            drive.setdefault("reason", "Odometer reset")
        if (soc is not None and prior_energy.get("soc") is not None and soc > prior_energy["soc"] + 1
                and prior_on):
            drive.setdefault("reason", "Battery increase")
        if on is False or at - drive["start"] > DAY:
            self.state.pop("drive")
            if "reason" in drive:
                self.exclude(drive["reason"])
            elif on is False:
                self.finish(drive, sample - drive["start"], km - drive["km"], power)
            else:
                self.exclude("Timing gap")

    def compare_signals(self, group: str, before: Record, after: Record) -> None:
        bucket = self.stats.setdefault("signals", {}).setdefault(group, {})
        for key in ("soc", "actual", "remaining"):
            if before.get(key) is not None and after.get(key) is not None:
                add(bucket, **{key: before[key] - after[key], key + "_pairs": 1})

    def finish(self, drive: Record, seconds: float, km: float, power: Record) -> None:
        initial = drive["power"]
        loss = initial["soc"] - power["soc"]
        observed = loss * self.capacity / 100
        if km <= 0:
            self.exclude("No movement")
            return
        if seconds <= 0 or km * 3600 > 200 * seconds:
            self.exclude("Implausible speed")
            return
        if loss <= 0 or not 0.03 <= observed / km <= 0.8:
            self.exclude("Uncertain battery loss")
            return
        if any(initial.get(key) is not None and power.get(key) is not None and initial[key] < power[key]
               for key in ("actual", "remaining")):
            self.exclude("Battery increase")
            return
        stats, air = self.stats, drive["air"]
        self.compare_signals("driving", initial, power)
        score(stats, "retrospective", estimates(stats, self.fixed, air), km, observed)
        if match := drive["match"]:
            score(stats, "forecast", match["models"], match["km"], observed)
            score(stats, "actual_distance", match["models"], km, observed)
            add(stats, distance_error=abs(km - match["km"]))
            if air is not None and match["air"] is not None:
                add(stats, temperature_error=abs(air - match["air"]), weather_pairs=1)
        # Only update the fit after all comparisons. Whole km and small SoC changes carry less weight.
        weight = min(1.0, km / 10, loss / 3)
        add(stats, journeys=1, km=km, seconds=seconds, weighted_km=km * weight,
            weighted_soc=loss * weight, lower_confidence=int(weight < 1))
        stats["kwh"] = stats["signals"]["driving"]["soc"] * self.capacity / 100
        if air is not None:
            add(stats, with_air=1)
            stats["min_air"] = min(stats.get("min_air", air), air)
            stats["max_air"] = max(stats.get("max_air", air), air)
            x = features(km, air)
            stats["matrix"] = (stats.get("matrix", 0) + weight * np.outer(x, x)).tolist()
            stats["soc_rhs"] = (stats.get("soc_rhs", 0) + weight * loss * x).tolist()
        self.update_model_energy()
        battery = drive["battery"]

        def band(value: float | None) -> str:
            return "unknown" if value is None else str(math.floor(value / 5) * 5)

        key = f"{band(air)}/{band(battery)}/{'short' if km < 10 else 'medium' if km < 50 else 'long'}"
        bucket = stats.setdefault("bands", {}).setdefault(key, {})
        add(bucket, count=1, km=km, seconds=seconds, soc=loss)
        bucket["kwh"] = bucket["soc"] * self.capacity / 100
        if battery is not None:
            add(bucket, battery=battery)
        if air is not None:
            add(bucket, air=air)
