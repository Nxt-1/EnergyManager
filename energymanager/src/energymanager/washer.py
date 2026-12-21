"""Streaming candidate selection and evidence checks for manually armed washer cycles."""

from __future__ import annotations

from statistics import median, pstdev
from typing import Any

SPIN_SECONDS = 180
OBSERVE_SECONDS = 900
MIN_TAIL_SECONDS = 180
OVERLAP = "Possible dryer overlap or unexplained sustained load on the washer circuit"


def observe(state: dict[str, float], seconds: float, power: float | None, background: float) -> bool:
    """Track only the current motor plateau and drop. Read the stored curve once at completion."""
    if power is None:
        state.pop("motor", None)
        return "drop" in state and seconds - state["drop"] >= MIN_TAIL_SECONDS

    load = power - background
    if "drop" in state:
        # Anti-crease movements are brief. Resumed washing invalidates this candidate.
        if load > 20:
            state.setdefault("active", seconds)
            if seconds - state["active"] >= 45:
                if load >= 100 and state["active"] - state["drop"] >= MIN_TAIL_SECONDS:
                    # Only an independent rise can separate this wash from a later large load.
                    state["new_load"] = state["active"]
                    return True
                state.pop("drop")
        else:
            state.pop("active", None)
        if "drop" in state and seconds - state["drop"] >= OBSERVE_SECONDS:
            return True

    # Reject heating and ordinary tumbles. The terminal plateau is checked for stability below.
    if 100 <= load <= 800:
        state.setdefault("motor", seconds)
        state["last_motor"] = load
    elif "motor" in state:
        start = state.pop("motor")
        if start >= 1800 and seconds - start >= SPIN_SECONDS and load < 0.4 * state["last_motor"]:
            state["drop"] = seconds
            state.pop("active", None)
    return False


def _step(samples: list[tuple[float, float]], direction: int) -> tuple[float, float, float] | None:
    """Locate a robust two-level change without letting isolated meter spikes move the boundary."""
    if len(samples) < 7:
        return None

    def cost(values: list[float]) -> float:
        level = median(values)
        return sum(min(abs(value - level), 0.35) for value in values)

    values = [power for _, power in samples]
    split = min(range(2, len(values) - 4), key=lambda i: cost(values[:i]) + cost(values[i:]))
    before, after = median(values[:split]), median(values[split:])
    if not 0.25 <= direction * (after - before) <= 1.2:
        return None
    return (samples[split - 1][0] + samples[split][0]) / 2, before, after


def _overlap(points: list[dict[str, Any]], spin: float, background: float) -> bool:
    """Reject combined peaks and extra sustained load outside the heating and spin phases."""
    elevated_since = None
    for point in points:
        seconds = point["seconds"]
        if seconds >= spin:
            break
        power = point["power_w"]
        if power is None:
            continue
        load = power - background
        if load > 2600:
            return True
        if load < 110 or (load > 1600 and seconds < 1400):
            elevated_since = None
        elif elevated_since is None:
            elevated_since = seconds
        elif seconds - elevated_since >= 180 and (seconds < spin - 600 or load > 800):
            return True
    return False


def estimate(spin: float, delay: float) -> dict[str, Any]:
    return {"confidence": "fallback", "spin_seconds": spin, "end_seconds": spin + delay,
            "reason": "Estimated from the median delay after confirmed spins"}


def detect(points: list[dict[str, Any]], state: dict[str, float], background: float,
           delay: float | None, max_gap: int) -> dict[str, Any]:
    """Evaluate the observed prefix only. The return confirms a rise but never moves the endpoint."""
    spin = state["drop"]
    plateau = []
    quiet: list[tuple[float, float]] = []
    previous = None
    covered = 0.0
    active_seconds = 0.0
    for point in points:
        seconds, power = point["seconds"], point["power_w"]
        if seconds >= state.get("new_load", float("inf")):
            break
        if power is None or point.get("error") or seconds - covered > max_gap:
            break
        if previous is not None and previous > background + 20:
            active_seconds += max(0, min(seconds, spin + MIN_TAIL_SECONDS) - max(covered, spin))
        covered = seconds
        offset = seconds - spin
        if -SPIN_SECONDS <= offset < 0:
            plateau.append(power - background)
        if 0 <= offset < MIN_TAIL_SECONDS and power - background > 800:
            return {"reason": OVERLAP}
        if 0 <= offset < OBSERVE_SECONDS and power <= background + 10:
            # Coalesce bursty updates, but retain support for genuinely steady levels.
            if not quiet or offset - quiet[-1][0] >= (2 if power != previous else 20):
                quiet.append((offset, power))
        previous = power

    if covered < spin + MIN_TAIL_SECONDS:
        return {"reason": "Missing measurements during the cycle or immediately after the spin"}
    if not plateau or pstdev(plateau) > median(plateau) * 0.15:
        return {"reason": "Unstable final spin or possible overlapping load"}
    if active_seconds > MIN_TAIL_SECONDS * 0.55 or _overlap(points, spin, background):
        return {"reason": OVERLAP}

    # Centre on the local quiet cluster. Dryer standby and the washer electronics can shift it.
    early = [power for offset, power in quiet if offset < MIN_TAIL_SECONDS]
    if len(early) < 3:
        return {"reason": "No quiet readings after the spin, possible dryer overlap"}
    centre = median(early)
    quiet = [(offset, power) for offset, power in quiet if abs(power - centre) <= 0.85]
    rise = _step([(t, w) for t, w in quiet if t < 300], 1)
    result: dict[str, Any] = {"spin_seconds": spin}
    if rise and 15 <= rise[0] <= 150:
        result.update(confidence="medium", end_seconds=spin + rise[0],
                      reason="Quiet power rose after the final spin")
        fall = _step([(t, w) for t, w in quiet if 420 <= t < OBSERVE_SECONDS], -1)
        if (fall and abs(fall[0] - rise[0] - 600) <= 20
                and abs(fall[2] - rise[1]) <= 0.3 and abs(fall[1] - rise[2]) <= 0.3):
            result.update(confidence="high", return_seconds=spin + fall[0],
                          reason="Quiet power rose and returned about ten minutes later")
    elif "new_load" in state:
        return {"reason": OVERLAP}
    elif delay is not None:
        return estimate(spin, delay)
    else:
        result.update(reason="No clear rise or learned delay yet", awaiting_delay=True)
    return result
