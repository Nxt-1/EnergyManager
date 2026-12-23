"""Versioned physical-audit messages for the existing isolated worker pipe."""

from collections.abc import Callable
import json
from hashlib import sha256
from time import monotonic, process_time
import sys
from typing import Any

from ..domain import Capabilities, Goal, Policy, encode, instant
from ..ev_timing import require_current_execution
from .delivery import PowerSpan
from .replay import Candidate, Command, Dispatch, replay
from .request import Appliance, Event, Period, Reading, Request, Series


def peak_resident_bytes() -> int | None:
    """Process lifetime high-water mark including native allocations, where available."""
    if sys.platform == "linux":
        import resource

        return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [
                ("size", wintypes.DWORD),
                ("faults", wintypes.DWORD),
                ("peak", ctypes.c_size_t),
                ("remaining", ctypes.c_size_t * 7),
            ]

        counters = Counters()
        counters.size = ctypes.sizeof(counters)
        process = ctypes.windll.kernel32.GetCurrentProcess
        process.restype = wintypes.HANDLE
        read = ctypes.windll.psapi.GetProcessMemoryInfo
        read.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        if read(process(), ctypes.byref(counters), counters.size):
            return int(counters.peak)
    return None


def _times(data: dict[str, Any], *fields: str) -> dict[str, Any]:
    return {**data, **{f: instant(data[f]) for f in fields if data.get(f) is not None}}


def _request(payload: bytes) -> Request:
    data = json.loads(payload)
    series = []
    for row in data.pop("series"):
        periods = tuple(Period(**_times(p, "start", "end")) for p in row.pop("periods"))
        series.append(Series(periods=periods, **_times(row, "issued")))
    cycles = []
    for a in data.pop("appliances"):
        points = tuple((t, w) for t, w in a.pop("points"))
        cycles.append(Appliance(points=points, **_times(a, "ready", "deadline", "actual_start")))
    request = Request(
        policy=Policy(**data.pop("policy")),
        caps=Capabilities(**data.pop("caps")),
        series=tuple(series),
        appliances=tuple(cycles),
        goals=tuple(Goal.from_dict(g) for g in data.pop("goals")),
        events=tuple(Event(**_times(e, "at")) for e in data.pop("events")),
        opportunities=tuple(instant(t) for t in data.pop("opportunities")),
        readings=tuple(
            Reading(**_times(r, "sampled", "received", "valid_until")) for r in data.pop("readings")
        ),
        measured_ac=tuple(PowerSpan(**_times(s, "start", "end")) for s in data.pop("measured_ac")),
        connection=tuple(Period(**_times(s, "start", "end")) for s in data.pop("connection")),
        changes=tuple(data.pop("changes")),
        **_times(data, "start", "hold"),
    )
    if request.canonical != payload:
        raise ValueError("Noncanonical request")
    require_current_execution(json.loads(request.execution_bytes))
    return request


def _candidate(payload: bytes) -> Candidate:
    data = json.loads(payload)
    candidate = Candidate(
        commands=tuple(Command(**_times(c, "at")) for c in data.pop("commands")),
        starts=tuple((key, instant(t)) for key, t in data.pop("starts")),
        dispatch=tuple(Dispatch(**_times(r, "start", "end")) for r in data.pop("dispatch")),
        **data,
    )
    if encode(candidate).encode() != payload:
        raise ValueError("Noncanonical candidate")
    return candidate


def pack(original: Request, effective: Request, candidate: Candidate) -> dict[str, Any]:
    return {
        "version": 1,
        "id": original.identity,
        "revision": original.revision,
        "deadline": original.deadline,
        "original": original.canonical,
        "effective": effective.canonical if original != effective else None,
        "candidate": encode(candidate).encode(),
    }


def unpack(data: dict[str, Any], deadline: float | None) -> tuple[Request, Request, Candidate]:
    if type(data["version"]) is not int or data["version"] != 1 or data["deadline"] != deadline:
        raise ValueError("Unsupported worker message or changed deadline")
    original = _request(data["original"])
    effective = original if data["effective"] is None else _request(data["effective"])
    candidate = _candidate(data["candidate"])
    if pack(original, effective, candidate) != data:
        raise ValueError("Wrong request envelope")
    return original, effective, candidate


def audit_in_worker(
    data: dict[str, Any],
    progress: Callable[[str], None],
    *,
    wall_deadline: float | None = None,
    on_checked: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Exercise the real spawn boundary. Physical replay alone cannot emit a checked incumbent."""
    start, cpu = monotonic(), process_time()
    if wall_deadline is None or start >= wall_deadline:
        raise TimeoutError("Expired before replay")
    progress("decode")
    original, effective, candidate = unpack(data, wall_deadline)
    decoded = monotonic()
    progress("physical replay")
    audit = replay(original, effective, candidate)
    end = monotonic()
    if end >= wall_deadline:
        raise TimeoutError("Expired during replay")
    return {
        "version": 1,
        "id": original.identity,
        "revision": original.revision,
        "deadline": wall_deadline,
        "original": candidate.original,
        "effective": candidate.effective,
        "candidate": data["candidate"],
        "scope": "physical replay only",
        "segments": len(audit.segments),
        "events": len(audit.events),
        "metrics": {
            "peak_resident_bytes": peak_resident_bytes(),
            "before_worker_s": start - original.started,
            "decode_s": decoded - start,
            "audit_s": end - decoded,
            "cpu_s": process_time() - cpu,
            "remaining_s": wall_deadline - end,
            "input_bytes": sum(len(data[k] or b"") for k in ("original", "effective", "candidate")),
            "candidate_bytes": len(data["candidate"]),
        },
    }


def match_reply(message: dict[str, Any], reply: dict[str, Any]) -> Candidate:
    """Bind the physical evidence to the parent-owned bytes, independent of plan ID."""
    if monotonic() >= message["deadline"]:
        raise TimeoutError("Expired worker reply")
    if (
        reply.get("scope") != "physical replay only"
        or any(reply.get(k) != message[k] for k in ("version", "id", "revision", "deadline", "candidate"))
        or reply.get("original") != sha256(message["original"]).hexdigest()
        or reply.get("effective") != sha256(message["effective"] or message["original"]).hexdigest()
    ):
        raise ValueError("Stale or substituted worker evidence")
    candidate = _candidate(reply["candidate"])
    if candidate.original != reply["original"] or candidate.effective != reply["effective"]:
        raise ValueError("Wrong candidate references")
    return candidate
