"""Record controller strategy independently of measured ESS operation."""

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

from .control import Command
from .domain import instant, json_data
from .store import Store, StorageUnavailable, read_history
from .v6.archive import unpack


# Fixed-width UTC microseconds keep range and predecessor reads on the state primary key.
PREFIX = "ess.strategy."


def _key(milliseconds: float) -> str:
    return PREFIX + f"{round(milliseconds * 1000):020d}"


class StrategyHistory:
    """Track changes even when the archive deduplicates otherwise identical commands."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self._recent: list[dict[str, Any]] = []
        self.pending: list[dict[str, Any]] = []
        try:
            self.review(store.get("v6.strategic", {}))
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            # An unreadable optional review cannot prevent controller recovery.
            self.review({})
            store.archive_error = f"Saved ESS strategy review unavailable ({type(error).__name__})"

    @property
    def recent(self) -> list[dict[str, Any]]:
        return list(_parts(self._recent))

    def review(self, summary: dict[str, Any]) -> None:
        self.plan_id = summary.get("plan_id")
        complete = summary.get("status") == "complete" and "coverage" not in summary
        coverage = [(instant(a), instant(b)) for a, b in summary.get("coverage", [])]
        periods: list[tuple[datetime, datetime, list[str]]] = []
        for row in summary.get("rows", []):
            ranges = (row.get("intervention") or {}).get("periods") or [(row["start"], row["end"])]
            periods.extend((instant(a), instant(b), row["purposes"]) for a, b in ranges)

        # Compile the matching review once. A tick or delayed review can straddle a purpose boundary.
        edges = {t for a, b, _ in periods for t in (a, b)} | {t for a, b in coverage for t in (a, b)}
        self.edges: list[float] = []
        self.strategies: list[dict[str, Any]] = [dict(reviewed=complete, purposes=[])]
        for at in sorted(edges):
            purposes = {purpose for a, b, values in periods if a <= at < b for purpose in values}
            reviewed = complete or any(a <= at < b for a, b in coverage)
            strategy = dict(reviewed=reviewed, purposes=sorted(purposes))
            if strategy != self.strategies[-1]:
                self.edges.append(at.timestamp() * 1000)
                self.strategies.append(strategy)

        for span in self.pending:
            if span["evidence"].get("plan_id") == self.plan_id:
                self._resolve(span)
                self._save(span)
        self.pending.clear()

    def _resolve(self, span: dict[str, Any]) -> None:
        mode = span["evidence"]["mode"]
        index = bisect_right(self.edges, span["start"])
        span["evidence"] = dict(mode=mode, **self.strategies[index])
        span["changes"] = []
        while index < len(self.edges) and self.edges[index] < span["end"]:
            span["changes"].append((self.edges[index], dict(mode=mode, **self.strategies[index+1])))
            index += 1

    def _save(self, span: dict[str, Any]) -> bool:
        try:
            return self.store.save_ess_strategy(_key(span["start"]), span)
        except (sqlite3.Error, StorageUnavailable) as error:
            self.store.archive_error = f"ESS strategy archive unavailable ({type(error).__name__})"
            return False

    def record(self, command: Command, peak: dict[str, Any], enabled: bool, max_age: float) -> None:
        at = instant(command.at)
        until = at + timedelta(seconds=max_age)
        if command.valid_until is not None:
            until = min(until, instant(command.valid_until))
        tracking = command.plan_id and peak.get("ess_tracking") and command.plan_id == peak.get("plan_id")
        mode = "unknown"
        if enabled and until > at:
            if peak.get("ess_peak_override"):
                mode = "protection" if command.ess_kw > 0 else "paused"
            elif peak.get("unavailable"):
                mode = "restricted"
            elif tracking:
                mode = "tracking"
        start = at.timestamp() * 1000
        end = max(start, until.timestamp() * 1000)
        span: dict[str, Any] = dict(start=start, end=end, evidence=dict(mode=mode))
        if tracking and mode in ("tracking", "protection", "paused"):
            if command.plan_id == self.plan_id:
                self._resolve(span)
            else:
                span["evidence"]["plan_id"] = command.plan_id

        previous = self._recent[-1] if self._recent else None
        if previous and start < previous["start"]:
            return
        if (previous and previous["end"] >= start and previous["evidence"] == span["evidence"]
                and (not previous.get("changes") or previous["changes"][0][0] > start)):
            # Renew the existing expiry without adding another record or splitting on plan identity.
            span["start"] = previous["start"]
            if previous != span and self._save(span):
                previous.update(span)
            return
        if self._save(span):
            # Persist just the new boundary. Archive readers clip its predecessor the same way.
            if previous:
                previous["end"] = min(previous["end"], start)
            if "plan_id" in span["evidence"]:
                self.pending.append(span)
            self._recent.append(span)
            del self._recent[:-120]


def _parts(spans: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
    for span in spans:
        left, right, evidence = span["start"], span["end"], span["evidence"]
        for at, following in span.get("changes", ()):
            if at >= right:
                break
            yield dict(start=left, end=at, evidence=evidence)
            left, evidence = at, following
        yield dict(start=left, end=right, evidence=evidence)


def _commands(connection: Any, postgres: bool, start: datetime, end: datetime,
              deadline: float) -> Iterator[tuple[datetime, dict[str, Any]]]:
    # Legacy events are indexed by recording time. Use the controller clock for the actual window.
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
    """Read pre-upgrade intent only within its recorded validity."""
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
            if peak.get("ess_peak_override") is True or (
                command.get("reason") == "Direct P1 peak protection while household inputs are uncertain"
                and target > 0 and "protection_target_kw" in peak
            ):
                info = dict(mode="protection" if target > 0 else "paused", plan_id=plan)
            elif peak.get("ess_peak_override") is False and plan and peak.get("plan_id") == plan:
                info = dict(mode="tracking", plan_id=plan)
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


def _legacy(path: Path | Store, start: datetime, stop: datetime, age: timedelta) -> dict[str, Any]:
    deadline = monotonic() + 2
    postgres = isinstance(path, Store) and path.postgres
    spans = []
    identities = set()
    with read_history(path, 2) as connection:
        commands = _commands(connection, postgres, start - age, stop, deadline)
        for issued, until, intent in _windows(commands, age, stop):
            if until > max(start, issued):
                spans.append(dict(start=max(start, issued).timestamp() * 1000,
                                  end=until.timestamp() * 1000, evidence=intent))
                if intent.get("plan_id"):
                    identities.add(intent["plan_id"])
        return dict(spans=spans, reviews=_reviews(connection, identities, deadline))


def ess_history(path: Path | Store, start: datetime, stop: datetime, max_age_seconds: float) -> dict[str, Any]:
    if start >= stop:
        return {}
    spans: list[dict[str, Any]] = []
    result: dict[str, Any] = {"spans": []}
    try:
        left, right = start.timestamp() * 1000, stop.timestamp() * 1000
        with read_history(path, 2) as connection:
            previous = connection.execute(
                "SELECT key FROM state WHERE key>=? AND key<=? ORDER BY key DESC LIMIT 1",
                (PREFIX, _key(left))).fetchone()
            rows = connection.execute("SELECT value FROM state WHERE key>=? AND key<? ORDER BY key",
                                      (previous[0] if previous else PREFIX, _key(right)))
            for (value,) in rows:
                span = json.loads(value)
                if spans:
                    spans[-1]["end"] = min(spans[-1]["end"], span["start"])
                spans.append(span)
        # Never scan commands or detailed comparison reports for the new archive.
        if not previous:
            cutoff = start + timedelta(milliseconds=spans[0]["start"] - left) if spans else stop
            result = _legacy(path, start, cutoff, timedelta(seconds=max_age_seconds))
    except (TimeoutError, sqlite3.OperationalError, StorageUnavailable, KeyError, TypeError, ValueError) as error:
        # Legacy archive failure must not discard newer records or the independent power traces.
        result["unavailable"] = type(error).__name__
    for span in _parts(spans):
        span["start"] = max(left, span["start"])
        span["end"] = min(right, span["end"])
        if span["end"] <= span["start"]:
            continue
        last = result["spans"][-1] if result["spans"] else None
        if last and last["end"] == span["start"] and last["evidence"] == span["evidence"]:
            last["end"] = span["end"]
        else:
            result["spans"].append(span)
    return result
