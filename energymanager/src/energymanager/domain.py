"""Immutable, unit-explicit contracts shared by planning, control and persistence."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any
from zoneinfo import ZoneInfo

from .ev_power import PUMA_PROFILE, PUMA_VOLTAGE

DEFAULT_ESS_RECOVERY_HYSTERESIS_PP = 2.0


def instant(value: str | datetime) -> datetime:
    result = datetime.fromisoformat(value) if isinstance(value, str) else value
    if result.tzinfo is None:
        raise ValueError("A timezone offset is required")
    return result.astimezone(UTC)


def json_data(value: Any) -> Any:
    if hasattr(value, "__dataclass_fields__"):
        data = asdict(value)
        if isinstance(value, (Snapshot, Capabilities)):
            capabilities = data["capabilities"] if isinstance(value, Snapshot) else data
            for name in ("ess_automatic_soc_percent", "ess_lower_soc_percent", "ess_recovery_hysteresis_pp",
                         "ev_power_profile"):
                if capabilities[name] is None:
                    capabilities.pop(name)  # Retain historical snapshot checksums.
        if isinstance(getattr(value, "caps", None), Capabilities) and value.caps.ev_power_profile is None:
            data["caps"].pop("ev_power_profile")  # Keep pre-calibration request digests.
        if isinstance(getattr(value, "policy", None), Policy) and value.policy.worker_processes == Policy.worker_processes:
            data["policy"].pop("worker_processes")  # Preserve historical snapshot and request checksums.
        if isinstance(value,Snapshot) and value.appliance is None:
            data.pop("appliance",None)  # Preserve legacy snapshot evidence/checksums.
        if isinstance(value, Snapshot) and data["observation"].get("ev_progress") is None:
            data["observation"].pop("ev_progress", None)
        if isinstance(value, Snapshot) and value.execution is None:
            data.pop("execution", None)
        if isinstance(value, Observation) and value.ev_progress is None:
            data.pop("ev_progress", None)
        return json_data(data)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): json_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_data(item) for item in value]
    return value


def encode(value: Any) -> str:
    return json.dumps(json_data(value), sort_keys=True, allow_nan=False, separators=(",", ":"))


@dataclass(frozen=True)
class Capabilities:
    # Defaults are declared synthetic development assumptions, never commissioning facts.
    ev_capacity_kwh: float = 60.0
    ess_capacity_kwh: float = 14.0
    ess_min_kwh: float = 2.8  # Historical snapshot and configuration input.
    ac_charge_kw: float = 2.5
    ac_discharge_kw: float = 2.5
    dc_charge_kw: float = 6.0
    battery_charge_kw: float = 8.0
    battery_discharge_kw: float = 4.0
    ev_efficiency: float = 0.90
    ac_charge_efficiency: float = 0.95
    ac_discharge_efficiency: float = 0.95
    dc_efficiency: float = 0.98
    voltage: float = 230.0
    minimum_current_a: int = 6
    maximum_current_a: int = 16
    phases: tuple[int, ...] = (1, 3)
    phase_dwell_seconds: float = 0.0  # Retired compatibility field; no planner or control constraint.
    grid_connection_kw: float = 17.0
    ess_automatic_soc_percent: float | None = None
    ess_lower_soc_percent: float | None = None
    ess_recovery_hysteresis_pp: float | None = None  # Absent in historical snapshots.
    ev_power_profile: str | None = None  # Recorded by the installation, absent in nominal fixtures and older plans.

    def __post_init__(self) -> None:
        object.__setattr__(self, "phases", tuple(self.phases))
        for name, value in asdict(self).items():
            if name == "ev_power_profile":
                if value is not None and (value != PUMA_PROFILE or self.voltage != PUMA_VOLTAGE):
                    raise ValueError("Invalid EV power calibration")
                continue
            if name != "phases" and value is not None and (not math.isfinite(value) or value < 0):
                raise ValueError(f"Invalid capability {name}")
        for name in ("ev_efficiency", "ac_charge_efficiency", "ac_discharge_efficiency", "dc_efficiency"):
            if not 0 < getattr(self, name) <= 1:
                raise ValueError(f"Invalid efficiency {name}")
        if not 0 <= self.ess_lower_kwh <= self.ess_automatic_kwh < self.ess_capacity_kwh or self.ev_capacity_kwh <= 0:
            raise ValueError("Invalid battery capacity")
        band = self.ess_recovery_hysteresis_pp
        if isinstance(band, bool) or (band is not None and band * self.ess_capacity_kwh / 100 > self.ess_automatic_kwh):
            raise ValueError("ESS recovery hysteresis cannot exceed the automatic minimum")
        if not self.phases or any(p not in (1, 3) for p in self.phases):
            raise ValueError("Supported phase counts are 1 and 3")
        if not 0 < self.minimum_current_a <= self.maximum_current_a:
            raise ValueError("Invalid current range")


    @property
    def ess_automatic_kwh(self) -> float:
        if self.ess_automatic_soc_percent is None:
            return self.ess_min_kwh
        return self.ess_capacity_kwh * self.ess_automatic_soc_percent / 100

    @property
    def ess_lower_kwh(self) -> float:
        if self.ess_lower_soc_percent is None:
            return self.ess_automatic_kwh
        return self.ess_capacity_kwh * self.ess_lower_soc_percent / 100


@dataclass(frozen=True)
class Policy:
    timezone: str = "Europe/Brussels"
    daily_soc_percent: float = 50.0
    daily_time: str = "07:00"
    consumption_kwh_per_100km: float = 18.0
    arrival_reserve_km: float = 30.0
    normal_soc_percent: float = 80.0
    import_eur_kwh: float = 0.30556
    export_eur_kwh: float = 0.03970
    capacity_eur_kw_month: float = 4.36417
    billing_floor_kw: float = 2.5
    automatic_peak_kw: float = 4.0
    ev_value_eur_kwh: float = 0.3395111111
    ess_value_eur_kwh: float = 0.290282
    planning_budget_seconds: float = 60.0
    polish_tolerance_eur: float = 0.02
    completion_margin_minutes: int = 15
    measurement_max_age_seconds: float = 30.0
    forecast_max_age_seconds: float = 7200.0
    control_period_seconds: float = 1.0
    sustained_deviation_seconds: float = 20.0
    control_enabled: bool = False
    worker_processes: int = 4

    def __post_init__(self) -> None:
        ZoneInfo(self.timezone)
        if type(self.worker_processes) is not int or self.worker_processes < 1:
            raise ValueError("Worker processes must be a positive integer")
        if not 0 <= self.normal_soc_percent <= 100 or not 0 <= self.daily_soc_percent <= 100:
            raise ValueError("Invalid SoC policy")
        for name, value in asdict(self).items():
            if isinstance(value, (float, int)) and (not math.isfinite(value) or value < 0):
                raise ValueError(f"Invalid policy {name}")
        if self.export_eur_kwh > self.import_eur_kwh:
            raise ValueError("This fixed-tariff policy requires export price <= import price")


@dataclass(frozen=True)
class Goal:
    id: str
    title: str
    deadline: datetime
    target_soc_percent: float = 50.0
    kind: str = "manual"
    revision: int = 1
    priority: int = 50
    distance_km: float = 0.0
    return_at: datetime | None = None
    earliest: datetime | None = None
    approved_peak_kw: float | None = None
    approval_revision: int = 0
    approval_state: str = "none"
    rejected_peak_kw: float | None = None

    def __post_init__(self) -> None:
        if self.kind not in ("manual", "trip", "daily"):
            raise ValueError("Unknown goal kind")
        if (
            not isinstance(self.priority, int)
            or not 0 <= self.priority <= 1000
            or not isinstance(self.revision, int)
            or self.revision < 1
        ):
            raise ValueError("Invalid goal priority/revision")
        if not self.id or not self.title.strip() or not 0 <= self.target_soc_percent <= 100:
            raise ValueError("Invalid goal identity or target")
        if not math.isfinite(self.distance_km) or self.distance_km < 0:
            raise ValueError("Invalid journey distance")
        if self.return_at is not None and instant(self.return_at) <= instant(self.deadline):
            raise ValueError("Return must follow departure")
        instant(self.deadline)

    def withdrawal(self, policy: Policy) -> float:
        return self.distance_km * policy.consumption_kwh_per_100km / 100 if self.kind == "trip" else 0.0

    def target(self, capabilities: Capabilities, policy: Policy) -> float:
        if self.kind == "trip":
            journey = self.withdrawal(policy)
            reserve = policy.arrival_reserve_km * policy.consumption_kwh_per_100km / 100
            return min(capabilities.ev_capacity_kwh, journey + reserve)
        return self.target_soc_percent / 100 * capabilities.ev_capacity_kwh

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> Goal:
        data = dict(value)
        for name in ("deadline", "return_at", "earliest"):
            if data.get(name):
                data[name] = instant(data[name])
        return cls(**data)


@dataclass(frozen=True)
class Observation:
    at: datetime
    ev_kwh: float
    ess_kwh: float
    connected: bool
    house_kw: float
    pv_ac_kw: float
    pv_dc_kw: float
    ev_power_kw: float = 0.0  # Signed meter reading, including brief negative values at startup.
    ess_power_kw: float = 0.0  # Positive supplies the AC bus.
    quarter_import_kwh: float = 0.0
    monthly_peak_kw: float = 2.5
    ev_phases: int = 1
    quality: str = "measured"
    ess_grid_kwh: float = 0.0
    ev_state_known: bool = True
    ev_observed_at: datetime | None = None
    ev_phase_known: bool = True
    ev_phase_source: str = "count"
    ev_progress: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        instant(self.at)
        for name, value in asdict(self).items():
            if isinstance(value, (float, int)) and not math.isfinite(value):
                raise ValueError(f"Non-finite observation {name}")
        for name in ("ev_kwh", "ess_kwh", "house_kw", "pv_ac_kw", "pv_dc_kw",
                     "quarter_import_kwh", "monthly_peak_kw", "ess_grid_kwh"):
            value = getattr(self, name)
            if value < 0:
                raise ValueError(f"Invalid negative observation {name}={value:g}")
        if self.ev_phases not in (1, 3) or not isinstance(self.connected, bool):
            raise ValueError("Invalid EV mode/connection observation")


@dataclass(frozen=True)
class Interval:
    start: datetime
    end: datetime
    house_kw: float
    pv_ac_kw: float
    pv_dc_kw: float
    available: bool = True
    withdrawal_kwh: float = 0.0
    ev_state_known: bool = True

    @property
    def hours(self) -> float:
        return (self.end - self.start).total_seconds() / 3600


@dataclass(frozen=True)
class PeakPermission:
    id: str
    forecast_id: str
    deadline: datetime
    peak_kw: float
    state: str = "pending"
    revision: int = 1

    def __post_init__(self) -> None:
        if (
            self.state not in ("pending", "granted", "rejected")
            or not math.isfinite(self.peak_kw)
            or self.peak_kw <= 0
        ):
            raise ValueError("Invalid peak permission")
        instant(self.deadline)

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> PeakPermission:
        return cls(**{**value, "deadline": instant(value["deadline"])})


@dataclass(frozen=True)
class Snapshot:
    id: str
    revision: int
    observation: Observation
    forecast_at: datetime
    forecast_id: str
    intervals: tuple[Interval, ...]
    goals: tuple[Goal, ...]
    capabilities: Capabilities = field(default_factory=Capabilities)
    policy: Policy = field(default_factory=Policy)
    provenance: str = "SYNTHETIC deterministic fixture"
    hold_until: datetime | None = None
    hold_ev_kw: float = 0.0
    hold_phases: int = 1
    hold_plan_id: str | None = None
    peak_permissions: tuple[PeakPermission, ...] = ()
    appliance: dict[str, Any] | None = None
    execution: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if not self.intervals:
            raise ValueError("Empty forecast")
        for index, interval in enumerate(self.intervals):
            if interval.hours <= 0:
                raise ValueError("Planning intervals must have positive duration")
            if index and interval.start != self.intervals[index - 1].end:
                raise ValueError("Forecast must be continuous")
            for value in (interval.house_kw, interval.pv_ac_kw, interval.pv_dc_kw, interval.withdrawal_kwh):
                if not math.isfinite(value) or value < 0:
                    raise ValueError("Invalid forecast value")
        c, o = self.capabilities, self.observation
        if not 0 <= o.ev_kwh <= c.ev_capacity_kwh or not 0 <= o.ess_kwh <= c.ess_capacity_kwh:
            raise ValueError("Measured battery state outside physical bounds")

    @property
    def digest(self) -> str:
        return sha256(encode(self).encode()).hexdigest()

    def checkpoint_index(self, deadline: datetime) -> int:
        return sum(interval.end <= instant(deadline) for interval in self.intervals)

    @property
    def ess_stock_origin_kwh(self) -> float:
        """Use the measured stock as the origin when the battery is below its automatic floor."""
        return min(self.capabilities.ess_automatic_kwh, self.observation.ess_kwh)

    def ev_known_at(self, index: int) -> bool:
        return self.observation.ev_state_known and (index == 0 or self.intervals[index - 1].ev_state_known)

    def metered_ev_ceilings_kwh(self) -> list[float]:
        """Direct EV imports above normal are scoped to outstanding required service."""
        normal = self.capabilities.ev_capacity_kwh * self.policy.normal_soc_percent / 100
        grants = [(goal.earliest, goal.deadline, goal.target(self.capabilities, self.policy))
                  for goal in self.goals if self.intervals[0].start < goal.deadline <= self.intervals[-1].end
                  and self.ev_known_at(self.checkpoint_index(goal.deadline))]
        return [max([normal] + [target for earliest, deadline, target in grants
                               if interval.start < deadline and (earliest is None or earliest <= interval.start)])
                for interval in self.intervals]

    def ev_commitment(self, index: int) -> tuple[float, int] | None:
        at = self.intervals[index].start
        if self.execution is not None:
            item = next((item for item in self.execution["commitments"]
                         if instant(item["start"]) <= at < instant(item["end"])), None)
            return (item["power_kw"], item["phases"]) if item else None
        if self.hold_until and at < self.hold_until:
            return self.hold_ev_kw, self.hold_phases
        return None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Snapshot:
        observation = dict(data["observation"])
        observation["at"] = instant(observation["at"])
        if observation.get("ev_observed_at"):
            observation["ev_observed_at"] = instant(observation["ev_observed_at"])
        intervals = tuple(
            Interval(**{**i, "start": instant(i["start"]), "end": instant(i["end"])})
            for i in data["intervals"]
        )
        return cls(
            id=data["id"],
            revision=data["revision"],
            observation=Observation(**observation),
            forecast_at=instant(data["forecast_at"]),
            forecast_id=data["forecast_id"],
            intervals=intervals,
            goals=tuple(Goal.from_dict(g) for g in data["goals"]),
            capabilities=Capabilities(**data["capabilities"]),
            policy=Policy(**data["policy"]),
            provenance=data["provenance"],
            hold_until=instant(data["hold_until"]) if data.get("hold_until") else None,
            hold_ev_kw=data.get("hold_ev_kw", 0.0),
            hold_phases=data.get("hold_phases", 1),
            hold_plan_id=data.get("hold_plan_id"),
            peak_permissions=tuple(PeakPermission.from_dict(p) for p in data.get("peak_permissions", [])),
            appliance=data.get("appliance"),
            execution=data.get("execution"),
        )


def time_grid(
    start: datetime, hours: float = 168, boundaries: tuple[datetime, ...] = ()
) -> tuple[datetime, ...]:
    """Use elapsed UTC time; split first/last intervals and exact goal/travel boundaries."""
    start = instant(start)
    end = start + timedelta(hours=hours)
    points = {start, end}
    # A short first window allows safe phase preparation before a newly accepted start.
    if start + timedelta(seconds=15) < end:
        points.add(start + timedelta(seconds=15))
    cursor = datetime.fromtimestamp((int(start.timestamp()) // 300 + 1) * 300, UTC)
    while cursor < end:
        points.add(cursor)
        cursor += timedelta(minutes=5)
    points.update(instant(value) for value in boundaries if start < instant(value) < end)
    return tuple(sorted(points))


def daily_goals(start: datetime, end: datetime, policy: Policy, trips: tuple[Goal, ...]) -> tuple[Goal, ...]:
    zone = ZoneInfo(policy.timezone)
    hour, minute = map(int, policy.daily_time.split(":"))
    day = instant(start).astimezone(zone).date()
    result: list[Goal] = []
    while day <= instant(end).astimezone(zone).date():
        deadline = datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone).astimezone(UTC)
        away = any(
            g.kind == "trip" and g.deadline < deadline and (g.return_at is None or deadline < g.return_at)
            for g in trips
        )
        if start < deadline <= end and not away:
            result.append(
                Goal(
                    f"daily-{day}",
                    "Morning minimum",
                    deadline,
                    policy.daily_soc_percent,
                    "daily",
                    priority=40,
                )
            )
        day += timedelta(days=1)
    return tuple(result)
