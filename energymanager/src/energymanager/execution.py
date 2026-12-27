"""Frozen execution trajectory and explicit go-e transition delivery allowances."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any

from .domain import Capabilities, Snapshot, encode, instant
from .ev_power import bracket_amps, expected_kw
from .ev_timing import (
    CURRENT_EXECUTION_PROTOCOL, CURRENT_READBACK_SECONDS, CURRENT_STEP_SECONDS, PHASE_SWITCH_SECONDS, execution_protocol, initial_ev_phase_clock, observed_ev_phase_clock,
    ExecutionTimeline, response_remaining,
)


def execution_identity(plan: dict[str, Any]) -> str:
    """An ID change alone neither purchases energy nor discards unfinished work."""
    flows = plan["flows"]
    return sha256(encode({"input_digest": plan.get("input_digest"),
        "intervals": plan["intervals"], "goals": plan["goals"],
        "flows": {name: flows[name] for name in
                  ("one", "three", "amps_one", "amps_three", "ev_kw", "ev_import_kw", "ev_energy") if name in flows},
        "grants": plan.get("grants", [])}).encode()).hexdigest()


def requested_mode(plan: dict[str, Any], t: int, at: datetime, current_phase: int,
                   capabilities: Capabilities) -> tuple[float, int]:
    """Return the command on the independently mapped physical timeline."""
    f = plan["flows"]
    phase = 3 if f["three"][t] > .5 else 1 if f["one"][t] > .5 else current_phase
    power = (f["amps_one"][t] + 3 * f["amps_three"][t]) * capabilities.voltage / 1000
    return power, phase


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
    boundaries = {ready, *decision_boundaries}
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
                 "charger": charger}
    if carry_ev_acknowledgements:
        execution["carry_ev_acknowledgements"] = True
    return replace(snapshot, intervals=tuple(intervals), hold_until=ready, hold_ev_kw=0.0,
                   hold_phases=initial_phase, hold_plan_id=None, execution=execution)

def wait_events(snapshot: Snapshot | ExecutionTimeline, modes: list[int], *,
                currents: list[int] | None = None,
                contacts: list[tuple[str, datetime]] | None = None) -> list[tuple[int, float]]:
    """Use the frozen clock for each requested mode, including partial slots."""
    if snapshot.execution is None:
        return []
    timing = initial_ev_phase_clock(snapshot)
    charger = snapshot.execution.get("charger") or {}
    pending = (charger.get("pending") or {}).get("current") or {}
    setting = pending.get("value", charger.get("current_a"))
    events = []
    for t, (interval, mode) in enumerate(zip(snapshot.intervals, modes)):
        seconds = (interval.end - interval.start).total_seconds()
        relative: list[tuple[str, float]] | None = [] if contacts is not None else None
        if currents and mode and setting and mode == timing.phase and not timing.start_issued and not (
            timing.selector or timing.queued_selector or timing.held_after or charger.get("phase_restart")
        ) and currents[t] != setting:
            # Keep protocol 4's conservative response allowance for a stopped change.
            # Historical snapshots can also carry a pending write from an older controller.
            ready = max(timing.stop_after, timing.current_after) + CURRENT_READBACK_SECONDS
            timing = replace(timing, current_after=ready, target=0, six_amp_ready=False)
            setting = currents[t]
        timing, wait = timing.advance(mode, seconds, contacts=relative)
        if timing.start_issued:
            # Only the entry setting is measured. Forecast current changes
            # during delivery are already represented in transition_trace.
            setting = None
        if contacts is not None and relative:
            contacts.extend((name, interval.start + timedelta(seconds=delay)) for name, delay in relative)
        if mode and wait:
            events.append((t, min(seconds, wait)))
    return events


def pending_current_readback(snapshot: Snapshot | ExecutionTimeline) -> tuple[datetime | None, int | None]:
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


def transition_trace(snapshot: Snapshot | ExecutionTimeline, one: list[float], three: list[float],
                     stocks: list[float] | None = None, *,
                     contacts: list[tuple[str, datetime]] | None = None) -> list[list[tuple[datetime, datetime, float]]]:
    """Integrate a fixed candidate's coalesced live ramp over the original interval grid.

    Phase/start waits use the shared conservative forecast allowance. Live reductions
    follow successful writes. Older captures may include a pending current response.
    Segments retain the requested task quantity endpoint and calculated power; neither
    is measured energy or a grant of additional command authority.
    """
    c, o = snapshot.capabilities, snapshot.observation
    modes = [3 if b > .5 else 1 if a > .5 else 0 for a, b in zip(one, three)]
    currents = [round(a + b) for a, b in zip(one, three)]
    waits = dict(wait_events(snapshot, modes, currents=currents, contacts=contacts))
    phase = initial_ev_phase_clock(snapshot).phase
    initial = ((snapshot.execution or {}).get("charger") or {}).get("current_a")
    if initial is None:
        if c.ev_power_profile:
            initial = min(bracket_amps(c, phase, o.ev_power_kw),
                          key=lambda a: abs(expected_kw(c, phase, a) - o.ev_power_kw))
        else:
            initial = round(max(0., o.ev_power_kw) * 1000 / (c.voltage * phase))
    current = int(initial)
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
            power = expected_kw(c, phase, current)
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
