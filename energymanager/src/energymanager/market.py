"""Isolated Elia capture and resumable Belgian-day reconciliation."""

from __future__ import annotations

import json
import logging
from collections.abc import Collection
from datetime import UTC, date, datetime, timedelta
from http.client import HTTPException
from importlib.resources import files
from threading import Event, Thread
from time import monotonic
from typing import Any
from urllib.error import HTTPError

from . import elia
from .postgres import PostgresSession
from .store import StorageUnavailable

LOG = logging.getLogger(__name__)
# Compare the last observation, not every past value. A -> B -> A is three revisions.
INSERT = """
INSERT INTO market_revisions(dataset, starts, area, minutes, batch, payload)
SELECT %s, incoming.starts, incoming.area, incoming.minutes, %s, incoming.payload
  FROM jsonb_to_recordset(%s::jsonb) AS incoming(starts timestamptz, area text, minutes int, payload jsonb)
  LEFT JOIN LATERAL (
      SELECT payload FROM market_revisions
       WHERE dataset=%s AND starts=incoming.starts AND area=incoming.area
       ORDER BY batch DESC LIMIT 1
  ) previous ON true
 WHERE previous.payload IS DISTINCT FROM incoming.payload
"""


def migrate(db: PostgresSession) -> None:
    with db:
        db.execute("SELECT pg_advisory_xact_lock(19940908, 2)")
        if not db.execute("SELECT to_regclass('energy_manager.market_batches')").fetchone()[0]:
            db.execute(files("energymanager").joinpath("migrations/market_v1.sql").read_text(encoding="utf-8"))
        # A previous process may have exited after commit, before acknowledging visibility.
        db.execute("UPDATE market_batches SET available_at=clock_timestamp() WHERE available_at IS NULL")


def save(db: PostgresSession, stream: str, day: date, capture: str,
         result: elia.Publication, retrieved: datetime) -> int:
    with db:
        db.execute("SELECT pg_advisory_xact_lock(19940908, 2)")
        batch = db.execute(
            "INSERT INTO market_batches(stream,dataset,delivery_day,capture,retrieved_at,missing,anomalies) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id",
            (stream, result.source, day, capture, retrieved, result.missing, result.anomalies)
        ).fetchone()[0]
        changed = db.execute(INSERT, (result.source, batch, json.dumps(result.rows, allow_nan=False),
                                      result.source)).rowcount
        if capture != "current":
            db.execute("UPDATE market_days SET checked_on=%s, missing=%s, anomalies=%s "
                       "WHERE stream=%s AND delivery_day=%s",
                       (retrieved.astimezone(elia.BRUSSELS).date(), result.missing, result.anomalies, stream, day))
    # Do not backdate an observation to the start of a slow write.
    db.execute("UPDATE market_batches SET available_at=clock_timestamp() WHERE available_at IS NULL")
    return int(changed)


def schedule(db: PostgresSession, today: date) -> None:
    for stream, first in elia.HISTORY.items():
        db.execute("INSERT INTO market_days(stream,delivery_day) "
                   "SELECT %s, %s::date - n FROM generate_series(1, %s::int) n ON CONFLICT DO NOTHING",
                   (stream, today, (today - first).days))


def next_day(db: PostgresSession, stream: str, today: date,
             deferred: Collection[date] = ()) -> tuple[date, str] | None:
    row = db.execute(
        "SELECT delivery_day, checked_on FROM market_days WHERE stream=%s AND delivery_day < %s "
        "AND delivery_day <> ALL(%s::date[]) "
        "AND (checked_on IS NULL OR (checked_on < %s AND (delivery_day >= %s OR missing > 0 OR anomalies > 0))) "
        "ORDER BY (delivery_day >= %s) DESC, (checked_on IS NULL) DESC, delivery_day DESC LIMIT 1",
        (stream, today, list(deferred), today, today - 7 * elia.DAY, today - 7 * elia.DAY)
    ).fetchone()
    return (row[0], "reconcile" if row[1] else "backfill") if row else None


def coverage(db: PostgresSession, stream: str) -> dict[str, Any]:
    total, done, gaps, anomalous = db.execute(
        "SELECT count(*),count(checked_on),coalesce(sum(missing),0),coalesce(sum(anomalies),0) "
        "FROM market_days WHERE stream=%s", (stream,)
    ).fetchone()
    # Use the leading dataset and time columns of the revision index, even on a multi-year archive.
    sources = {elia.dataset(stream, elia.SOLAR_CHANGE, True),
               elia.dataset(stream, elia.HISTORY[stream], False),
               elia.dataset(stream, elia.SOLAR_CHANGE, False)}
    spans = [db.execute("SELECT min(starts),max(starts) FROM market_revisions WHERE dataset=%s",
                        (source,)).fetchone() for source in sources]
    times = [t for span in spans for t in span if t]
    return dict(days=total, checked=done, pending=total - done, missing=gaps, anomalies=anomalous,
                earliest=min(times).isoformat() if times else None, latest=max(times).isoformat() if times else None)


class Collector:
    """Two independent connection/HTTP lanes. Control never waits for either lane."""

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn
        self.stop = Event()
        self.status: dict[str, Any] = {"price_verified": False}
        self.blocked_until = {"price": 0.0, "ods": 0.0}
        self.workers: list[Thread] = []

    def start(self) -> None:
        for live in (True, False):
            thread = Thread(target=self.run, args=(live,), name="Elia current" if live else "Elia history",
                            daemon=True)
            self.workers.append(thread)
            thread.start()

    def collect(self, db: PostgresSession, stream: str, day: date, capture: str) -> dict[str, Any]:
        source = elia.dataset(stream, day, capture == "current")
        raw = elia.fetch(elia.endpoint(source, day))
        retrieved = datetime.now(UTC)
        publication = elia.parse(source, day, raw)
        changed = save(db, stream, day, capture, publication, retrieved)
        state = "complete"
        if publication.missing or publication.anomalies:
            tomorrow = day > retrieved.astimezone(elia.BRUSSELS).date()
            state = "awaiting publication" if tomorrow and not publication.rows else "partial"
        return dict(dataset=source, day=str(day), last_success=retrieved.isoformat(),
                    state=state, changed=changed, missing=publication.missing, anomalies=publication.anomalies)

    def run(self, live: bool) -> None:
        lane = "current" if live else "history"
        db = PostgresSession(self.dsn, 8)
        initialized = False
        scheduled = None
        jobs = (["tomorrow"] if live else []) + list(elia.HISTORY)
        due = dict.fromkeys(jobs, 0.0)
        failures = dict.fromkeys(jobs, 0)
        deferred: dict[str, dict[date, float]] = {job: {} for job in jobs}

        def host(job: str) -> str:
            return "price" if job in ("price", "tomorrow") else "ods"

        def eligible(job: str) -> float:
            return max(self.blocked_until[host(job)], due[job])

        try:
            while not self.stop.is_set():
                job = min(jobs, key=eligible)
                wait = eligible(job) - monotonic()
                if wait > 0:
                    self.stop.wait(min(wait, 900))
                    continue
                stream = "price" if job == "tomorrow" else job
                key = f"{lane}_{job}"
                now = datetime.now(UTC)
                today = now.astimezone(elia.BRUSSELS).date()
                previous = self.status.get(key, {})
                self.status[key] = {**previous, "attempt": now.isoformat(), "state": "checking"}
                task: tuple[date, str] | None = None
                try:
                    if not initialized:
                        migrate(db)
                        initialized = True
                    if live:
                        task = (today + elia.DAY if job == "tomorrow" else today, "current")
                    else:
                        if scheduled != today:
                            schedule(db, today)
                            scheduled = today
                        deferred[job] = {d: until for d, until in deferred[job].items() if until > monotonic()}
                        task = next_day(db, stream, today, deferred[job])
                    if task:
                        details = self.collect(db, stream, *task)
                    else:
                        details = {k: v for k, v in previous.items() if k in ("last_success", "day", "dataset")}
                        details["state"] = "retry pending" if deferred[job] else "up to date"
                    if not live:
                        details["coverage"] = coverage(db, stream)
                        details["deferred_days"] = len(deferred[job])
                        self.status["archive_bytes"] = db.execute(
                            "SELECT pg_total_relation_size('energy_manager.market_revisions') + "
                            "pg_total_relation_size('energy_manager.market_batches')"
                        ).fetchone()[0]
                    self.status[key] = {"attempt": now.isoformat(), **details}
                    failures[job] = 0
                    due[job] = monotonic() + (900 if live or not task else 0)
                except (StorageUnavailable, OSError, HTTPException, ValueError, TypeError, KeyError,
                        AttributeError, OverflowError, elia.RateLimit) as exc:
                    failures[job] += 1
                    delay = min(3600, 30 * 2 ** min(7, failures[job] - 1))
                    if isinstance(exc, elia.RateLimit):
                        delay = min(exc.seconds, 86400 * 365)
                        self.blocked_until[host(job)] = monotonic() + delay
                    elif not live and task and isinstance(exc, (ValueError, KeyError, TypeError, HTTPError)):
                        # A single malformed day must not strand all earlier history.
                        deferred[job][task[0]] = monotonic() + 3600
                    if isinstance(exc, (StorageUnavailable, TimeoutError)):
                        db.close()
                        initialized = False
                    error = f"HTTP {exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__
                    LOG.warning("Elia %s failed (%s), retry in %d s", key, error, delay)
                    self.status[key] = {**self.status[key], "state": "retry", "error": error,
                                        "failed_day": str(task[0]) if task else None,
                                        "retry_at": (datetime.now(UTC) + timedelta(seconds=delay)).isoformat()}
                    due[job] = monotonic() + delay
                # At most 720 history requests/hour. Never queue history on the current lane.
                self.stop.wait(1 if live else 5)
        finally:
            db.close()
