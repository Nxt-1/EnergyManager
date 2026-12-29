"""Equal-weight start-aligned means of complete, reviewed appliance cycles."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from time import monotonic
from typing import Any

from .domain import instant
from .store import Store

US_PER_SECOND = 1_000_000


def microseconds(seconds: float) -> int:
    """Put each endpoint on the datetime clock before subtracting timestamps."""
    return round(seconds * US_PER_SECOND)


def average_recordings(store: Store, mode: str, machine: str, program: str,
                       identities: list[str], *, traces: list[list[tuple[float, float]]] | None = None) -> dict[str, Any]:
    """Average real-time sample holds; completed cycles contribute zero in the tail."""
    changes: dict[int, float] = defaultdict(float)
    changes[0] = 0
    durations: list[int] = []
    energies: list[float] = []
    deadline = monotonic() + 10
    with store.history(10) as connection:
        for identity in identities:
            row = connection.execute("SELECT body FROM appliance_recordings WHERE id=%s AND mode=%s",
                                     (identity, mode)).fetchone()
            if not row:
                raise ValueError("A profile contributor is unavailable")
            recording = json.loads(row[0])
            if (recording["status"] != "saved" or recording["interrupted"]
                    or recording["machine"] != machine or recording["program"] != program):
                raise ValueError("Only complete reviewed recordings of the same program can be averaged")
            summary = recording["summary"]
            start = microseconds(summary["start_seconds"])
            end = microseconds(summary["end_seconds"])
            duration = end - start
            if duration <= 0 or not summary["complete"]:
                raise ValueError("A profile contributor has incomplete coverage")
            origin = microseconds(instant(recording["started_at"]).timestamp())
            points = connection.execute(
                "SELECT at,power_w FROM appliance_samples WHERE recording_id=%s "
                "AND at BETWEEN %s AND %s ORDER BY at",
                (identity, (origin + start) / US_PER_SECOND - 15, (origin + end) / US_PER_SECOND + 15))
            previous: tuple[int, float | None] | None = None
            trace: list[tuple[float, float]] = []
            covered = 0
            energy = 0.0
            for timestamp, power in points:
                if monotonic() > deadline:
                    raise TimeoutError("Profile averaging exceeded its read budget")
                at = microseconds(timestamp) - origin
                if previous is not None:
                    left, right = max(start, previous[0]), min(end, at)
                    if (right > left and previous[1] is not None and power is not None
                            and at - previous[0] <= 15 * US_PER_SECOND):
                        value = float(previous[1])
                        if not math.isfinite(value) or value < 0:
                            raise ValueError("A contributor has an invalid power sample")
                        if traces is not None and (not trace or trace[-1][1] != value):
                            trace.append(((left - start) / US_PER_SECOND, value))
                        changes[left - start] += value
                        changes[right - start] -= value
                        covered += right - left
                        energy += (right - left) * value
                previous = (at, power)
            if abs(covered - duration) > 1_000:
                raise ValueError("A profile contributor contains missing measurements")
            if traces is not None:
                traces.append([*trace, (duration / US_PER_SECOND, 0.0)])
            durations.append(duration)
            energies.append(energy / (3_600_000 * US_PER_SECOND))
    count = len(identities)
    longest = max(durations)
    changes[longest] += 0
    points_out: list[dict[str, float]] = []
    power_sum = 0.0
    peak = 0.0
    for offset, change in sorted(changes.items()):
        power_sum += change
        mean = max(0.0, power_sum / count)
        if offset == longest:
            mean = 0.0
        peak = max(peak, mean)
        if not points_out or abs(points_out[-1]["power_w"] - mean) > 1e-9 or offset == longest:
            points_out.append({"seconds": offset / US_PER_SECOND, "power_w": mean})
    energy_kwh = math.fsum(energies) / count
    seconds = longest / US_PER_SECOND
    return {"points": points_out, "summary": {"start_seconds": 0, "end_seconds": seconds,
            "duration_seconds": seconds, "mean_duration_seconds": sum(durations) / (count * US_PER_SECOND),
            "energy_kwh": energy_kwh, "average_w": energy_kwh * 3600000 / seconds,
            "peak_w": peak, "complete": True, "covered_seconds": seconds}}
