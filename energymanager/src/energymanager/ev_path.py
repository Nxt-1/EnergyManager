"""Finite interval-boundary EV paths with exact forecast amp-time integration."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
from time import monotonic
from typing import TYPE_CHECKING

from .domain import Snapshot, instant
from .ev_timing import CURRENT_STEP_SECONDS, EVPhaseClock, initial_ev_phase_clock
from .required_work import required_envelope

if TYPE_CHECKING:
    from .optimization import JointModel


@dataclass(frozen=True)
class ChargerState:
    timing: EVPhaseClock
    delivering_a: int
    down_seconds: float = 0.
    pending_current_a: int | None = None


def advance(
    state: ChargerState, phase: int, target_a: int, duration: float,
) -> tuple[ChargerState, float, float]:
    """Return the successor, amp-seconds and peak amps for one legal command."""
    timing, wait = state.timing.advance(phase, duration)
    if target_a == 0 or wait >= duration:
        return ChargerState(timing, 0, max(0., state.down_seconds - duration)), 0., 0.

    elapsed = wait
    current = state.delivering_a if state.delivering_a and not wait else target_a
    next_down = state.down_seconds
    area = peak = 0.
    pending = state.pending_current_a if not wait else None
    readback = state.timing.current_after
    if pending is not None and readback:
        elapsed = min(duration, readback)
        area, peak = current * elapsed, float(current)
        if readback >= duration:
            return ChargerState(timing, pending if readback == duration else current,
                                max(0., next_down - duration), pending if readback > duration else None), area, peak
        current = pending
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
    return ChargerState(timing, current, max(0., next_down - duration)), area, peak


def initial_charger_state(s: Snapshot) -> ChargerState:
    c, o = s.capabilities, s.observation
    charger = (s.execution or {}).get("charger") or {}
    timing = initial_ev_phase_clock(s)
    phase = timing.phase
    current = charger.get("current_a")
    if current is None:
        current = round(max(0., o.ev_power_kw) * 1000 / (c.voltage * phase))
    start = s.intervals[0].start
    last_down = charger.get("last_downward_at")
    down = max(0., CURRENT_STEP_SECONDS - (start - instant(last_down)).total_seconds()) if last_down else 0.
    active = o.ev_power_kw >= .1 and timing.target == phase and not timing.delivery_after
    pending = (charger.get("pending") or {}).get("current")
    if pending and active and pending["value"] < current:
        down = max(down, timing.current_after)
    return ChargerState(timing, int(current) if active else 0, down, pending["value"] if pending and active else None)


def continued_service_path(s: Snapshot) -> list[tuple[int, int]] | None:
    """Propose a quantized path in the selected phase using forecast meter headroom."""
    c, o, p = s.capabilities, s.observation, s.policy
    state = initial_charger_state(s)
    phase = state.timing.selector or state.timing.phase
    goals = required_envelope(s, o.ev_kwh)
    if not goals or phase not in c.phases:
        return None
    deadline, need = goals[0]
    goal_index = 0
    delivered, stock = 0., o.ev_kwh
    meter_ceiling = s.metered_ev_ceilings_kwh()
    allowance = max(p.billing_floor_kw, o.monthly_peak_kw, p.automatic_peak_kw) * .25
    imported = o.quarter_import_kwh
    quarter = s.intervals[0].start.replace(minute=s.intervals[0].start.minute // 15 * 15, second=0, microsecond=0)
    path = []
    for t, interval in enumerate(s.intervals):
        quarter_end = quarter + timedelta(minutes=15)
        if interval.start >= quarter_end:
            quarter = interval.start.replace(minute=interval.start.minute // 15 * 15, second=0, microsecond=0)
            quarter_end = quarter + timedelta(minutes=15)
            imported = 0.
        seconds = interval.hours * 3600
        house = interval.house_kw - interval.pv_ac_kw
        room = min(c.grid_connection_kw, max(0., allowance - imported) * 3600
                   / (quarter_end - interval.start).total_seconds()) - house
        command = (0, 0)
        next_state, area, _ = advance(state, *command, seconds)
        if (interval.available and interval.ev_state_known and s.ev_known_at(t)
                and not s.ev_commitment(t) and delivered < goals[-1][1] - 1e-8):
            for amps in range(c.maximum_current_a, c.minimum_current_a - 1, -1):
                candidate, amp_seconds, peak = advance(state, phase, amps, seconds)
                power_factor = phase * c.voltage / 1000
                gain = amp_seconds * power_factor * c.ev_efficiency / 3600
                if (peak * power_factor <= room + 1e-8
                        and stock + gain <= min(meter_ceiling[t], s.ev_ceiling_kwh) + 1e-8):
                    command, next_state, area = (phase, amps), candidate, amp_seconds
                    break
        power_area = area * command[0] * c.voltage / 1000
        gain = power_area * c.ev_efficiency / 3600
        imported += max(0., house * seconds + power_area) / 3600
        stock += gain - interval.withdrawal_kwh
        delivered += gain
        path.append(command)
        state = next_state
        if goal_index < len(goals) and interval.end >= deadline:
            if delivered < need - 1e-8:
                return None
            goal_index += 1
            if goal_index < len(goals):
                deadline, need = goals[goal_index]
    return path


def add_ev_path(
    model: JointModel, deadline: float, *, ev_off_from: int | None = None,
    ev_commands: list[tuple[int, int]] | None = None,
) -> None:
    """Link exact timed command paths to EV energy and instantaneous source limits."""
    s, m, c = model.snapshot, model.linear, model.snapshot.capabilities
    initial = initial_charger_state(s)
    incoming: dict[ChargerState, list[int]] = {initial: []}
    all_commands = [(0, 0)] + [(mode, amps) for mode in c.phases
                                for amps in range(c.minimum_current_a, c.maximum_current_a + 1)]
    for t, interval in enumerate(s.intervals):
        if monotonic() >= deadline:
            raise TimeoutError("EV path construction exhausted the request budget")
        duration = (interval.end - interval.start).total_seconds()
        commands = all_commands if interval.available and interval.ev_state_known and s.ev_known_at(t) else [(0, 0)]
        if ev_off_from is not None and t >= ev_off_from:
            commands = [(0, 0)]
        if ev_commands is not None:
            commands = [ev_commands[t]] if ev_commands[t] in commands else []
        commitment = s.ev_commitment(t)
        if commitment is not None:
            kw, committed_phase = commitment
            commands = [((committed_phase, round(kw * 1000 / (c.voltage * committed_phase)))
                         if kw and interval.available else (0, 0))]
        selector = m.variable("_ev_command", len(commands), 1., integer=True)
        for (phase, amps), column in zip(commands, selector):
            m.register_hint_group(("_ev_command", t, phase, amps), (column,))
        # Compressed arcs depend on the states and commands available to this graph.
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
        shared_switches: dict[tuple[EVPhaseClock, float], list[ChargerState]] = defaultdict(list)
        shared_increases: dict[tuple[EVPhaseClock, float], list[ChargerState]] = defaultdict(list)
        for state in incoming:
            timing = state.timing
            if timing.delivery_after or timing.selector or state.pending_current_a is not None:
                continue
            key = timing, state.down_seconds
            if targets[4 - timing.phase]:
                shared_switches[key].append(state)
            if state.delivering_a and any(amps >= state.delivering_a for amps, _ in targets[timing.phase]):
                shared_increases[key].append(state)

        switching: dict[ChargerState, int] = {}
        increasing: dict[ChargerState, int] = {}
        for (timing, _), states in shared_switches.items():
            if len(states) < 2:
                continue
            # Once a phase switch starts, the forecast delivery depends on the
            # target and clock, not the current in the previously selected phase.
            for state in states:
                switching[state] = m.variable("_ev_arc", 1, 1.)[0]
            exits = []
            requested = 4 - timing.phase
            for amps, command in targets[requested]:
                exits.append(add_delivery(advance(states[0], requested, amps, duration), requested, command))
            m.equality([(arc, 1.) for arc in exits] + [(switching[state], -1.) for state in states])
        for (timing, down_seconds), states in shared_increases.items():
            if len(states) < 2:
                continue
            for state in states:
                increasing[state] = m.variable("_ev_arc", 1, 1.)[0]
            waiting = sorted(states, key=lambda state: state.delivering_a)
            first = 0
            carried: list[tuple[int, float]] = []
            phase = timing.phase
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
                representative = ChargerState(timing, amps, down_seconds)
                result = advance(representative, phase, amps, duration)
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
                if target_phase and target_phase != state.timing.phase and state in switching:
                    continue
                if target_phase == state.timing.phase and amps >= state.delivering_a and state in increasing:
                    continue
                result = advance(state, target_phase, amps, duration)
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
