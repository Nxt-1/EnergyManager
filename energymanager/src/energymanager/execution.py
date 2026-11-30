"""Frozen execution trajectory and explicit go-e transition delivery allowances."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any

from .domain import Capabilities, Interval, Snapshot, encode, instant
from .ev_timing import (
    CURRENT_EXECUTION_PROTOCOL, CURRENT_READBACK_SECONDS, CURRENT_STEP_SECONDS, PHASE_STOP_SECONDS,
    PHASE_SWITCH_SECONDS, execution_protocol, initial_ev_phase_clock, observed_ev_phase_clock,
    require_current_execution, response_remaining,
)


def execution_identity(plan: dict[str, Any]) -> str:
    """An ID change alone neither purchases energy nor discards unfinished work."""
    flows = plan["flows"]
    return sha256(encode({"input_digest": plan.get("input_digest"),
        "intervals": plan["intervals"], "goals": plan["goals"],
        "flows": {name: flows[name] for name in
                  ("one", "three", "amps_one", "amps_three", "grid_ev", "pv_ev", "solar_dis_ev", "ev_energy",
                   "induced_grid_ev", "grid_dis_ev") if name in flows},
        "peak_permissions": plan.get("peak_permissions", [])}).encode()).hexdigest()


def dispatch_source(plan: dict[str, Any], at: datetime) -> dict[str, Any]:
    while plan.get("execution_handover") and at < instant(plan["execution_handover"]["until"]):
        plan = plan["execution_handover"]["plan"]
    return plan


def requested_mode(plan: dict[str, Any], t: int, at: datetime, current_phase: int,
                   capabilities: Capabilities) -> tuple[float, int]:
    """Return the audited V5 command or the legacy phase-preparation shortcut."""
    source = dispatch_source(plan, at)
    if source is not plan:
        position = next((k for k, item in enumerate(source["intervals"])
                         if instant(item["start"]) <= at < instant(item["end"])), None)
        return requested_mode(source, position, at, current_phase, capabilities) if position is not None else (0, current_phase)
    f = plan["flows"]
    phase = 3 if f["three"][t] > .5 else 1 if f["one"][t] > .5 else current_phase
    power = (f["amps_one"][t] + 3 * f["amps_three"][t]) * capabilities.voltage / 1000
    if plan.get("planning_model") != "v5_joint" and power and phase != current_phase:
        following = t + 1
        while following < len(plan["intervals"]) and f["three" if phase == 3 else "one"][following] > .5:
            following += 1
        if (following < len(plan["intervals"])
                and f["three" if current_phase == 3 else "one"][following] > .5
                and (instant(plan["intervals"][following]["start"]) - at).total_seconds()
                    < PHASE_STOP_SECONDS):
            phase = current_phase
            power = min(power, capabilities.maximum_current_a * phase * capabilities.voltage / 1000)
    return power, phase


def task_target(plan: dict[str, Any], at: datetime) -> float | None:
    source = dispatch_source(plan, at)
    f = source["flows"]
    t = next((t for t, item in enumerate(source["intervals"])
              if instant(item["start"]) <= at < instant(item["end"])), None)
    if t is None or "ev_energy" not in f or f["one"][t] + f["three"][t] < .5:
        return None
    while t + 1 < len(source["intervals"]) and (
            f["one"][t + 1] + f["three"][t + 1] > .5 if source.get("execution") else
            sum(f[name][t + 1] for name in ("pv_ev", "grid_ev", "solar_dis_ev")) > 1e-5):
        t += 1
    return float(f["ev_energy"][t + 1])


def running_context(snapshot: Snapshot, plan: dict[str, Any] | None, phase: int,
                    charger: dict[str, Any], ready: datetime) -> dict[str, Any] | None:
    """Freeze the running accepted profile as preference evidence, never new authority."""
    at = snapshot.intervals[0].start
    if not plan or not snapshot.observation.connected or not snapshot.observation.ev_state_known:
        return None
    source = dispatch_source(plan, at)
    if source.get("execution") is not None:
        try:
            require_current_execution(source["execution"])
        except ValueError:
            return None
    target = task_target(source, at)
    if target is None or snapshot.observation.ev_kwh >= target - 1e-6:
        return None
    first = next(t for t, i in enumerate(source["intervals"]) if instant(i["start"]) <= at < instant(i["end"]))
    last = first
    f = source["flows"]
    while last + 1 < len(source["intervals"]) and f["one"][last + 1] + f["three"][last + 1] > .5:
        last += 1
    old_end = instant(source["intervals"][last]["end"])
    goals = [g for g in snapshot.goals if g.deadline >= old_end and g.target(snapshot.capabilities, snapshot.policy) >= target - .02]
    goal = min(goals, key=lambda g: g.deadline) if goals else None
    deadline = min(goal.deadline if goal else old_end, snapshot.intervals[-1].end)
    task_key = sha256(encode({"goal":goal.id if goal else None,"revision":goal.revision if goal else None,
        "deadline":deadline,"target":goal.target(snapshot.capabilities,snapshot.policy) if goal else target}).encode()).hexdigest()
    previous_allowance = plan.get("running_allowance") or source.get("running_allowance") or {}
    if previous_allowance.get("task_key") == task_key:
        spent = previous_allowance["spent_eur"]
    else:
        # Older releases already had this whole-plan envelope but no per-task
        # ledger. Never buy a second allowance when upgrading a running task.
        spent = snapshot.policy.polish_tolerance_eur if "polish_reference_summary" in source else 0.0
    profile: list[dict[str, Any]] = []
    for t, item in enumerate(source["intervals"]):
        left, right = max(at, instant(item["start"])), min(deadline, instant(item["end"]))
        if left < right:
            points = [left] + ([ready] if left < ready < right else []) + [right]
            for begin, end in zip(points, points[1:]):
                profile.append({"start": begin.isoformat(), "end": end.isoformat(),
                                "one": round(f["amps_one"][t]) if begin >= ready else 0,
                                "three": round(f["amps_three"][t]) if begin >= ready else 0})
    # A finish-only endpoint must include the live ramp, even when the accepted
    # profile predates this protocol. Extend only this task's final setting.
    intervals = tuple(Interval(instant(item["start"]), instant(item["end"]), 0., 0., 0.) for item in profile)
    trajectory = replace(snapshot, intervals=intervals,
                         execution={"protocol": CURRENT_EXECUTION_PROTOCOL, "phase_switch_seconds": PHASE_SWITCH_SECONDS,
                                    "initial_phase": phase, "charger": charger, "commitment_until": ready.isoformat()})
    last_one, last_three = round(f["amps_one"][last]), round(f["amps_three"][last])
    one = [0 if instant(item["start"]) < ready else item["one"]
           if instant(item["start"]) < old_end else last_one for item in profile]
    three = [0 if instant(item["start"]) < ready else item["three"]
             if instant(item["start"]) < old_end else last_three for item in profile]
    remaining = (target - snapshot.observation.ev_kwh) / snapshot.capabilities.ev_efficiency * 3600
    finish = None
    for segments in transition_trace(trajectory, one, three):
        for left, right, power in segments:
            area = power * (right - left).total_seconds()
            if power > 1e-8 and remaining <= area + 1e-8:
                finish = left + timedelta(seconds=max(0., remaining) / power)
                break
            remaining -= area
        if finish is not None:
            break
    return {"plan_id":source["id"], "phase":phase, "target_kwh":target,
            "goal_id":goal.id if goal else None, "goal_revision":goal.revision if goal else None,
            "deadline":deadline.isoformat(), "old_end":old_end.isoformat(), "profile":profile,
            "finish_at":finish.isoformat() if finish and at < finish <= deadline else None,
            "allowance":{"task_key":task_key,"spent_eur":spent}}


def freeze_execution(snapshot: Snapshot, plan: dict[str, Any] | None,
                     charger: dict[str, Any], *, decision_boundaries: tuple[datetime, ...] = (),
                     carry_ev_acknowledgements: bool = False, guarded_prefix: bool = False) -> Snapshot:
    """Start at calculation time and freeze only actual charger readiness constraints."""
    execution_protocol(snapshot)  # Unknown explicit formats cannot become current authority.
    start = snapshot.intervals[0].start
    horizon_end = snapshot.intervals[-1].end
    observed_clock = observed_ev_phase_clock(snapshot, charger)
    forecast_phase = int(charger.get("phase", observed_clock.phase))
    _, wait = observed_clock.advance(forecast_phase, 0.)
    delivery_at = start + timedelta(seconds=wait)
    committed = bool(charger.get("phase_committed") or observed_clock.selector
                     or observed_clock.start_issued and observed_clock.delivery_after)
    ready = delivery_at if committed and guarded_prefix else start
    initial_phase = forecast_phase if ready > start else observed_clock.phase
    running = running_context(snapshot, plan, forecast_phase, charger, ready)
    boundaries = {ready, *decision_boundaries}
    if running:
        if running["finish_at"]:
            boundaries.add(instant(running["finish_at"]))
        for item in running["profile"]:
            boundaries.update((instant(item["start"]), instant(item["end"])))
    points = sorted({*(i.start for i in snapshot.intervals), horizon_end,
                     *(at for at in boundaries if start < at < horizon_end)})
    intervals = []
    source = 0
    for left, right in zip(points, points[1:]):
        while snapshot.intervals[source].end <= left:
            source += 1
        original = snapshot.intervals[source]
        intervals.append(replace(original, start=left, end=right,
                                 withdrawal_kwh=original.withdrawal_kwh if left == original.start else 0.0))
    commitments = [{"start": i.start.isoformat(), "end": i.end.isoformat(), "power_kw": 0.0,
                    "phases": initial_phase} for i in intervals if i.start < ready]
    execution = {"protocol": CURRENT_EXECUTION_PROTOCOL, "phase_switch_seconds": PHASE_SWITCH_SECONDS,
                 "initial_phase": initial_phase, "ready_at": delivery_at.isoformat(),
                 "commitment_until": ready.isoformat(), "commitments": commitments,
                 "charger": charger, "running_task": running}
    if carry_ev_acknowledgements:
        execution["carry_ev_acknowledgements"] = True
    return replace(snapshot, intervals=tuple(intervals), hold_until=ready, hold_ev_kw=0.0,
                   hold_phases=initial_phase, hold_plan_id=None, execution=execution)

def wait_events(snapshot: Snapshot, modes: list[int]) -> list[tuple[int, float]]:
    """Use the frozen clock for each requested mode, including partial slots."""
    if snapshot.execution is None:
        return []
    timing = initial_ev_phase_clock(snapshot)
    events = []
    for t, (interval, mode) in enumerate(zip(snapshot.intervals, modes)):
        seconds = (interval.end - interval.start).total_seconds()
        timing, wait = timing.advance(mode, seconds)
        if mode and wait:
            events.append((t, min(seconds, wait)))
    return events


def pending_current_readback(snapshot: Snapshot) -> tuple[datetime | None, int | None]:
    pending = ((snapshot.execution or {}).get("charger") or {}).get("pending") or {}
    if current := pending.get("current"):
        at = snapshot.intervals[0].start
        return at + timedelta(seconds=response_remaining(at, current["requested_at"], CURRENT_READBACK_SECONDS)), int(current["value"])
    return None, None


def delivery_fraction(snapshot: Snapshot, t: int, events: list[tuple[int, float]]) -> float:
    interval = snapshot.intervals[t]
    lost = sum(max(0.0, (min(interval.end, snapshot.intervals[k].start + timedelta(seconds=seconds))
                        - max(interval.start, snapshot.intervals[k].start)).total_seconds())
               for k, seconds in events if k <= t)
    return max(0.0, 1 - lost / (interval.hours * 3600))


def transition_trace(snapshot: Snapshot, one: list[float], three: list[float],
                     stocks: list[float] | None = None) -> list[list[tuple[datetime, datetime, float]]]:
    """Integrate a fixed candidate's coalesced live ramp over the original interval grid.

    Phase/start waits use the shared conservative forecast allowance. Current readback
    is assumed to acknowledge each five-second event; live control still requires it.
    Segments retain the requested task quantity endpoint and calculated power; neither
    is measured energy or a grant of additional command authority.
    """
    c, o = snapshot.capabilities, snapshot.observation
    modes = [3 if b > .5 else 1 if a > .5 else 0 for a, b in zip(one, three)]
    waits = dict(wait_events(snapshot, modes))
    phase = initial_ev_phase_clock(snapshot).phase
    initial = ((snapshot.execution or {}).get("charger") or {}).get("current_a")
    current = int(initial if initial is not None else round(max(0., o.ev_power_kw) * 1000 / (c.voltage * phase)))
    on = o.ev_power_kw >= .1
    charger = (snapshot.execution or {}).get("charger") or {}
    last_down = instant(charger["last_downward_at"]) if charger.get("last_downward_at") else None
    readback_at, pending_current = pending_current_readback(snapshot)
    if on and readback_at and pending_current is not None and pending_current < current:
        last_down = max(last_down or snapshot.intervals[0].start - timedelta(seconds=CURRENT_STEP_SECONDS),
                        readback_at - timedelta(seconds=CURRENT_STEP_SECONDS))
    result = []
    remaining_area: float | None = None
    for t, (interval, mode) in enumerate(zip(snapshot.intervals, modes)):
        segments = []
        if stocks is not None and mode and (t == 0 or not modes[t - 1]):
            end = t + 1
            while end < len(modes) and modes[end]:
                end += 1
            quantity = stocks[end] - stocks[t] + sum(i.withdrawal_kwh for i in snapshot.intervals[t:end])
            remaining_area = max(0., quantity) / c.ev_efficiency * 3600
        target = round(three[t] if mode == 3 else one[t]) if mode else 0
        at = interval.start
        delivery_at = at + timedelta(seconds=waits.get(t, 0.))
        while at < interval.end:
            if not mode or at < delivery_at or remaining_area is not None and remaining_area <= 1e-8:
                on = False
                until = delivery_at if at < delivery_at else interval.end
                segments.append((at, until, 0.0))
                at = until
                continue
            phase = mode
            if readback_at is not None and at >= readback_at:
                if on and pending_current is not None:
                    current = pending_current
                readback_at = None
            if on and readback_at is not None:
                until = min(interval.end, readback_at)
            elif not on:
                # The phase-restart delivery boundary includes verification at 6 A.
                current = target
                until = interval.end
            else:
                if target >= current:
                    current = target
                elif last_down is None or (at - last_down).total_seconds() >= CURRENT_STEP_SECONDS:
                    current -= 1
                    last_down = at
                until = (min(interval.end, last_down + timedelta(seconds=CURRENT_STEP_SECONDS))
                         if current > target and last_down is not None else interval.end)
            on = True
            power = current * phase * c.voltage / 1000
            if remaining_area is not None and power > 0.:
                until = min(until, at + timedelta(seconds=remaining_area / power))
                remaining_area = max(0., remaining_area - power * (until - at).total_seconds())
                if (until - at).total_seconds() <= 1e-6:
                    remaining_area = 0.
                    continue
            segments.append((at, until, power))
            at = until
        result.append(segments)
    return result


def transition_power(snapshot: Snapshot, one: list[float], three: list[float],
                     stocks: list[float] | None = None) -> list[tuple[float, float]]:
    """Average and peak of the fixed candidate's interval-integrated transition template."""
    return [(sum((end - start).total_seconds() * power for start, end, power in segments)
             / (interval.hours * 3600), max((power for _, _, power in segments), default=0.))
            for interval, segments in zip(snapshot.intervals, transition_trace(
                 snapshot, one, three, stocks))]


def delivery_endpoint(snapshot: Snapshot, flows: dict[str, list[float]], index: int, battery_kwh: float) -> datetime:
    """Locate a quantity endpoint inside the actual transition template, including a live ramp."""
    segments = transition_trace(snapshot, flows["amps_one"], flows["amps_three"], flows.get("ev_energy"))[index]
    remaining = max(0., battery_kwh) / snapshot.capabilities.ev_efficiency * 3600
    for start, end, power in segments:
        area = (end - start).total_seconds() * power
        if power > 0 and area >= remaining:
            return start + timedelta(seconds=remaining / power)
        remaining -= area
    return snapshot.intervals[index].end
