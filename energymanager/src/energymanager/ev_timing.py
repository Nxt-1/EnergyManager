"""Timing shared by the go-e sequencer and its successful-operation forecast."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from .domain import Capabilities, Interval, Observation, Snapshot, instant


@dataclass(frozen=True, slots=True)
class ExecutionTimeline:
    """Only the physical inputs needed for replay at actual command instants."""
    capabilities: Capabilities
    observation: Observation
    execution: dict[str, Any]
    intervals: tuple[Interval, ...]


# Mandatory limits applied by the live sequencer.
PHASE_STOP_SECONDS = 60
RESTART_SETTLE_SECONDS = 2
PERMISSION_HOLD_SECONDS = 5
CURRENT_STEP_SECONDS = 5

# Forecast allowances. A forecast does not confirm a write or change a watchdog.
STOP_CONFIRM_SECONDS = 3
START_CONFIRM_SECONDS = 3
ROUTINE_OFF_SECONDS = START_CONFIRM_SECONDS + PERMISSION_HOLD_SECONDS
SELECTOR_READY_SECONDS = 2
CURRENT_READBACK_SECONDS = 5
PHASE_START_DELIVERY_SECONDS = 30
SAME_PHASE_START_DELIVERY_SECONDS = 35
PHASE_SWITCH_SECONDS = STOP_CONFIRM_SECONDS + PHASE_STOP_SECONDS + SELECTOR_READY_SECONDS + PHASE_START_DELIVERY_SECONDS

CURRENT_EXECUTION_PROTOCOL = 4


def execution_protocol(snapshot: Snapshot | ExecutionTimeline) -> int:
    if snapshot.execution is None:
        return 0
    require_current_execution(snapshot.execution)
    return CURRENT_EXECUTION_PROTOCOL


def require_current_execution(execution: dict[str, Any]) -> None:
    if not isinstance(execution, dict):
        raise ValueError("Invalid EV execution metadata. A fresh plan is required.")
    protocol = execution.get("protocol")
    if type(protocol) is not int or protocol != CURRENT_EXECUTION_PROTOCOL:
        raise ValueError(f"Retired or unsupported EV execution protocol {protocol!r}. A fresh plan is required.")
    if execution.get("phase_switch_seconds") != PHASE_SWITCH_SECONDS:
        raise ValueError("Invalid EV forecast timing. A fresh plan is required.")
    if (execution.get("charger") or {}).get("resume_after"):
        raise ValueError("Obsolete EV restart deadline. A fresh plan is required.")


def response_remaining(at: datetime, requested_at: str | None, seconds: float) -> float:
    elapsed = max(0., (at - instant(requested_at)).total_seconds()) if requested_at else 0.
    # A late unconfirmed operation still has a response to forecast from this observation.
    return seconds - elapsed if elapsed < seconds else seconds


def routine_off_remaining(at: datetime, charger: dict[str, Any]) -> float:
    """Remaining permission hold for an issued start, independent of delivered power."""
    force = (charger.get("pending") or {}).get("force")
    if force:
        if force["value"] != 2:
            return 0.
        return response_remaining(at, force["requested_at"], START_CONFIRM_SECONDS) + PERMISSION_HOLD_SECONDS
    if charger.get("force") != 2:
        return 0.
    if charger.get("allowed") and charger.get("allowed_since"):
        age = max(0., (at - instant(charger["allowed_since"])).total_seconds())
        return max(0., PERMISSION_HOLD_SECONDS - age)
    if charger.get("start_requested_at") or "allowed" in charger:
        return response_remaining(at, charger.get("start_requested_at"), START_CONFIRM_SECONDS) + PERMISSION_HOLD_SECONDS
    return 0.


@dataclass(frozen=True, slots=True)
class EVPhaseClock:
    """Relative forecast deadlines and confirmed-stop credit at a decision boundary."""

    phase: int
    target: int = 0
    delivery_after: float = 0.
    start_after: float = 0.
    start_issued: bool = False
    selector: int = 0
    selector_after: float = 0.
    queued_selector: int = 0
    select_after: float = 0.
    stop_after: float = 0.
    stopped_for: float = 0.
    off_after: float = 0.
    current_after: float = 0.
    six_amp_ready: bool = False
    six_amp_after: float = 0.
    held_phase: int = 0
    held_after: float = 0.

    def advance(self, mode: int, seconds: float, *,
                contacts: list[tuple[str, float]] | None = None) -> tuple[EVPhaseClock, float]:
        """Return the next clock and time before the requested mode can deliver."""
        if self.held_after:
            prefix = min(seconds, self.held_after)
            clock, _ = replace(self, held_after=0.).advance(self.held_phase, prefix, contacts=contacts)
            if prefix == seconds:
                return replace(clock, held_after=self.held_after - prefix,
                               held_phase=self.held_phase if prefix < self.held_after else 0), prefix
            tail: list[tuple[str, float]] | None = [] if contacts is not None else None
            clock, wait = replace(clock, held_phase=0).advance(mode, seconds - prefix, contacts=tail)
            if contacts is not None and tail:
                contacts.extend((key, prefix + value) for key, value in tail)
            return clock, prefix + wait

        phase, selector, selector_after = self.phase, self.selector, self.selector_after
        queued, select_after = self.queued_selector, self.select_after
        delivery, start, started = self.delivery_after, self.start_after, self.start_issued
        stop, dwell, off_after = self.stop_after, self.stopped_for, self.off_after
        six_ready, six_write = self.six_amp_ready, self.six_amp_after
        if mode != self.target:
            # Supersede queued work. An already sent selector still has to reconcile.
            if started:
                if contacts is not None:
                    contacts.append(("off", 0.))
                off_after = 0.
                stop, dwell, started = STOP_CONFIRM_SECONDS, 0., False
            queued, select_after, delivery, start = 0, 0., 0., 0.
            if mode and mode != (selector or phase):
                queued = mode
                prep = max(stop, self.current_after)
                if six_write:
                    prep = max(prep, six_write)
                elif not six_ready:
                    prep += CURRENT_READBACK_SECONDS
                    if max(stop, self.current_after) < seconds:
                        six_write = prep
                select_after = max(selector_after, stop + PHASE_STOP_SECONDS - dwell, prep)
                start = select_after + SELECTOR_READY_SECONDS
                delivery = start + PHASE_START_DELIVERY_SECONDS
            elif mode:
                start = max(selector_after, self.current_after, stop + max(0., RESTART_SETTLE_SECONDS - dwell))
                delivery = start + (PHASE_START_DELIVERY_SECONDS if selector else SAME_PHASE_START_DELIVERY_SECONDS)
        elif queued and not six_ready and not six_write and max(stop, self.current_after) < seconds:
            six_write = max(stop, self.current_after) + CURRENT_READBACK_SECONDS

        if mode and not started and start < seconds:
            off_after = start + ROUTINE_OFF_SECONDS
        if contacts is not None:
            # Forecast contacts use this same transition's state. An unsent write at
            # the right endpoint belongs to the next target, a due response does not.
            for name, delay in (("stop_confirmed", stop), ("current_readback", self.current_after),
                                ("selector_ready", selector_after), ("six_amp_ready", six_write),
                                ("permission_confirmed", off_after - PERMISSION_HOLD_SECONDS),
                                ("routine_off_ready", off_after)):
                if 0 < delay <= seconds:
                    contacts.append((name, delay))
            if queued and select_after < seconds:
                contacts.append(("select", select_after))
                if select_after + SELECTOR_READY_SECONDS <= seconds:
                    contacts.append(("selector_ready", select_after + SELECTOR_READY_SECONDS))
            if mode and not started and start < seconds:
                contacts.append(("start", start))
            if mode and 0 < delivery <= seconds:
                contacts.append(("delivery_ready", delivery))

        if selector and selector_after <= seconds:
            phase, selector, selector_after = selector, 0, 0.
        # A write scheduled exactly at the boundary belongs to the next instruction.
        if queued and select_after < seconds:
            selected_at = select_after + SELECTOR_READY_SECONDS
            if selected_at <= seconds:
                phase = queued
            else:
                selector, selector_after = queued, selected_at
            queued, select_after = 0, 0.
            six_ready, six_write = True, 0.

        started = bool(mode and (started or start < seconds))
        if started:
            stopped_for, next_stop = 0., 0.
            six_ready, six_write = False, 0.
        else:
            stopped_for = min(PHASE_STOP_SECONDS, dwell + max(0., seconds - stop))
            next_stop = max(0., stop - seconds)
            if six_write and six_write <= seconds:
                six_ready, six_write = True, 0.
        return EVPhaseClock(
            phase=phase, target=mode, delivery_after=max(0., delivery - seconds), start_after=max(0., start - seconds),
            start_issued=started, selector=selector, selector_after=max(0., selector_after - seconds),
            queued_selector=queued, select_after=max(0., select_after - seconds), stop_after=next_stop,
            stopped_for=stopped_for, off_after=max(0., off_after - seconds), current_after=max(0., self.current_after - seconds),
            six_amp_ready=six_ready, six_amp_after=max(0., six_write - seconds),
        ), delivery


def observed_ev_phase_clock(snapshot: Snapshot | ExecutionTimeline, charger: dict[str, Any]) -> EVPhaseClock:
    """Interpret one frozen observation without converting elapsed estimates into live evidence."""
    at, observation = snapshot.intervals[0].start, snapshot.observation
    phase = int(charger.get("acknowledged_phase", charger.get("phase", observation.ev_phases)))
    pending = charger.get("pending") or {}
    force, current, selector = (pending.get(key) for key in ("force", "current", "phase"))
    stopping = bool(force and force["value"] == 1)
    delivering = observation.ev_power_kw >= .1 and not force and not selector and charger.get("force") not in (0, 1)
    confirmed_stop = bool(charger.get("stopped") or charger.get("stopped_since")) and not (
        delivering or force or charger.get("allowed") or abs(observation.ev_power_kw) >= .1
    )
    dwell = (min(PHASE_STOP_SECONDS, max(0., (at - instant(charger["stopped_since"])).total_seconds()))
             if confirmed_stop and charger.get("stopped_since") else 0.)
    stop_after = 0. if delivering or confirmed_stop else response_remaining(
        at, force["requested_at"] if force and stopping else None, STOP_CONFIRM_SECONDS)
    current_after = response_remaining(at, current["requested_at"], CURRENT_READBACK_SECONDS) if current else 0.
    clock = EVPhaseClock(phase, stop_after=stop_after, stopped_for=dwell, off_after=routine_off_remaining(at, charger),
                         current_after=current_after, six_amp_ready=not current and charger.get("current_a") == 6,
                         six_amp_after=current_after if current and current["value"] == 6 else 0.)
    if delivering:
        return replace(clock, target=phase, start_issued=True)

    recovering_phase = bool(selector or charger.get("selector_transitioning") or charger.get("phase_restart"))
    if (force and force["value"] == 2) or (not stopping and charger.get("force") == 2):
        response = PHASE_START_DELIVERY_SECONDS if recovering_phase else SAME_PHASE_START_DELIVERY_SECONDS
        requested = force["requested_at"] if force else charger.get("start_requested_at")
        return replace(clock, target=phase, delivery_after=max(current_after, response_remaining(at, requested, response)),
                       start_issued=True, stop_after=0.)
    if recovering_phase:
        target = {1: 1, 2: 3}[selector["value"]] if selector else phase
        waiting_for_selector = bool(selector or charger.get("selector_transitioning"))
        selector_after = response_remaining(at, selector["requested_at"] if selector else charger.get("selector_requested_at"),
                                            SELECTOR_READY_SECONDS) if waiting_for_selector else 0.
        preparation = current_after if clock.six_amp_ready or clock.six_amp_after else (
            max(current_after, stop_after) + CURRENT_READBACK_SECONDS)
        start = max(selector_after, preparation, stop_after)
        return replace(clock, target=target, delivery_after=start + PHASE_START_DELIVERY_SECONDS, start_after=start,
                       selector=target if waiting_for_selector else 0, selector_after=selector_after)
    return clock


def initial_ev_phase_clock(snapshot: Snapshot | ExecutionTimeline) -> EVPhaseClock:
    execution_protocol(snapshot)
    execution = snapshot.execution or {}
    clock = observed_ev_phase_clock(snapshot, execution.get("charger") or {})
    if commitment := execution.get("commitment_until"):
        held_after = max(0., (instant(commitment) - snapshot.intervals[0].start).total_seconds())
        if held_after:
            return replace(clock, held_phase=execution["initial_phase"], held_after=held_after)
    return clock
