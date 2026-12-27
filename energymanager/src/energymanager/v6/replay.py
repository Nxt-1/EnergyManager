"""Reconstruct executable physics from request evidence, without model or solver rows."""

from __future__ import annotations

import json
from bisect import bisect_right
from collections import defaultdict
from dataclasses import astuple, dataclass, replace
from datetime import datetime, timedelta
from math import isclose, isfinite
from zoneinfo import ZoneInfo

from ..appliance_plan import CycleCurve
from ..domain import Capabilities, Goal, Interval, instant
from ..ev_power import exposure_kw
from ..ev_timing import ExecutionTimeline
from ..execution import transition_trace
from ..forecasts import apply_requirements
from .request import QUARTER, Event, Request, quarter


@dataclass(frozen=True, slots=True)
class Command:
    identity: str
    at: datetime
    phases: int
    amps: int


@dataclass(frozen=True, slots=True)
class Dispatch:
    start: datetime
    end: datetime
    ev_kw: float
    import_kw: float
    export_kw: float = 0.0
    ac_in: float = 0.0
    ac_out: float = 0.0
    dc_store: float = 0.0
    dc_invert: float = 0.0
    charge: float = 0.0
    discharge: float = 0.0
    unused_ac: float = 0.0
    unused_dc: float = 0.0


@dataclass(frozen=True, slots=True)
class Candidate:
    original: str
    effective: str
    commands: tuple[Command, ...]
    starts: tuple[tuple[str, datetime], ...]
    dispatch: tuple[Dispatch, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "commands", tuple(replace(c, at=instant(c.at)) for c in self.commands))
        object.__setattr__(self, "starts", tuple((key, instant(at)) for key, at in self.starts))
        object.__setattr__(
            self,
            "dispatch",
            tuple(replace(d, start=instant(d.start), end=instant(d.end)) for d in self.dispatch),
        )


@dataclass(frozen=True, slots=True)
class Checkpoint:
    identity: str
    at: datetime
    target: float
    before: float | None
    withdrawal: float
    requires_external: bool


@dataclass(frozen=True, slots=True)
class Segment:
    start: datetime
    end: datetime
    dispatch_index: int
    ev_kw: float
    appliance_kw: float
    ev_end_before_drive: float | None
    ess_end: float
    meter_effects_kw: tuple[float, float, float, float]
    available: bool


@dataclass(frozen=True, slots=True)
class Replay:
    segments: tuple[Segment, ...]
    events: tuple[Event, ...]
    checkpoints: tuple[Checkpoint, ...]
    imports_kwh: tuple[tuple[datetime, float], ...]
    monthly_kw: tuple[tuple[str, float], ...]
    ev_end: float | None
    ess_end: float


def _waveform(
    request: Request, commands: tuple[Command, ...], events: list[Event]
) -> list[tuple[datetime, datetime, float]]:
    caps = request.caps
    if not commands or instant(commands[0].at) != request.start:
        raise ValueError("Missing opening command")
    targets: dict[datetime, Command] = {}
    execution = json.loads(request.execution_bytes)
    until = instant(execution["commitment_until"])
    seen = set()
    previous = request.start
    for cmd in commands:
        at = instant(cmd.at)
        if not previous <= at < request.end or not cmd.identity or cmd.identity in seen:
            raise ValueError("Invalid command identity or order")
        if (
            type(cmd.phases) is not int
            or type(cmd.amps) is not int
            or (
                (cmd.phases, cmd.amps) != (0, 0)
                and (
                    cmd.phases not in caps.phases
                    or not caps.minimum_current_a <= cmd.amps <= caps.maximum_current_a
                )
            )
        ):
            raise ValueError("Invalid charger target")
        if at < until and cmd.phases != execution["initial_phase"]:
            raise ValueError("Changed committed phase")
        seen.add(cmd.identity)
        events.append(Event(at, "command", cmd.identity))
        targets[at] = cmd
        previous = at

    boundaries = sorted({*targets, request.end, *(v for v in (until,) if request.start < v < request.end)})
    intervals = []
    one: list[float] = []
    three: list[float] = []
    cmd = commands[0]
    for left, right in zip(boundaries, boundaries[1:]):
        cmd = targets.get(left, cmd)
        intervals.append(Interval(left, right, 0.0, 0.0, 0.0))
        one.append(cmd.amps if cmd.phases == 1 else 0)
        three.append(cmd.amps if cmd.phases == 3 else 0)
    timeline = ExecutionTimeline(caps, request.observation, execution, tuple(intervals))
    contacts: list[tuple[str, datetime]] = []
    trace = transition_trace(timeline, one, three, contacts=contacts)
    events.extend(Event(at, kind, str(i)) for i, (kind, at) in enumerate(contacts))
    result: list[tuple[datetime, datetime, float]] = []
    for group in trace:
        for left, right, power in group:
            if right <= left or left != (result[-1][1] if result else request.start):
                raise ValueError("Invalid executable charger chronology")
            events.append(Event(left, "waveform", str(len(result))))
            result.append((left, right, power))
    if not result or result[-1][1] != request.end:
        raise ValueError("Incomplete charger waveform")
    return result


def _check_power(row: Dispatch, caps: Capabilities) -> None:
    if any(type(x) not in (int, float) or not isfinite(x) or x < 0 for x in astuple(row)[2:]):
        raise ValueError("Invalid electrical quantity")
    if (row.import_kw and row.export_kw) or (row.ac_in and row.ac_out) or (row.charge and row.discharge):
        raise ValueError("Opposing electrical directions")
    for value, limit in (
        (max(row.import_kw, row.export_kw), caps.grid_connection_kw),
        (row.ac_in, caps.ac_charge_kw),
        (row.ac_out, caps.ac_discharge_kw),
        (row.dc_store, caps.dc_charge_kw),
        (row.charge, caps.battery_charge_kw),
        (row.discharge, caps.battery_discharge_kw),
    ):
        if value > limit:
            raise ValueError("Instantaneous device or connection limit")
    reserve = exposure_kw(caps, row.ev_kw) - row.ev_kw
    if row.import_kw - row.export_kw + reserve > caps.grid_connection_kw + 1e-9:
        raise ValueError("Insufficient connection capacity for rated EV power")
    _equal(row.ac_out, (row.dc_invert + row.discharge) * caps.ac_discharge_efficiency, "converter")
    _equal(row.charge, row.ac_in * caps.ac_charge_efficiency + row.dc_store * caps.dc_efficiency, "charge")


def _equal(left: float, right: float, field: str) -> None:
    if not isclose(left, right, rel_tol=0.0, abs_tol=1e-9):
        raise ValueError(f"{field} imbalance")


def _placements(
    request: Request, candidate: Candidate, events: list[Event]
) -> list[tuple[datetime, CycleCurve, float]]:
    starts = dict(candidate.starts)
    if len(starts) != len(candidate.starts) or set(starts) != {a.identity for a in request.appliances}:
        raise ValueError("Incomplete or duplicate appliance placement")
    profiles = []
    for a in request.appliances:
        at = instant(starts[a.identity])
        if at not in a.starts(request.start, request.end, request.hold, request.opportunities):
            raise ValueError("Ineligible appliance start")
        curve = a.curve()
        profiles.append((at, curve, a.standby_w))
        for i, offset in enumerate(curve.times):
            edge = at + timedelta(seconds=offset)
            if request.start <= edge <= request.end:
                events.append(Event(edge, "profile", f"{a.identity}/{i}"))
    return profiles


def _contacts(request: Request, candidate: Candidate, events: list[Event]) -> list[datetime]:
    cursor = request.start
    points = {cursor, request.end}
    for row in candidate.dispatch:
        if instant(row.start) != cursor or instant(row.end) <= cursor or instant(row.end) > request.end:
            raise ValueError("Invalid dispatch coverage")
        _check_power(row, request.caps)
        cursor = instant(row.end)
        points.add(cursor)
    if cursor != request.end:
        raise ValueError("Missing dispatch tail")
    for source in request.series:
        for i, p in enumerate(source.periods):
            if request.start <= instant(p.start) < request.end:
                events.append(Event(instant(p.start), source.kind, str(i)))
    zone = ZoneInfo(request.policy.timezone)
    cursor = quarter(request.start, zone)
    while cursor <= request.end:
        if cursor >= request.start:
            events.append(Event(cursor, "quarter", cursor.astimezone(zone).isoformat()))
        cursor += QUARTER
    points.update(e.at for e in events)
    if len({(e.kind, e.identity) for e in events}) != len(events):
        raise ValueError("Duplicate event identity")
    return sorted(points)


def _event_order(event: Event) -> tuple[datetime, int]:
    # Preserve arrival order within each stage, including coincident targets.
    if event.kind in {
        "stop_confirmed",
        "selector_ready",
        "current_readback",
        "six_amp_ready",
        "delivery_ready",
        "permission_confirmed",
        "routine_off_ready",
    }:
        return event.at, 0
    if event.kind == "target":
        return event.at, 1
    if event.kind == "command":
        return event.at, 3
    if event.kind in {"select", "start", "off", "waveform"}:
        return event.at, 4
    return event.at, 2


def replay(original: Request, effective: Request, candidate: Candidate) -> Replay:
    """Check physical evidence only. Service outcomes and import totals carry no admission authority."""
    original.validate()
    if original.previous_digest or original.purpose != "original" or original.changes:
        raise ValueError("Expected original evidence")
    if (
        effective.canonical != original.canonical
        and original.derive(effective.purpose, effective.series).canonical != effective.canonical
    ):
        raise ValueError("Effective evidence mismatch")
    if candidate.original != original.digest or candidate.effective != effective.digest:
        raise ValueError("Candidate belongs to another request")
    events = list(effective.events)
    wave = _waveform(effective, candidate.commands, events)
    profiles = _placements(effective, candidate, events)
    points = _contacts(effective, candidate, events)
    obs, caps, policy = effective.observation, effective.caps, effective.policy
    zone = ZoneInfo(policy.timezone)
    execution = json.loads(effective.execution_bytes)
    context = json.loads(effective.context_bytes)
    goals: dict[datetime, list[Goal]] = defaultdict(list)
    for goal in effective.goals:
        if effective.start < instant(goal.deadline) <= effective.end:
            goals[instant(goal.deadline)].append(goal)
    # Immutable targets persist across subdivisions. Retain the requested phase
    # separately from the AC waveform to check fixed command commitments.
    commands = candidate.commands
    command_times = tuple(c.at for c in commands)
    rows = candidate.dispatch
    native = {s.kind: tuple(instant(p.start) for p in s.periods) for s in effective.series}
    intervals = []
    for left, right in zip(points, points[1:]):
        values = {s.kind: s.periods[bisect_right(native[s.kind], left) - 1].value for s in effective.series}
        intervals.append(Interval(left, right, values["house"], values["pv_ac"], values["pv_dc"]))
    availability = apply_requirements(tuple(intervals), effective.goals, obs, caps, policy)
    # A later return cannot end a different overlapping or open-ended absence.
    trips = [g for g in effective.goals if g.kind == "trip" and not (g.deadline < obs.at and obs.connected)]
    imports: dict[datetime, float] = defaultdict(float)
    imports[quarter(effective.start, zone)] = obs.quarter_import_kwh
    ev = obs.ev_kwh if obs.ev_state_known else None
    ess = obs.ess_kwh
    checkpoints = []
    segments = []
    wi = di = ci = 0
    for interval in availability:
        left, right = interval.start, interval.end
        while instant(rows[di].end) <= left:
            di += 1
        while wave[wi][1] <= left:
            wi += 1
        while effective.connection and effective.connection[ci].end <= left:
            ci += 1
        row = rows[di]
        ev_kw = wave[wi][2]
        _equal(ev_kw, row.ev_kw, "charger")
        active = commands[bisect_right(command_times, left) - 1]
        absent = any(g.deadline <= left and (g.return_at is None or left < g.return_at) for g in trips)
        available = not (
            ev is None
            or absent
            or (bool(effective.connection) and not effective.connection[ci].value)
            or not interval.available
            or not interval.ev_state_known
            or not obs.ev_phase_known
        )
        if active.amps and not available:
            raise ValueError("EV delivery without known eligible stock")
        for commitment in execution["commitments"]:
            if instant(commitment["start"]) <= left < instant(commitment["end"]):
                _equal(ev_kw, commitment["power_kw"], "committed delivery")
                if ev_kw and active.phases != commitment["phases"]:
                    raise ValueError("Incompatible committed phase")
        if (row.unused_ac and not context["curtail_ac"]) or (row.unused_dc and not context["curtail_dc"]):
            raise ValueError("Unsupported PV curtailment")
        if row.unused_ac > interval.pv_ac_kw:
            raise ValueError("AC PV over-allocation")
        _equal(row.dc_store + row.dc_invert + row.unused_dc, interval.pv_dc_kw, "DC PV")
        load = sum(curve.mean_kw(start, left, right, idle) for start, curve, idle in profiles)
        _equal(
            row.import_kw + interval.pv_ac_kw - row.unused_ac + row.ac_out,
            interval.house_kw + load + ev_kw + row.ac_in + row.export_kw,
            "AC",
        )
        if row.discharge and ess <= caps.ess_automatic_kwh:
            raise ValueError("Discharge from reserve")
        ess += interval.hours * (row.charge - row.discharge)
        if ess > caps.ess_capacity_kwh + 1e-9 or row.discharge and ess < caps.ess_automatic_kwh - 1e-9:
            raise ValueError("ESS stock limit")
        if ev is not None:
            ev += interval.hours * ev_kw * caps.ev_efficiency
            if ev > caps.ev_capacity_kwh + 1e-9:
                raise ValueError("EV stock limit")
        imports[quarter(left, zone)] += interval.hours * row.import_kw
        demands = (ev_kw, row.ac_in, load, ev_kw + row.ac_in + load)
        effects = tuple(row.import_kw - max(0.0, row.import_kw - row.export_kw - x) for x in demands)
        segments.append(
            Segment(
                left,
                right,
                di,
                ev_kw,
                load,
                ev,
                ess,
                (effects[0], effects[1], effects[2], effects[3]),
                available,
            )
        )
        withdrawal = 0.0
        external = False
        for goal in goals.get(right, ()):
            drive = goal.withdrawal(policy)
            away = goal.kind == "trip" and (
                drive + policy.arrival_reserve_km * policy.consumption_kwh_per_100km / 100
                > caps.ev_capacity_kwh
            )
            checkpoints.append(Checkpoint(goal.id, right, goal.target(caps, policy), ev, drive, away))
            external |= away
            withdrawal += drive
        if ev is not None:
            ev = None if external or withdrawal > ev else ev - withdrawal
    peak: dict[str, float] = {}
    for q, kwh in imports.items():
        month = q.astimezone(zone).strftime("%Y-%m")
        measured = obs.monthly_peak_kw if month == effective.start.astimezone(zone).strftime("%Y-%m") else 0.0
        peak[month] = max(policy.billing_floor_kw, measured, peak.get(month, 0.0), 4 * kwh)
    return Replay(
        tuple(segments),
        tuple(sorted(events, key=_event_order)),
        tuple(checkpoints),
        tuple(imports.items()),
        tuple(peak.items()),
        ev,
        ess,
    )
