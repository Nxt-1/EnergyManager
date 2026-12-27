"""Immutable request evidence and native time support for all V6 routes."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from hashlib import sha256
from math import isfinite
from time import monotonic
from typing import Any
from zoneinfo import ZoneInfo

from ..appliance_plan import CycleCurve
from ..domain import Capabilities, Goal, Observation, Policy, encode, instant, time_grid
from ..ess_reserve import EssReserve
from ..ev_timing import require_current_execution
from ..measurements import QuarterReset, plausible_quarter_import
from ..required_work import work_origin, update_windows
from .delivery import PowerSpan

QUARTER = timedelta(minutes=15)
UNITS = {"house": "kW", "pv_ac": "kW", "pv_dc": "kW", "purchase": "EUR/kWh", "sale": "EUR/kWh"}


def quarter(at: datetime, zone: ZoneInfo) -> datetime:
    local = instant(at).astimezone(zone)
    return instant(local.replace(minute=local.minute // 15 * 15, second=0, microsecond=0))


@dataclass(frozen=True, slots=True)
class Event:
    at: datetime
    kind: str
    identity: str


@dataclass(frozen=True, slots=True)
class Period:
    start: datetime
    end: datetime
    value: float


@dataclass(frozen=True, slots=True)
class Series:
    kind: str
    source: str
    unit: str
    issued: datetime
    revision: str
    periods: tuple[Period, ...]

    def validate(self, start: datetime, end: datetime, policy: Policy) -> None:
        if not self.source or not self.revision or self.unit != UNITS[self.kind] or not self.periods:
            raise ValueError(f"Invalid source or unit for {self.kind}")
        age = (start - instant(self.issued)).total_seconds()
        if age < 0 or self.unit == "kW" and age > policy.forecast_max_age_seconds:
            raise ValueError(f"Invalid issuance for {self.kind}")
        cursor = instant(self.periods[0].start)
        if cursor > start:
            raise ValueError("Missing opening coverage")
        for period in self.periods:
            if type(period.value) not in (int, float):
                raise ValueError("Invalid native value")
            if instant(period.start) != cursor or instant(period.end) <= cursor:
                raise ValueError("Discontinuous native series")
            if not isfinite(period.value) or self.unit == "kW" and period.value < 0:
                raise ValueError("Invalid native value")
            cursor = instant(period.end)
        if cursor < end:
            raise ValueError("Missing closing coverage")


@dataclass(frozen=True, slots=True)
class Reading:
    field: str
    source: str
    epoch: str
    unit: str
    value: float
    sampled: datetime
    received: datetime
    valid_until: datetime
    available: bool = True


@dataclass(frozen=True, slots=True)
class Appliance:
    identity: str
    ready: datetime
    deadline: datetime
    mean_seconds: float
    points: tuple[tuple[float, float], ...]
    standby_w: float
    actual_start: datetime | None = None
    asap: bool = False

    def curve(self) -> CycleCurve:
        return CycleCurve([{"seconds": t, "power_w": w} for t, w in self.points])

    def starts(
        self, opening: datetime, end: datetime, hold: datetime, opportunities: tuple[datetime, ...]
    ) -> tuple[datetime, ...]:
        curve = self.curve()
        if not self.identity or not 0 < self.mean_seconds <= curve.times[-1] or self.standby_w < 0:
            raise ValueError("Invalid reviewed profile")
        edges = [timedelta(seconds=t) for t in curve.times]
        if any(x.total_seconds() != value for x, value in zip(edges, curve.times)):
            raise ValueError("Profile edge cannot be represented on executable clock")
        tail = edges[-1]
        if self.actual_start is not None:
            start = instant(self.actual_start)
            if not start <= opening < start + tail <= end:
                raise ValueError("Inconsistent running profile")
            return (start,)
        earliest = max(opening, instant(self.ready), hold)
        mean = timedelta(seconds=self.mean_seconds)
        choices = sorted({earliest, *(t for t in opportunities if t >= earliest)})
        valid = tuple(
            t for t in choices if t + tail <= end and (self.asap or t + mean <= instant(self.deadline))
        )
        return valid[:1] if self.asap else valid


def envelope(
    goals: tuple[Goal, ...],
    start: datetime,
    end: datetime,
    opening: float,
    caps: Capabilities,
    policy: Policy,
) -> list[tuple[datetime, float]]:
    """Point withdrawals follow all targets at their instant, even at horizon end."""
    need = withdrawn = 0.0
    result = []
    groups: dict[datetime, list[Goal]] = {}
    for goal in goals:
        if start < instant(goal.deadline) <= end:
            groups.setdefault(instant(goal.deadline), []).append(goal)
    for at, group in sorted(groups.items()):
        required = max(g.target(caps, policy) for g in group) + withdrawn - opening
        if required > need:
            need = required
            result.append((at, need))
        for goal in group:
            if goal.kind == "trip":
                drive = goal.withdrawal(policy)
                if (
                    goal.return_at is None
                    or drive + policy.arrival_reserve_km * policy.consumption_kwh_per_100km / 100
                    > caps.ev_capacity_kwh
                ):
                    return result
                withdrawn += drive
    return result


def work_reference(
    observation: Observation,
    previous: dict[str, Any] | None,
    goals: tuple[Goal, ...],
    start: datetime,
    end: datetime,
    caps: Capabilities,
    policy: Policy,
) -> dict[str, Any] | None:
    current = work_origin(observation, start, previous)
    if current is None or not observation.connected or not observation.ev_state_known:
        return current
    if (
        current["earned_kwh"] < 0
        or instant(current["released_at"]) > start
        or not 0 <= current["initial_ev_kwh"] <= caps.ev_capacity_kwh
    ):
        raise ValueError("Invalid measured work origin")
    needs = envelope(goals, start, end, current["initial_ev_kwh"], caps, policy)
    return update_windows(start, current, needs)


class _FrozenBytes:
    # Outside the dataclass fields so canonical encoding, equality and
    # dataclasses.replace never include or copy the memoized representation.
    __slots__ = ("_encoded",)
    _encoded: bytes


@dataclass(frozen=True, slots=True)
class Request(_FrozenBytes):
    identity: str
    revision: int
    start: datetime
    started: float
    policy: Policy
    caps: Capabilities
    observation_bytes: str
    execution_bytes: str
    context_bytes: str
    work_bytes: str
    series: tuple[Series, ...]
    readings: tuple[Reading, ...]
    goals: tuple[Goal, ...]
    appliances: tuple[Appliance, ...]
    events: tuple[Event, ...]
    opportunities: tuple[datetime, ...]
    hold: datetime
    epoch: str
    measured_ac: tuple[PowerSpan, ...]
    connection: tuple[Period, ...]
    previous_digest: str | None = None
    purpose: str = "original"
    changes: tuple[str, ...] = ()

    @property
    def end(self) -> datetime:
        return self.start + timedelta(hours=168)

    @property
    def deadline(self) -> float:
        return self.started + self.policy.planning_budget_seconds

    @property
    def canonical(self) -> bytes:
        if not hasattr(self, "_encoded"):
            object.__setattr__(self, "_encoded", encode(self).encode())
        return self._encoded

    @property
    def digest(self) -> str:
        return sha256(self.canonical).hexdigest()

    @property
    def observation(self) -> Observation:
        raw = json.loads(self.observation_bytes)
        for key in ("at", "ev_observed_at"):
            if raw.get(key):
                raw[key] = instant(raw[key])
        return Observation(**raw)

    @classmethod
    def capture(
        cls,
        *,
        identity: str,
        revision: int,
        start: datetime,
        started: float,
        policy: Policy,
        caps: Capabilities,
        observation: Observation,
        execution: dict[str, Any],
        epoch: str,
        readings: tuple[Reading, ...],
        series: tuple[Series, ...],
        goals: tuple[Goal, ...],
        appliances: tuple[Appliance, ...],
        context: dict[str, Any],
        reserve: EssReserve,
        previous_work: dict[str, Any] | None = None,
        hold: datetime | None = None,
        original_starts: tuple[datetime, ...] = (),
        events: tuple[Event, ...] = (),
        measured_ac: tuple[PowerSpan, ...] = (),
        connection: tuple[Period, ...] = (),
    ) -> Request:
        opening = instant(start)
        end = opening + timedelta(hours=168)
        release = max(opening, instant(hold or opening))
        require_current_execution(execution)
        # Domain comparisons and transport use UTC, including ambiguous local folds.
        goals = tuple(
            replace(
                g,
                deadline=instant(g.deadline),
                return_at=instant(g.return_at) if g.return_at else None,
                earliest=instant(g.earliest) if g.earliest else None,
            )
            for g in goals
        )
        readings = tuple(
            replace(
                r,
                sampled=instant(r.sampled),
                received=instant(r.received),
                valid_until=instant(r.valid_until),
            )
            for r in readings
        )
        series = tuple(
            replace(
                s,
                issued=instant(s.issued),
                periods=tuple(replace(p, start=instant(p.start), end=instant(p.end)) for p in s.periods),
            )
            for s in series
        )
        progress = observation.ev_progress or {}
        credit = progress.get("credited_kwh")
        if credit is not None and (
            type(credit) not in (int, float)
            or not isfinite(credit)
            or credit < 0
            or credit > 0
            and not progress.get("entity_id")
        ):
            raise ValueError("Invalid measured EV credit")
        work = work_reference(observation, previous_work, goals, opening, end, caps, policy)
        recovery = reserve.snapshot(opening, observation.ess_kwh, caps.ess_automatic_kwh)
        measured_ac = tuple(replace(x, start=instant(x.start), end=instant(x.end)) for x in measured_ac)
        connection = tuple(replace(x, start=instant(x.start), end=instant(x.end)) for x in connection)
        points = list(events)
        for i, period in enumerate(connection):
            points.append(Event(period.start, "connection", str(i)))
        for goal in goals:
            for kind, at in (
                ("target", goal.deadline),
                ("return", goal.return_at),
                ("eligible", goal.earliest),
            ):
                if at:
                    points.append(Event(instant(at), kind, goal.id))
        for index, tranche in enumerate((work or {}).get("tranches", ())):
            for key in ("released_at", "reference_deadline"):
                points.append(Event(instant(tranche[key]), key, str(index)))
        if recovery:
            points.append(Event(instant(recovery["solar_wait_until"]), "reserve", "solar"))
        points.append(Event(release, "hold", "release"))
        for key in ("commitment_until", "ready_at"):
            if execution.get(key):
                points.append(Event(instant(execution[key]), "execution", key))
        for i, item in enumerate(execution["commitments"]):
            for key in ("start", "end"):
                points.append(Event(instant(item[key]), "commitment", f"{i}/{key}"))
        for cycle in appliances:
            points.extend(
                (
                    Event(instant(cycle.ready), "ready", cycle.identity),
                    Event(instant(cycle.deadline), "finish", cycle.identity),
                )
            )
        for grant in context["permissions"]:
            points.append(Event(instant(grant["expiry"]), "expiry", grant["id"]))
        points = [replace(p, at=instant(p.at)) for p in points if opening <= instant(p.at) <= end]
        cuts = tuple(instant(t) for t in original_starts) + tuple(
            p.at
            for p in points
            if p.kind
            in {
                "target",
                "return",
                "eligible",
                "released_at",
                "reference_deadline",
                "execution",
                "commitment",
            }
        )
        opportunities = time_grid(opening, boundaries=cuts)[:-1]
        cycles = tuple(
            replace(
                a,
                ready=instant(a.ready),
                deadline=instant(a.deadline),
                actual_start=instant(a.actual_start) if a.actual_start else None,
                points=tuple((t, w) for t, w in a.points),
            )
            for a in appliances
        )
        frozen = cls(
            identity,
            revision,
            opening,
            started,
            policy,
            caps,
            encode(observation),
            encode(execution),
            encode(dict(context, recovery=recovery)),
            encode(work),
            series,
            readings,
            goals,
            cycles,
            tuple(points),
            opportunities,
            release,
            epoch,
            measured_ac,
            connection,
        )
        frozen.validate()
        return frozen

    def validate(self) -> None:
        if (
            type(self.revision) is not int
            or not self.identity
            or not self.epoch
            or self.revision < 1
            or not 1 <= self.policy.planning_budget_seconds <= 600
        ):
            raise ValueError("Invalid calculation identity or budget")
        if not isfinite(self.started) or self.started > monotonic():
            raise ValueError("Invalid request clock")
        obs, caps = self.observation, self.caps
        if not 0 <= (self.start - instant(obs.at)).total_seconds() <= self.policy.measurement_max_age_seconds:
            raise ValueError("Invalid observation time")
        if obs.ess_kwh > caps.ess_capacity_kwh or obs.ev_state_known and obs.ev_kwh > caps.ev_capacity_kwh:
            raise ValueError("Invalid opening stock")
        execution = json.loads(self.execution_bytes)
        require_current_execution(execution)
        charger = execution["charger"]
        if (
            execution["initial_phase"] not in caps.phases
            or caps.voltage <= 0
            or charger.get("acknowledged_phase", charger.get("phase", obs.ev_phases)) not in caps.phases
        ):
            raise ValueError("Incompatible phase evidence")
        if any(c not in (1, 3) or type(c) is not int for c in caps.phases):
            raise ValueError("Invalid phase capability")
        if any(type(x) is not int for x in (caps.minimum_current_a, caps.maximum_current_a)):
            raise ValueError("Invalid charger capability")
        if charger.get("current_a") is not None and (
            type(charger["current_a"]) is not int or not 0 <= charger["current_a"] <= caps.maximum_current_a
        ):
            raise ValueError("Invalid acknowledged current")
        if not self.start <= instant(execution["commitment_until"]) <= self.end:
            raise ValueError("Invalid execution release")
        for key in ("stopped_since", "allowed_since", "last_downward_at", "selector_requested_at", "start_requested_at",
                    "read_at", "device_at"):
            if charger.get(key) and instant(charger[key]) > self.start:
                raise ValueError("Future charger evidence")
        if "connection_epoch" in charger:
            if type(charger["connection_epoch"]) is not int or charger["connection_epoch"] < 0:
                raise ValueError("Invalid charger epoch")
            if charger.get("stopped_since") or charger.get("allowed_since"):
                if any(not charger.get(k) or (self.start - instant(charger[k])).total_seconds()
                       > self.policy.measurement_max_age_seconds for k in ("read_at", "device_at")):
                    raise ValueError("Stale charger evidence")
            if charger.get("stopped_since") and (
                charger.get("allowed") is not False or charger.get("force") != 1
                or not charger.get("stopped") or (charger.get("pending") or {}).get("force")
                or abs(self.observation.ev_power_kw) >= .1
            ):
                raise ValueError("Inconsistent stopped evidence")
        if charger.get("allowed_since") and (
            charger.get("allowed") is not True or charger.get("force") != 2
            or charger.get("stopped_since") or (charger.get("pending") or {}).get("force")
            or charger.get("start_requested_at") and instant(charger["allowed_since"]) < instant(charger["start_requested_at"])
        ):
            raise ValueError("Inconsistent charger permission evidence")
        for key, pending in (charger.get("pending") or {}).items():
            if not pending:
                continue
            if key not in ("force", "phase", "current") or type(pending.get("value")) is not int:
                raise ValueError("Invalid pending setting")
            if instant(pending["requested_at"]) > self.start:
                raise ValueError("Future charger operation")
            if key == "current" and not caps.minimum_current_a <= pending["value"] <= caps.maximum_current_a:
                raise ValueError("Invalid pending current")
            if key in ("phase", "force") and pending["value"] not in (1, 2):
                raise ValueError("Invalid pending operation")
        if len(self.series) != len(UNITS) or {s.kind for s in self.series} != UNITS.keys():
            raise ValueError("Incomplete or duplicate forecast/rate coverage")
        for s in self.series:
            s.validate(self.start, self.end, self.policy)
        context = json.loads(self.context_bytes)
        # Historical one-goal overrides must never become uncapped automatic work.
        if context.get("manual") or ((obs.ev_progress or {}).get("manual") or {}).get("enabled"):
            raise ValueError("Manual SoC is no longer supported")
        if "headroom_kwh" in context:
            zone = ZoneInfo(self.policy.timezone)
            for stamp, amount in context["headroom_kwh"].items():
                boundary = instant(stamp)
                if (boundary != quarter(boundary, zone) or not quarter(self.start, zone) <= boundary < self.end
                        or type(amount) not in (int, float) or not isfinite(amount) or amount < 0):
                    raise ValueError("Invalid forecast uncertainty quarter")
        for key in ("curtail_ac", "curtail_dc"):
            if type(context.get(key)) is not bool:
                raise ValueError("Unknown curtailment capability")
        if any(not self.start <= e.at <= self.end or not e.kind or not e.identity for e in self.events):
            raise ValueError("Unmapped event")
        if (
            any(not self.start <= at < self.end for at in self.opportunities)
            or tuple(sorted(set(self.opportunities))) != self.opportunities
            or not set(time_grid(self.start)[:-1]).issubset(self.opportunities)
        ):
            raise ValueError("Invalid start domain")
        if any(type(r.value) not in (int, float) or not isfinite(r.value) for r in self.readings):
            raise ValueError("Invalid measured quantity")
        for item in execution["commitments"]:
            if (
                not self.start <= instant(item["start"]) < instant(item["end"]) <= self.end
                or item["power_kw"] < 0
                or item["phases"] not in caps.phases
            ):
                raise ValueError("Invalid execution commitment")
        fields = {"quarter_import_kwh": "kWh", "monthly_peak_kw": "kW", "ess_kwh": "kWh", "ev_power_kw": "kW"}
        if obs.ev_state_known:
            fields["ev_kwh"] = "kWh"
        if len(self.readings) != len(fields) or {r.field for r in self.readings} != fields.keys():
            raise ValueError("Missing or repeated observation evidence")
        for r in self.readings:
            if (
                r.available is not True
                or not r.source
                or r.source != context["sources"].get(r.field)
                or r.unit != fields[r.field]
                or r.epoch != self.epoch
                or r.value != getattr(obs, r.field)
                or not instant(r.sampled) <= instant(r.received) <= self.start <= instant(r.valid_until)
            ):
                raise ValueError(f"Invalid observation evidence for {r.field}")
            if r.field == "quarter_import_kwh" and r.value:
                evidence = execution.get("capture", {}).get("quarter_reset")
                reset = QuarterReset.from_capture(evidence) if evidence is not None else None
                if not plausible_quarter_import(
                    quarter(self.start, ZoneInfo(self.policy.timezone)), instant(r.sampled), r.value,
                    caps.grid_connection_kw, self.policy.measurement_max_age_seconds, reset
                ):
                    raise ValueError("Implausible quarter prefix")
        indexed = {(e.kind, e.identity): e.at for e in self.events}
        cursor = self.start
        for i, period in enumerate(self.connection):
            if (
                period.start != cursor
                or period.end <= cursor
                or period.value not in (0, 1)
                or indexed.get(("connection", str(i))) != cursor
            ):
                raise ValueError("Invalid connection coverage")
            cursor = period.end
        if self.connection and cursor != self.end:
            raise ValueError("Missing connection tail")
        if any(s.end > self.start for s in self.measured_ac) or any(
            a.end > b.start for a, b in zip(self.measured_ac, self.measured_ac[1:])
        ):
            raise ValueError("Overlapping or future AC measurement")

        for goal in self.goals:
            for kind, at in (
                ("target", goal.deadline),
                ("return", goal.return_at),
                ("eligible", goal.earliest),
            ):
                if at and self.start <= at <= self.end and indexed.get((kind, goal.id)) != at:
                    raise ValueError("Missing or altered goal mapping")
        for items in (
            [g.id for g in self.goals],
            [a.identity for a in self.appliances],
            [(e.kind, e.identity) for e in self.events],
        ):
            if len(items) != len(set(items)):
                raise ValueError("Duplicate event or obligation")
        mandatory = [(self.hold, "hold", "release")]
        for key in ("commitment_until", "ready_at"):
            if execution.get(key):
                mandatory.append((instant(execution[key]), "execution", key))
        for index, tranche in enumerate((json.loads(self.work_bytes) or {}).get("tranches", ())):
            for key in ("released_at", "reference_deadline"):
                mandatory.append((instant(tranche[key]), key, str(index)))
        for cycle in self.appliances:
            mandatory.extend(
                [(cycle.ready, "ready", cycle.identity), (cycle.deadline, "finish", cycle.identity)]
            )
        for grant in context["permissions"]:
            mandatory.append((instant(grant["expiry"]), "expiry", grant["id"]))
        if context["recovery"]:
            mandatory.append((instant(context["recovery"]["solar_wait_until"]), "reserve", "solar"))
        for i, item in enumerate(execution["commitments"]):
            for key in ("start", "end"):
                mandatory.append((instant(item[key]), "commitment", f"{i}/{key}"))
        for at, kind, identity in mandatory:
            if self.start <= at <= self.end and indexed.get((kind, identity)) != at:
                raise ValueError("Missing or altered material event")
        for cycle in self.appliances:
            cycle.starts(self.start, self.end, self.hold, self.opportunities)
        # Check canonical spelling as well as finiteness inside the immutable JSON fields.
        for raw in (self.observation_bytes, self.context_bytes, self.execution_bytes, self.work_bytes):
            if encode(json.loads(raw)) != raw:
                raise ValueError("Noncanonical nested evidence")
        self.canonical

    def headroom(self) -> dict[datetime, float]:
        return {instant(t): v for t, v in json.loads(self.context_bytes).get("headroom_kwh", {}).items()}

    def revised_events(self, kind: str, identity: str, at: datetime) -> tuple[Event, ...]:
        """Restore a material deadline when an elapsed obligation re-enters the horizon."""
        key = (kind, identity)
        revised = Event(at, kind, identity)
        if not any((e.kind, e.identity) == key for e in self.events):
            return (*self.events, revised)
        return tuple(revised if (e.kind, e.identity) == key else e for e in self.events)

    def derive(self, purpose: str, series: tuple[Series, ...]) -> Request:
        """Only value corrections are supported here. Keep all original clocks and evidence."""
        if self.previous_digest or not purpose or purpose == "original" or len(series) != len(self.series):
            raise ValueError("Invalid derivation")
        changes = []
        for source, updated in zip(self.series, series):
            if (
                replace(source, periods=updated.periods) != updated
                or len(updated.periods) != len(source.periods)
                or not isinstance(updated.periods, tuple)
            ):
                raise ValueError("Changed source evidence")
            for index, (a, b) in enumerate(zip(source.periods, updated.periods)):
                if a != b:
                    if source.unit != "kW" or replace(a, value=b.value) != b:
                        raise ValueError("Invalid correction")
                    changes.append(f"{source.kind}[{index}] {a.value} -> {b.value}")
        if not changes:
            raise ValueError("Empty correction")
        result = replace(
            self, previous_digest=self.digest, purpose=purpose, series=tuple(series), changes=tuple(changes)
        )
        result.validate()
        return result
