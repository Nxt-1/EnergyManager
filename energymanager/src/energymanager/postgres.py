"""Shared PostgreSQL persistence. Recorder keeps ownership of the source readings."""

from __future__ import annotations

import json
import logging
import sys
from hashlib import sha256
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import psycopg
from psycopg import errors
from psycopg.rows import dict_row, tuple_row

from . import __version__
from .domain import Snapshot, encode, instant, json_data
from .load_forecast import LoadSample
from .store import STATE_UPSERT, StorageUnavailable, Store, StoreConnection


if TYPE_CHECKING:
    from .market import Collector

SCHEMA_VERSION = 1
EVIDENCE_VERSION = 1
ARCHIVE_TIMEOUT = 2
ARCHIVE_CAPACITY = 4096
ArchiveRecord = tuple[datetime, str, str, datetime | None, UUID]

@dataclass(frozen=True)
class RuntimeState:
    key: str
    value: str


class PostgresSession:
    def __init__(self, dsn: str, timeout: float, *, readonly: bool = False) -> None:
        self._dsn = dsn
        self.timeout = timeout
        self.readonly = readonly
        self._connection: psycopg.Connection[Any] | None = None
        self._transaction: Any = None

    def connect(self) -> psycopg.Connection[Any]:
        if self._connection is None or self._connection.closed:
            self._connection = psycopg.connect(
                self._dsn,
                autocommit=True,
                connect_timeout=2,
                options=(
                    "-c search_path=pg_catalog,energy_manager,pg_temp -c timezone=UTC "
                    f"-c statement_timeout={max(1, int(self.timeout * 1000))} -c lock_timeout=500"
                ),
                application_name="EnergyManager",
            )
        return self._connection

    @contextmanager
    def report_failure(self) -> Iterator[None]:
        try:
            yield
        except errors.QueryCanceled as exc:
            if self.readonly:
                raise TimeoutError("PostgreSQL history read exceeded its time budget") from exc
            raise StorageUnavailable("PostgreSQL write exceeded its time budget") from exc
        except psycopg.Error as exc:
            # Driver errors can contain connection parameters or historical payloads.
            raise StorageUnavailable(f"PostgreSQL operation failed ({exc.sqlstate or type(exc).__name__})") from exc

    def execute(self, statement: str, parameters: tuple[Any, ...] = ()) -> Any:
        with self.report_failure():
            return self.connect().execute(statement.replace("?", "%s"), parameters or None)

    def executemany(self, statement: str, parameters: Iterable[tuple[Any, ...]]) -> None:
        with self.report_failure(), self.connect().cursor() as cursor:
            cursor.executemany(statement.replace("?", "%s"), parameters)

    @contextmanager
    def stream(self, statement: str, parameters: tuple[Any, ...] = (),
               *, mapping: bool = False) -> Iterator[Any]:
        with self.report_failure(), self.connect().cursor(
            name=f"em_{uuid4().hex}", row_factory=dict_row if mapping else tuple_row
        ) as cursor:
            cursor.itersize = 256
            cursor.execute(statement.replace("?", "%s"), parameters or None)
            yield cursor

    def __enter__(self) -> PostgresSession:
        with self.report_failure():
            connection = self.connect()
            transaction = connection.transaction()
            transaction.__enter__()
            try:
                if self.readonly:
                    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            except BaseException:
                transaction.__exit__(*sys.exc_info())
                raise
            self._transaction = transaction
            return self

    def __exit__(self, *exc: Any) -> None:
        try:
            with self.report_failure():
                self._transaction.__exit__(*exc)
        finally:
            self._transaction = None

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()


class PostgresStore(Store):
    postgres = True
    activation_query = (
        "SELECT d.digest,d.snapshot,d.result,d.result FROM decisions d "
        "JOIN accepted_decision s ON s.decision_id=d.id WHERE d.id=? AND d.disposition='accepted'"
    )
    recording_order = "recording_order"
    connection: PostgresSession

    def __init__(self, dsn: str, local_path: Path) -> None:
        self.path = local_path.resolve()
        self._dsn = dsn
        self.connection = PostgresSession(dsn, ARCHIVE_TIMEOUT)
        try:
            with self.connection:
                # Only serialize migrations of this application's own schema.
                self.connection.execute("SELECT pg_advisory_xact_lock(19940908, 1)")
                version_table = self.connection.execute(
                    "SELECT to_regclass('energy_manager.storage_version')"
                ).fetchone()[0]
                if version_table is None:
                    migration = files("energymanager").joinpath("migrations/postgresql_v1.sql").read_text(
                        encoding="utf-8"
                    )
                    self.connection.execute(migration)
                versions = self.connection.execute(
                    "SELECT version FROM energy_manager.storage_version ORDER BY version"
                ).fetchall()
                if versions != [(SCHEMA_VERSION,)]:
                    raise StorageUnavailable("Unsupported EnergyManager PostgreSQL schema version")
        except BaseException:
            self.connection.close()
            raise
        self.market: Collector | None = None
        self.archive_error: str | None = None
        self._archive: Queue[ArchiveRecord | RuntimeState] = Queue(ARCHIVE_CAPACITY)
        self._stop = Event()
        self._last_measurement: tuple[str, str] | None = None
        self._last_intent: tuple[str, tuple[Any, ...]] | None = None
        self._writer = Thread(target=self._write_archive, daemon=True, name="EnergyManager archive")
        self._writer.start()
        # A first-time build on a large installation must not delay startup or block inserts.
        Thread(target=self._index_observations, daemon=True, name="EnergyManager history index").start()

    def enable_market(self) -> None:
        from .market import Collector
        self.market = Collector(self._dsn)

    def _index_observations(self) -> None:
        connection = PostgresSession(self._dsn, 1800)
        try:
            connection.execute(
                "CREATE INDEX CONCURRENTLY IF NOT EXISTS manual_observations "
                "ON energy_manager.events(sequence) WHERE kind='observed'"
            )
        except StorageUnavailable as exc:
            # The index is optional. Time-bounded reads remain correct without it.
            logging.getLogger(__name__).warning("Could not index manual observations: %s", exc)
        finally:
            connection.close()

    @contextmanager
    def history(self, timeout: float) -> Iterator[PostgresSession]:
        connection = PostgresSession(self._dsn, timeout, readonly=True)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def close(self) -> None:
        if self.market:
            self.market.stop.set()
        self._stop.set()
        self._writer.join(timeout=ARCHIVE_TIMEOUT + 1)
        if self._writer.is_alive() or not self._archive.empty():
            self.archive_error = "PostgreSQL archive did not finish before shutdown"
        self.connection.close()

    def get(self, key: str, default: Any = None) -> Any:
        if key != "accepted":
            return super().get(key, default)
        row = self.connection.execute(
            "SELECT d.result FROM accepted_decision s JOIN decisions d ON d.id=s.decision_id"
        ).fetchone()
        return json.loads(row[0]) if row else default

    def load_samples(self, since: datetime) -> tuple[LoadSample, ...]:
        with self.history(10) as connection:
            rows = connection.execute(
                "SELECT at,power_w FROM load_samples WHERE at>=? ORDER BY at", (since.timestamp(),)
            )
            return tuple(LoadSample(datetime.fromtimestamp(at, UTC), power) for at, power in rows)

    def archive_rows(self, statement: str, parameters: tuple[Any, ...] = ()) -> list[Any]:
        with self.history(5) as connection:
            return connection.execute(statement, parameters).fetchall()

    def save_ev_learning(self, key: str, state: dict[str, Any]) -> None:
        connection = PostgresSession(self._dsn, ARCHIVE_TIMEOUT)
        try:
            connection.execute(STATE_UPSERT, (key, encode(state)))
        finally:
            connection.close()

    def recorder_state_at(self, entity: str, at: datetime) -> dict[str, Any] | None:
        rows = self.archive_rows(
            "SELECT s.state, s.last_updated_ts, s.last_changed_ts, a.shared_attrs "
            "FROM ha_recorder.states_meta m JOIN ha_recorder.states s USING (metadata_id) "
            "LEFT JOIN ha_recorder.state_attributes a USING (attributes_id) "
            "WHERE m.entity_id=? AND s.last_updated_ts<=? "
            "ORDER BY s.last_updated_ts DESC,s.state_id DESC LIMIT 1",
            (entity, at.timestamp()),
        )
        if not rows:
            return None
        state, updated, changed, attributes = rows[0]
        return {
            "entity_id": entity, "state": state,
            "last_updated": datetime.fromtimestamp(updated, UTC).isoformat(),
            "last_changed": datetime.fromtimestamp(changed if changed is not None else updated, UTC).isoformat(),
            "attributes": json.loads(attributes) if attributes else {},
        }

    def record_load(self, sample: LoadSample) -> None:
        connection = PostgresSession(self._dsn, ARCHIVE_TIMEOUT)
        try:
            connection.execute("INSERT INTO load_samples VALUES (?,?) ON CONFLICT DO NOTHING",
                               (sample.observed_at_utc.timestamp(), sample.power_w))
        finally:
            connection.close()

    def record_background(self, sample: tuple[float, float, float | None, float | None, str, str]) -> None:
        connection = PostgresSession(self._dsn, ARCHIVE_TIMEOUT)
        try:
            connection.execute("INSERT INTO background_samples VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING", sample)
        finally:
            connection.close()

    @contextmanager
    def decision_writer(self, timeout: float) -> Iterator[PostgresSession]:
        connection = PostgresSession(self._dsn, timeout)
        try:
            yield connection
        finally:
            connection.close()

    def _record(
        self, connection: StoreConnection, snapshot: Snapshot | None, result: dict[str, Any], disposition: str,
        require_authority: Callable[[], None] | None = None,
    ) -> None:
        if snapshot is None and disposition != "failed":
            raise ValueError("Only a failed attempt may lack a snapshot")
        digest = snapshot.digest if snapshot is not None else sha256(b"null").hexdigest()
        decision = (
            result["id"], datetime.now(UTC), disposition, digest, encode(snapshot), encode(result),
            6 if result.get("format")==6 else EVIDENCE_VERSION, __version__,
        )
        if require_authority:
            require_authority()
        with connection:
            if disposition=="accepted" and result.get("format")==6 and not result.get("activation"):
                raise ValueError("V6 requires an archived activation")
            if disposition == "accepted" and "activation" in result:
                self.require_archived_candidate(connection, snapshot, result)
            if snapshot is not None and not connection.execute("SELECT 1 FROM forecasts WHERE id=?", (snapshot.forecast_id,)).fetchone():
                # Offline and legacy inputs can reach the planner without an independent issuance.
                # This fallback labels exactly the forecast intervals frozen into that decision.
                self._insert_forecast(connection, {
                    "revision": snapshot.forecast_id,
                    "issued_at": snapshot.forecast_at,
                    "provenance": snapshot.provenance,
                    "intervals": json_data(snapshot.intervals),
                    "source": "decision_snapshot",
                })
            recorded = connection.execute(
                "INSERT INTO decisions(id,at,disposition,digest,snapshot,result,evidence_version,producer_version) "
                "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT (id) DO NOTHING RETURNING id",
                decision,
            ).fetchone()
            if not recorded:
                previous = connection.execute(
                    "SELECT disposition,digest,result FROM decisions WHERE id=?", (result["id"],)
                ).fetchone()
                if previous != (disposition, digest, decision[5]):
                    raise ValueError("Decision identity was reused for different evidence")
                if require_authority:
                    require_authority()
                return
            if require_authority:
                require_authority()
            if disposition == "accepted":
                connection.execute(
                    "INSERT INTO accepted_decision VALUES (true,?) "
                    "ON CONFLICT(singleton) DO UPDATE SET decision_id=excluded.decision_id",
                    (result["id"],),
                )
            if require_authority:
                require_authority()

    def record_forecast(self, forecast: dict[str, Any]) -> None:
        connection = PostgresSession(self._dsn, ARCHIVE_TIMEOUT)
        try:
            self._insert_forecast(connection, {**forecast, "source": "forecast_issuance"})
        finally:
            connection.close()

    @staticmethod
    def _insert_forecast(connection: StoreConnection, forecast: dict[str, Any]) -> None:
        connection.execute(
            "INSERT INTO forecasts VALUES (?,?,?,?::jsonb,?,?) ON CONFLICT (id) DO NOTHING",
            (forecast["revision"], instant(forecast["issued_at"]), forecast["provenance"],
             encode(forecast), EVIDENCE_VERSION, __version__),
        )

    def event(self, kind: str, body: Any) -> None:
        self._enqueue(kind, body, instant(body["at"]) if kind == "measurement" else None)

    def save_ess_strategy(self, key: str, span: dict[str, Any]) -> bool:
        return self._queue(RuntimeState(key, encode(span)))

    def save_ev_task(self, task: Any) -> bool:
        return self._queue(RuntimeState("ev_task", encode(task)))

    def save_ess_reserve_use(self, used_at: str | None) -> bool:
        return self._queue(RuntimeState("ess_reserve_used_at", encode(used_at)))

    def save_required_work(self, reference: dict[str, Any] | None) -> bool:
        return self._queue(RuntimeState("ev_required_work", encode(reference)))

    def save_ev_progress(self, state: dict[str, Any]) -> bool:
        return self._queue(RuntimeState("ev_progress", encode(state)))

    def archive_control(self, kind: str, command: dict[str, Any], measurement: dict[str, Any]) -> None:
        self.archive_intent(kind, command)
        identity = (measurement["at"], measurement["quality"])
        if identity != self._last_measurement and self._enqueue("measurement", measurement, instant(identity[0])):
            self._last_measurement = identity

    def archive_intent(self, kind: str, command: dict[str, Any]) -> None:
        intent = (kind, tuple(command[key] for key in (
            "generation", "plan_id", "ev_kw", "ess_kw", "phases", "current_a", "peak_limit_kw",
            "reason", "prepare_phase", "replan", "target_kwh",
        )))
        if intent != self._last_intent and self._enqueue(kind, command):
            self._last_intent = intent

    def _enqueue(self, kind: str, body: Any, observed_at: datetime | None = None) -> bool:
        identity = uuid5(NAMESPACE_URL, f"energymanager:observation:{observed_at.isoformat()}") if observed_at else uuid4()
        return self._queue((datetime.now(UTC), kind, encode(body), observed_at, identity))

    def _queue(self, record: ArchiveRecord | RuntimeState) -> bool:
        try:
            self._archive.put_nowait(record)
        except Full:
            self.archive_error = "PostgreSQL archive backlog filled. Some new events were not recorded."
            return False
        return True

    def _write_archive(self) -> None:
        connection = PostgresSession(self._dsn, ARCHIVE_TIMEOUT)
        batch: list[ArchiveRecord | RuntimeState] = []
        try:
            while not self._stop.is_set() or batch or not self._archive.empty():
                if not batch:
                    try:
                        batch.append(self._archive.get(timeout=0.2))
                    except Empty:
                        continue
                    while len(batch) < 128:
                        try:
                            batch.append(self._archive.get_nowait())
                        except Empty:
                            break
                try:
                    with connection:
                        records = [record for record in batch if not isinstance(record, RuntimeState)]
                        if records:
                            connection.executemany(
                                "INSERT INTO events(at,kind,body,observed_at,archive_id) VALUES (?,?,?,?,?) "
                                "ON CONFLICT (archive_id) DO UPDATE SET body=excluded.body "
                                "WHERE events.kind='measurement' "
                                "AND COALESCE(events.body::jsonb ->> 'quality', '') NOT IN ('measured','SYNTHETIC') "
                                "AND excluded.body::jsonb ->> 'quality' IN ('measured','SYNTHETIC')",
                                records,
                            )
                        states = {record.key: record.value for record in batch if isinstance(record, RuntimeState)}
                        if states:
                            connection.executemany(STATE_UPSERT, states.items())
                except (StorageUnavailable, TimeoutError) as exc:
                    if self._stop.is_set():
                        self.archive_error = f"PostgreSQL archive stopped with uncommitted events ({exc})"
                        return
                    if self.archive_error is None:
                        self.archive_error = str(exc)
                    self._stop.wait(0.3)
                    continue
                batch.clear()
                if self.archive_error and not self.archive_error.startswith("PostgreSQL archive backlog filled"):
                    self.archive_error = None
        finally:
            connection.close()
