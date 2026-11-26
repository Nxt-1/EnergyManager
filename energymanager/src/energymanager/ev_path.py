"""Finite interval-boundary EV paths with exact forecast amp-time integration."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING

from .domain import instant
from .execution import ACK_SECONDS, CURRENT_STEP_SECONDS, PHASE_STOP_FORECAST_SECONDS, RESTART_SECONDS
from .execution import phase_switch_seconds

if TYPE_CHECKING:
    from .optimization import JointModel


@dataclass(frozen=True)
class ChargerState:
    phase: int
    requested_on: bool
    delivering_a: int
    wait_seconds: float = 0.
    down_seconds: float = 0.
    stopped_seconds: float = 0.
    phase_stop_seconds: float = 0.


def advance(
    state: ChargerState, phase: int, target_a: int, duration: float,
    switch_seconds: float,
) -> tuple[ChargerState, float, float] | None:
    """Return the successor, amp-seconds and peak amps for one legal command."""
    if state.wait_seconds and (target_a == 0 or phase != state.phase):
        # The frozen forecast keeps an issued phase/start operation committed.
        return None
    if target_a == 0:
        stopped = min(RESTART_SECONDS, state.stopped_seconds + duration)
        phase_stop = min(PHASE_STOP_FORECAST_SECONDS, state.phase_stop_seconds + duration)
        return ChargerState(state.phase, False, 0, down_seconds=max(0., state.down_seconds - duration),
                            stopped_seconds=stopped, phase_stop_seconds=phase_stop), 0., 0.
    wait = state.wait_seconds
    if phase != state.phase:
        wait = switch_seconds - state.phase_stop_seconds
    elif not state.requested_on:
        wait = RESTART_SECONDS - state.stopped_seconds
    if wait >= duration:
        return ChargerState(phase, True, 0, wait - duration, max(0., state.down_seconds - duration)), 0., 0.

    elapsed = wait
    current = state.delivering_a if state.delivering_a and not wait else target_a
    next_down = state.down_seconds
    area = peak = 0.
    while elapsed < duration:
        if target_a >= current:
            current = target_a
            end = duration
        else:
            if elapsed >= next_down:
                current -= 1
                next_down = elapsed + CURRENT_STEP_SECONDS
            end = duration if current == target_a else min(duration, next_down)
        area += current * (end - elapsed)
        peak = max(peak, float(current))
        elapsed = end
    return ChargerState(phase, True, current, down_seconds=max(0., next_down - duration)), area, peak


def add_ev_path(model: JointModel, deadline: float) -> None:
    """Link a deterministic state path to EV energy and peak source constraints.

    The command selector is integer. Arc flows can be continuous because the
    initial state and selected command determine exactly one successor.
    """
    s, m = model.snapshot, model.linear
    assert s.execution is not None
    c, o = s.capabilities, s.observation
    charger = s.execution.get("charger") or {}
    phase = s.execution["initial_phase"]
    current = charger.get("current_a")
    if current is None:
        current = round(max(0., o.ev_power_kw) * 1000 / (c.voltage * phase))
    start = s.intervals[0].start
    last_down = charger.get("last_downward_at")
    down = max(0., CURRENT_STEP_SECONDS - (start - instant(last_down)).total_seconds()) if last_down else 0.
    active = o.ev_power_kw > .1
    pending = (charger.get("pending") or {}).get("current")
    if pending and active:
        current = max(current, pending["value"])
        down = CURRENT_STEP_SECONDS
    stopped_at = charger.get("stopped_since")
    observed_stop = max(0., (start - instant(stopped_at)).total_seconds()) if stopped_at and not active else None
    stopped = 0. if active else min(RESTART_SECONDS, observed_stop) if observed_stop is not None else RESTART_SECONDS
    phase_stop = min(PHASE_STOP_FORECAST_SECONDS, ACK_SECONDS + observed_stop) if observed_stop is not None else 0.
    initial = ChargerState(phase, active, int(current) if active else 0, down_seconds=down,
                           stopped_seconds=stopped, phase_stop_seconds=phase_stop)
    incoming: dict[ChargerState, list[int]] = {initial: []}
    all_commands = [(0, 0)] + [(mode, amps) for mode in c.phases
                                for amps in range(c.minimum_current_a, c.maximum_current_a + 1)]
    switch_seconds = phase_switch_seconds(s)
    for t, interval in enumerate(s.intervals):
        if monotonic() >= deadline:
            raise TimeoutError("EV path construction exhausted the request budget")
        duration = (interval.end - interval.start).total_seconds()
        commands = all_commands if interval.available and interval.ev_state_known and s.ev_known_at(t) else [(0, 0)]
        commitment = s.ev_commitment(t)
        if commitment is not None:
            kw, committed_phase = commitment
            commands = [((committed_phase, round(kw * 1000 / (c.voltage * committed_phase)))
                         if kw and interval.available else (0, 0))]
        selector = m.variable("_ev_command", len(commands), 1., integer=True)
        m.equality([(column, 1.) for column in selector], 1.)
        for mode, suffix in ((1, "one"), (3, "three")):
            m.equality([(m.variables[suffix][t], 1.)] + [
                (column, -1.) for (ph, _), column in zip(commands, selector) if ph == mode
            ])
            m.equality([(m.variables[f"amps_{suffix}"][t], 1.)] + [
                (column, -amps) for (ph, amps), column in zip(commands, selector) if ph == mode
            ])
        successors: dict[ChargerState, list[int]] = defaultdict(list)
        by_command: dict[int, list[int]] = defaultdict(list)
        by_ratio: dict[float, list[int]] = defaultdict(list)
        energy = [(m.variables[name][t], 1.) for name in model.ev_sources]
        def add_delivery(result: tuple[ChargerState, float, float], target_phase: int, command: int) -> int:
            successor, amp_seconds, peak = result
            arc = m.variable("_ev_arc", 1, 1.)[0]
            successors[successor].append(arc)
            by_command[command].append(arc)
            if peak:
                energy.append((arc, -amp_seconds / duration * target_phase * c.voltage / 1000))
                ratio = peak * duration / amp_seconds
                if ratio > 1. + 1e-9:
                    by_ratio[ratio].append(arc)
            return arc

        targets = {phase: [(amps, column) for (ph, amps), column in zip(commands, selector) if ph == phase]
                   for phase in (1, 3)}
        shared_switches: dict[tuple[int, float, float], list[ChargerState]] = defaultdict(list)
        shared_increases: dict[tuple[int, float], list[ChargerState]] = defaultdict(list)
        for state in incoming:
            if state.wait_seconds:
                continue
            key = state.phase, state.down_seconds
            if targets[4 - state.phase]:
                shared_switches[(*key, state.phase_stop_seconds)].append(state)
            if state.delivering_a and any(amps >= state.delivering_a for amps, _ in targets[state.phase]):
                shared_increases[key].append(state)

        switching: dict[ChargerState, int] = {}
        increasing: dict[ChargerState, int] = {}
        for (phase, _, _), states in shared_switches.items():
            if len(states) < 2:
                continue
            # Once a phase switch starts, the forecast delivery depends on the
            # target and clock, not the current in the previously selected phase.
            for state in states:
                switching[state] = m.variable("_ev_arc", 1, 1.)[0]
            exits = []
            for amps, command in targets[4 - phase]:
                result = advance(states[0], 4 - phase, amps, duration, switch_seconds)
                assert result is not None
                exits.append(add_delivery(result, 4 - phase, command))
            m.equality([(arc, 1.) for arc in exits] + [(switching[state], -1.) for state in states])
        for (phase, down_seconds), states in shared_increases.items():
            if len(states) < 2:
                continue
            for state in states:
                increasing[state] = m.variable("_ev_arc", 1, 1.)[0]
            waiting = sorted(states, key=lambda state: state.delivering_a)
            first = 0
            carried: list[tuple[int, float]] = []
            options = targets[phase]
            # The chain admits every nondecreasing setpoint and exits at
            # the selected command. Each exit has the identical timed trace
            # for all eligible starting currents.
            for k, (amps, command) in enumerate(options):
                while first < len(waiting) and waiting[first].delivering_a <= amps:
                    carried.append((increasing[waiting[first]], -1.))
                    first += 1
                if not carried:
                    continue
                representative = ChargerState(phase, True, amps, down_seconds=down_seconds)
                result = advance(representative, phase, amps, duration, switch_seconds)
                assert result is not None
                exit_arc = add_delivery(result, phase, command)
                if k + 1 < len(options):
                    continuation = m.variable("_ev_arc", 1, 1.)[0]
                    m.equality([(exit_arc, 1.), (continuation, 1.), *carried])
                    carried = [(continuation, -1.)]
                else:
                    m.equality([(exit_arc, 1.), *carried])

        for state, arrivals in incoming.items():
            outgoing = [arcs[state] for arcs in (switching, increasing) if state in arcs]
            for (target_phase, amps), command in zip(commands, selector):
                if target_phase and target_phase != state.phase and state in switching:
                    continue
                if target_phase == state.phase and amps >= state.delivering_a and state in increasing:
                    continue
                result = advance(state, target_phase, amps, duration, switch_seconds)
                if result is not None:
                    outgoing.append(add_delivery(result, target_phase, command))
            m.equality([(arc, 1.) for arc in outgoing] + [(arc, -1.) for arc in arrivals], 1. if t == 0 else 0.)
        for command in selector:
            m.equality([(command, -1.)] + [(arc, 1.) for arc in by_command[command]])
        m.equality(energy)
        v = m.variables
        for ratio, arcs in by_ratio.items():
            limits = [
                ([(v["grid_ev"][t], ratio), (v["grid_house"][t], 1.), (v["grid_store"][t], 1.)],
                 c.grid_connection_kw),
                ([(v["pv_ev"][t], ratio), (v["pv_house"][t], 1.), (v["pv_store"][t], 1.),
                  (v["dc_invert"][t], -c.ac_discharge_efficiency)], interval.pv_ac_kw),
                *model.ess_instantaneous_limits(t, ratio),
            ]
            for terms, cap in limits:
                big = sum(max(0., coefficient) * m.upper[column] for column, coefficient in terms)
                m.row(terms + [(arc, big) for arc in arcs], upper=cap + big)
        incoming = successors
    m.variables.pop("_ev_command", None)
    m.variables.pop("_ev_arc", None)
