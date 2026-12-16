"""Join measured ESS operation to explicit controller evidence for the dashboard only."""

from __future__ import annotations

import json
import math
import sqlite3
from bisect import bisect_right
from contextlib import nullcontext
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import Any, Iterator

from .domain import instant, json_data
from .store import Store, StorageUnavailable, read_history
from .v6.archive import unpack


def _commands(connection: Any, postgres: bool, start: datetime, end: datetime,
              deadline: float) -> Iterator[tuple[datetime, dict[str, Any]]]:
    # The event-time index bounds the scan. Use the controller's clock for the actual join.
    query = ("SELECT at, kind, body FROM events WHERE kind IN "
             "('command_intent','commanded_dry_run','protective_command','actuator_error') AND ")
    if postgres:
        source = connection.stream(query + "at BETWEEN ? AND ? ORDER BY at, sequence", (start, end))
    else:
        source = nullcontext(connection.execute(
            query + "julianday(at) BETWEEN julianday(?) AND julianday(?) ORDER BY julianday(at), sequence",
            (start.isoformat(), end.isoformat())))
    with source as rows:
        for recorded, kind, body in rows:
            if monotonic() > deadline:
                raise TimeoutError("ESS history read timed out")
            command = json.loads(body)
            if kind == "actuator_error":
                if command.get("scope") != "ev":
                    yield instant(recorded), {}
                continue
            at = instant(command["at"])
            yield at, command if kind == "command_intent" else {}


def _windows(commands: Iterator[tuple[datetime, dict[str, Any]]], age: timedelta,
             stop: datetime) -> Iterator[tuple[datetime, datetime, dict[str, Any]]]:
    """Group renewals of the same intent. A simultaneous measurement precedes the new command."""
    current: dict[str, Any] = {}
    start = until = stop
    for at, command in commands:
        peak = command.get("peak_protection") or {}
        target = command.get("ess_kw")
        plan = command.get("plan_id")
        info: dict[str, Any] = {}
        if peak.get("unavailable"):
            info = dict(mode="restricted")
        elif isinstance(target, (int, float)) and not isinstance(target, bool) and math.isfinite(target):
            flow = "supply" if target > 0 else "charge" if target < 0 else "idle"
            if peak.get("ess_peak_override") is True or (
                command.get("reason") == "Direct P1 peak protection while household inputs are uncertain"
                and target > 0 and "protection_target_kw" in peak
            ):
                info = dict(mode="protection" if target > 0 else "paused", flow=flow, plan_id=plan)
            elif peak.get("ess_peak_override") is False and plan and peak.get("plan_id") == plan:
                info = dict(mode="tracking", flow=flow, plan_id=plan)
        if current != info or until < at:
            if current and start < at:
                yield start, min(until, at), current
            start = at
            current = info
        until = min(stop, at + age)
        if command.get("valid_until"):
            until = min(until, instant(command["valid_until"]))
    if current and until > start:
        yield start, until, current


def _reviews(connection: Any, identities: set[str], deadline: float) -> dict[str, Any]:
    # Comparisons may contain entire alternative schedules. Bound reads and expose only purpose and time.
    reviews: dict[str, Any] = {}
    remaining = 16 * 1024 * 1024
    for identity in sorted(identities):
        if monotonic() > deadline:
            break
        row = connection.execute("SELECT value FROM state WHERE key=? AND length(value)<=?",
                                 ("v6.details." + identity, remaining)).fetchone()
        if not row:
            continue
        remaining -= len(row[0])
        try:
            report = json.loads(row[0])
            rows = []
            for item in report["rows"]:
                if not item.get("visible"):
                    continue
                intervention = unpack(item.get("intervention"))
                periods = intervention.periods if intervention else [(unpack(item["start"]), unpack(item["end"]))]
                rows.append(dict(purposes=unpack(item["purposes"]), periods=json_data(periods)))
            review = dict(status=report["status"], rows=rows)
            if "coverage" in report:
                review["coverage"] = json_data(unpack(report["coverage"]))
            reviews[identity] = review
        except (KeyError, ValueError, TypeError, AttributeError):
            # A different producer format does not establish a completed review.
            continue
    return reviews


def ess_history(path: Path | Store, readings: list[tuple[datetime, float | None, str | None]],
                start: datetime, stop: datetime, max_age_seconds: float) -> dict[str, Any]:
    """Only show a response after a matching measurement, never extrapolate across an expiry or outage."""
    if not readings:
        return {}
    age = timedelta(seconds=max_age_seconds)
    deadline = monotonic() + 2
    spans: list[dict[str, Any]] = []
    identities: set[str] = set()
    postgres = isinstance(path, Store) and path.postgres
    try:
        with read_history(path, 2) as connection:
            commands = _commands(connection, postgres, start - age, stop, deadline)
            for issued, until, intent in _windows(commands, age, stop):
                if until <= max(issued, start):
                    continue
                if intent["mode"] == "restricted":
                    spans.append(dict(start=max(start, issued).timestamp() * 1000,
                                      end=until.timestamp() * 1000, evidence=intent))
                    continue
                # A plan, requested output or actuator acknowledgement cannot establish delivery.
                index = bisect_right(readings, issued, key=lambda pair: pair[0])
                while index < len(readings) and readings[index][0] < until:
                    at, watts, received = readings[index]
                    index += 1
                    left = max(start, at)
                    right = min(until, at + age, readings[index][0] if index < len(readings) else stop)
                    if right <= left or watts is None:
                        continue
                    # Sampling an unchanged cache again cannot confirm a new intervention.
                    if received and not issued < instant(received) <= at:
                        continue
                    flow = "supply" if watts > 0 else "charge" if watts < 0 else "idle"
                    info = intent
                    if flow != intent["flow"]:
                        if intent["mode"] == "tracking":
                            continue
                        info = dict(intent, mode="unconfirmed")
                    if intent["plan_id"]:
                        identities.add(intent["plan_id"])
                    begin, finish = left.timestamp() * 1000, right.timestamp() * 1000
                    if spans and spans[-1]["end"] == begin and spans[-1]["evidence"] == info:
                        spans[-1]["end"] = finish
                    else:
                        spans.append(dict(start=begin, end=finish, evidence=info))
            return dict(spans=spans, reviews=_reviews(connection, identities, deadline))
    except (TimeoutError, sqlite3.OperationalError, StorageUnavailable, KeyError, TypeError, ValueError) as error:
        # A missing optional overlay must not remove independently recorded graph traces.
        return {"unavailable": type(error).__name__}
