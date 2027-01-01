"""Append-only decision evidence and transactional current household state."""

from __future__ import annotations

import json
import logging
from hashlib import sha256
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread
from time import monotonic
from typing import TYPE_CHECKING, Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from . import __version__
from .credentials import Credentials
from .domain import Snapshot, encode, instant, json_data
from .load_forecast import LoadSample
from .postgres import PostgresSession, StorageUnavailable as StorageUnavailable

if TYPE_CHECKING:
    from .market import Collector

SCHEMA_VERSION = 1
EVIDENCE_VERSION = 1
ARCHIVE_TIMEOUT = 2
ARCHIVE_CAPACITY = 4096
ArchiveRecord = tuple[datetime, str, str, datetime | None, UUID]
STATE_UPSERT = "INSERT INTO state VALUES (%s,%s) ON CONFLICT(key) DO UPDATE SET value=excluded.value"


class AdoptionExpired(RuntimeError):
    """The transaction lost its authority before committing an accepted decision."""


@dataclass(frozen=True)
class RuntimeState:
    key: str
    value: str


class Store:
    activation_query = (
        "SELECT d.digest,d.snapshot,d.result FROM decisions d "
        "JOIN accepted_decision s ON s.decision_id=d.id WHERE d.id=%s AND d.disposition='accepted'"
    )

    def __init__(self, dsn: str, directory: Path, *, demo: bool = False,
                 on_disconnect: Callable[[], None] | None = None, credentials: Credentials | None = None) -> None:
        if not dsn.strip():
            raise StorageUnavailable("PostgreSQL connection has not been configured")
        self.directory = directory.resolve()
        self._on_disconnect = on_disconnect
        self._stop = Event()
        self._dsn = dsn
        self.connection = PostgresSession(dsn, ARCHIVE_TIMEOUT, on_disconnect=on_disconnect)
        try:
            with self.connection:
                name = self.connection.execute("SELECT current_database()").fetchone()[0]
                reserved = name == "energymanager_demo" or name.startswith("energymanager_demo_")
                if reserved != demo:
                    raise StorageUnavailable("Use a separate energymanager_demo database for demo mode only.")
                # Only serialize migrations of this application's own schema.
                self.connection.execute("SELECT pg_advisory_xact_lock(19940908, 1)")
                version_table = self.connection.execute(
                    "SELECT to_regclass('energy_manager.storage_version')"
                ).fetchone()[0]
                if version_table is None:
                    migration = files("energymanager").joinpath("migrations/postgresql_v1.sql").read_text(
                        encoding="utf-8"
                    )
                    if demo:
                        # The demo database has no HA Recorder. Its SQL function is never used.
                        self.connection.execute("SET LOCAL check_function_bodies = off")
                    self.connection.execute(migration)
                versions = self.connection.execute(
                    "SELECT version FROM energy_manager.storage_version ORDER BY version"
                ).fetchall()
                if versions != [(SCHEMA_VERSION,)]:
                    raise StorageUnavailable("Unsupported EnergyManager PostgreSQL schema version")
                # A read-only replica can return a saved On request. Require write access before loading it.
                self.connection.execute("UPDATE energy_manager.state SET value=value WHERE FALSE")
                self.credentials = credentials or Credentials(self.directory, defer_creation=True)
                self._migrate_calendar()
        except BaseException:
            self.connection.close()
            raise
        self.market: Collector | None = None
        self.archive_error: str | None = None
        self._archive: Queue[ArchiveRecord | RuntimeState | None] = Queue(ARCHIVE_CAPACITY)
        self._last_measurement: tuple[str, str] | None = None
        self._last_intent: tuple[str, tuple[Any, ...]] | None = None
        self._writer = Thread(target=self._write_archive, daemon=True, name="EnergyManager archive")
        self._writer.start()
        # A first-time build on a large installation must not delay startup or block inserts.
        Thread(target=self._index_observations, daemon=True, name="EnergyManager history index").start()

    def _migrate_calendar(self) -> None:
        # A new database must not inherit another calendar's authorization.
        binding = self.get("calendar_credential_id")
        if not binding:
            binding = uuid4().hex
            self.connection.execute(STATE_UPSERT, ("calendar_credential_id", encode(binding)))
        self.calendar_key = "oauth:" + binding
        self.channel_key = "push:" + binding
        oauth = self.get("calendar_oauth_private")
        if oauth is not None:
            self.credentials.put(self.calendar_key, oauth)
            self.connection.execute("DELETE FROM state WHERE key='calendar_oauth_private'")
        trips = self.get("trip_calendar_v1", {})
        clean = self.calendar_state(trips)
        if clean != trips:
            self.connection.execute(STATE_UPSERT, ("trip_calendar_v1", encode(clean)))

    def calendar_state(self, data: dict[str, Any]) -> dict[str, Any]:
        """Only channel metadata is needed in PostgreSQL, including for retirement."""
        clean = data.copy()
        if channel := data.get("channel"):
            if token := channel.get("token"):
                self.credentials.put(self.channel_key, {"id": channel["id"], "token": token})
            clean["channel"] = {k: v for k, v in channel.items() if k != "token"}
        if retired := data.get("retired_channels"):
            clean["retired_channels"] = {
                identity: {k: v for k, v in old.items() if k != "token"} for identity, old in retired.items()
            }
        return clean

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
        connection = PostgresSession(self._dsn, timeout, readonly=True, on_disconnect=self._on_disconnect)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def close(self) -> None:
        if self._stop.is_set():
            return
        if self.market:
            self.market.stop.set()
        self._stop.set()
        try:
            self._archive.put_nowait(None)
        except Full:
            pass  # The writer is already awake.
        self._writer.join(timeout=ARCHIVE_TIMEOUT + 1)
        if self._writer.is_alive() or not self._archive.empty():
            self.archive_error = "PostgreSQL archive did not finish before shutdown"
        self.connection.close()

    def get(self, key: str, default: Any = None) -> Any:
        if key != "accepted":
            row = self.connection.execute("SELECT value FROM state WHERE key=%s", (key,)).fetchone()
            return json.loads(row[0]) if row else default
        row = self.connection.execute(
            "SELECT d.result FROM accepted_decision s JOIN decisions d ON d.id=s.decision_id"
        ).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key: str, value: Any) -> None:
        with self.connection:
            self.connection.execute(STATE_UPSERT, (key, encode(value)))

    def put_states(self, values: dict[str, Any]) -> None:
        """Commit related current-state records as one crash-recoverable mutation."""
        encoded = [(key, encode(value)) for key, value in values.items()]
        with self.connection:
            self.connection.executemany(STATE_UPSERT, encoded)

    def recordings(self, mode: str, predicate: str, parameters: tuple[Any, ...], limit: int) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            f"SELECT body FROM appliance_recordings WHERE mode=%s AND ({predicate}) "
            "ORDER BY recording_order DESC LIMIT %s",
            (mode, *parameters, limit),
        )
        return [json.loads(row[0]) for row in rows]

    def save_recording(self, mode: str, recording: dict[str, Any], settings: tuple[str, Any] | None,
                       sample: tuple[float, float | None, str | None] | None) -> None:
        identity = recording["id"]
        with self.connection:
            if settings is not None:
                self.connection.execute(STATE_UPSERT, (settings[0], encode(settings[1])))
            self.connection.execute(
                "INSERT INTO appliance_recordings(id,mode,status,body) VALUES (%s,%s,%s,%s) "
                "ON CONFLICT(id) DO UPDATE SET status=excluded.status,body=excluded.body",
                (identity, mode, recording["status"], encode(recording)),
            )
            if sample is not None:
                self.connection.execute(
                    "INSERT INTO appliance_samples(recording_id,at,power_w,error) VALUES (%s,%s,%s,%s)",
                    (identity, *sample),
                )

    def delete_recording(self, identity: str, mode: str, settings: tuple[str, Any]) -> None:
        with self.connection:
            self.connection.execute("DELETE FROM appliance_samples WHERE recording_id=%s", (identity,))
            self.connection.execute("DELETE FROM appliance_recordings WHERE id=%s AND mode=%s", (identity, mode))
            self.connection.execute(STATE_UPSERT, (settings[0], encode(settings[1])))

    def recording_samples(self, identity: str) -> list[tuple[float, float | None, str | None]]:
        with self.history(5) as history:
            return history.execute(
                "SELECT at,power_w,error FROM appliance_samples WHERE recording_id=%s ORDER BY at", (identity,)
            ).fetchall()

    def load_samples(self, since: datetime) -> tuple[LoadSample, ...]:
        with self.history(10) as connection:
            rows = connection.execute(
                "SELECT at,power_w FROM load_samples WHERE at>=%s ORDER BY at", (since.timestamp(),)
            )
            return tuple(LoadSample(datetime.fromtimestamp(at, UTC), power) for at, power in rows)

    def archive_rows(self, statement: str, parameters: tuple[Any, ...] = ()) -> list[Any]:
        with self.history(5) as connection:
            return connection.execute(statement, parameters).fetchall()

    def save_ev_learning(self, key: str, state: dict[str, Any]) -> None:
        connection = PostgresSession(self._dsn, ARCHIVE_TIMEOUT, on_disconnect=self._on_disconnect)
        try:
            connection.execute(STATE_UPSERT, (key, encode(state)))
        finally:
            connection.close()

    def recorder_state_at(self, entity: str, at: datetime) -> dict[str, Any] | None:
        rows = self.archive_rows(
            "SELECT s.state, s.last_updated_ts, s.last_changed_ts, a.shared_attrs "
            "FROM ha_recorder.states_meta m JOIN ha_recorder.states s USING (metadata_id) "
            "LEFT JOIN ha_recorder.state_attributes a USING (attributes_id) "
            "WHERE m.entity_id=%s AND s.last_updated_ts<=%s "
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
        connection = PostgresSession(self._dsn, ARCHIVE_TIMEOUT, on_disconnect=self._on_disconnect)
        try:
            connection.execute("INSERT INTO load_samples VALUES (%s,%s) ON CONFLICT DO NOTHING",
                               (sample.observed_at_utc.timestamp(), sample.power_w))
        finally:
            connection.close()

    def record_background(self, sample: tuple[float, float, float | None, float | None, str, str]) -> None:
        connection = PostgresSession(self._dsn, ARCHIVE_TIMEOUT, on_disconnect=self._on_disconnect)
        try:
            connection.execute("INSERT INTO background_samples VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING", sample)
        finally:
            connection.close()

    @contextmanager
    def decision_writer(self, timeout: float) -> Iterator[PostgresSession]:
        connection = PostgresSession(self._dsn, timeout, on_disconnect=self._on_disconnect)
        try:
            yield connection
        finally:
            connection.close()

    def events(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.archive_rows(
            "SELECT at,kind,body FROM events ORDER BY sequence DESC LIMIT %s", (min(1000, max(1, limit)),)
        )
        return [{"at": row[0].isoformat(), "kind": row[1], "body": json.loads(row[2])} for row in rows]

    def save_ev_incident(self, incident: dict[str, Any]) -> None:
        body = encode(incident)
        with self.connection:
            self.connection.execute("INSERT INTO ev_incidents VALUES (%s,%s,%s) "
                                    "ON CONFLICT(id) DO UPDATE SET detected_at=excluded.detected_at, body=excluded.body",
                                    (incident["id"], incident["detected_at"], body))
            self.connection.execute(STATE_UPSERT, ("ev_incident", body))
            self.connection.execute("INSERT INTO events(at,kind,body) VALUES (%s,'ev_incident',%s)",
                                    (datetime.now(UTC).isoformat(), body))

    def ev_incidents(self) -> list[dict[str, Any]]:
        rows = self.archive_rows("SELECT body FROM ev_incidents ORDER BY detected_at DESC LIMIT 20")
        return [json.loads(row[0]) for row in rows]

    def ev_incident(self, identity: str) -> dict[str, Any] | None:
        rows = self.archive_rows("SELECT body FROM ev_incidents WHERE id=%s", (identity,))
        return json.loads(rows[0][0]) if rows else None

    def record(self, snapshot: Any, result: dict[str, Any], disposition: str) -> None:
        self._record(self.connection, snapshot, result, disposition)

    def _record(
        self, connection: PostgresSession, snapshot: Snapshot | None, result: dict[str, Any], disposition: str,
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
            if snapshot is not None and not connection.execute("SELECT 1 FROM forecasts WHERE id=%s", (snapshot.forecast_id,)).fetchone():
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
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING RETURNING id",
                decision,
            ).fetchone()
            if not recorded:
                previous = connection.execute(
                    "SELECT disposition,digest,result FROM decisions WHERE id=%s", (result["id"],)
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
                    "INSERT INTO accepted_decision VALUES (true,%s) "
                    "ON CONFLICT(singleton) DO UPDATE SET decision_id=excluded.decision_id",
                    (result["id"],),
                )
            if require_authority:
                require_authority()

    def record_admission(
        self, snapshot: Any, result: dict[str, Any], deadline: float, current: Callable[[], bool],
    ) -> str:
        def require_authority() -> None:
            if monotonic() >= deadline or not current():
                raise AdoptionExpired

        try:
            require_authority()
            with self.decision_writer(timeout=max(.001, min(.5, deadline - monotonic()))) as connection:
                self._record(connection, snapshot, result, "adoption_candidate", require_authority)
            if monotonic() >= deadline:
                return "expired"
            return "adoption_candidate" if current() else "rejected_stale"
        except (AdoptionExpired, StorageUnavailable) as exc:
            expired = monotonic() >= deadline
            if isinstance(exc, StorageUnavailable) and not expired:
                raise
            disposition = "expired" if expired else "rejected_stale"
            with self.decision_writer(timeout=2.) as connection:
                self._record(connection, snapshot, result, disposition)
            return disposition

    @staticmethod
    def require_archived_candidate(connection: PostgresSession, snapshot: Any, result: dict[str, Any]) -> None:
        activation = result["activation"]
        found = connection.execute(
            "SELECT digest,disposition,result FROM decisions WHERE id=%s", (activation["candidate_id"],),
        ).fetchone()
        if found is None or found[:2] != (snapshot.digest, "adoption_candidate"):
            raise ValueError("Activation must refer to an archived candidate for this snapshot")
        candidate = json.loads(found[2])
        transient={"id","candidate_for","execution_admission","admission","adopted_at","publication_at","execution_context","activation"}
        def immutable(row:dict[str,Any])->str:
            return encode({k:v for k,v in row.items() if k not in transient})
        if (candidate.get("candidate_for")!=result["id"] or result.get("format")!=6
                or result.get("request_id")!=activation["request_id"] or immutable(candidate)!=immutable(result)):
            raise ValueError("Activation changed the archived candidate identity or trajectory")

    def activate_admission(self, snapshot: Any, result: dict[str, Any], current: Callable[[], bool]) -> bool:
        """Commit explicit application authority and the recovery pointer together."""
        def require_current() -> None:
            if not current():
                raise AdoptionExpired

        try:
            with self.decision_writer(timeout=.5) as connection:
                self._record(connection, snapshot, result, "accepted", require_current)
        except AdoptionExpired:
            return False
        return True

    def decisions(self, limit: int = 30) -> list[dict[str, Any]]:
        rows = self.archive_rows(
            "SELECT id,at,disposition,digest,result FROM decisions ORDER BY at DESC LIMIT %s",
            (min(100, max(1, limit)),),
        )
        entries = []
        for row in rows:
            result = json.loads(row[4])
            entries.append({
                "id": row[0],
                "at": row[1].isoformat(),
                "disposition": row[2],
                "digest": row[3],
                "summary": result.get("summary", {}),
                "status": result.get("status"),
                "reason": (result.get("publication_errors") or [result.get("reason")])[0],
                "seconds": result.get("seconds"),
            })
        return entries

    # Read history and the current activation pointer in one statement. An
    # accepted row remains in history after the pointer has moved elsewhere.
    def activation_matches(self, digest: str, expected: dict[str, Any]) -> bool:
        try:
            with self.history(5.) as connection:
                row = connection.execute(self.activation_query, (expected["id"],)).fetchone()
            return bool(
                row and row[0] == digest and sha256(row[1].encode()).hexdigest() == digest
                and json.loads(row[2]) == expected
            )
        except (ValueError, TypeError) as exc:
            raise StorageUnavailable("Cannot confirm current activation") from exc

    def decision(self, identity: str) -> dict[str, Any] | None:
        with self.history(5) as connection:
            row = connection.execute(
                "SELECT digest,snapshot,result,disposition,at FROM decisions WHERE id=%s", (identity,)
            ).fetchone()
        if row is None:
            return None
        snapshot_text = row[1]
        if sha256(snapshot_text.encode()).hexdigest() != row[0]:
            raise ValueError("Decision snapshot checksum mismatch")
        return {
            "digest": row[0],
            "snapshot": json.loads(snapshot_text),
            "result": json.loads(row[2]),
            "disposition": row[3],
            "at": row[4].isoformat(),
        }

    def record_forecast(self, forecast: dict[str, Any]) -> None:
        connection = PostgresSession(self._dsn, ARCHIVE_TIMEOUT, on_disconnect=self._on_disconnect)
        try:
            self._insert_forecast(connection, {**forecast, "source": "forecast_issuance"})
        finally:
            connection.close()

    @staticmethod
    def _insert_forecast(connection: PostgresSession, forecast: dict[str, Any]) -> None:
        connection.execute(
            "INSERT INTO forecasts VALUES (%s,%s,%s,%s::jsonb,%s,%s) ON CONFLICT (id) DO NOTHING",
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
        if self._stop.is_set():
            return False
        try:
            self._archive.put_nowait(record)
        except Full:
            self.archive_error = "PostgreSQL archive backlog filled. Some new events were not recorded."
            return False
        return True

    def _write_archive(self) -> None:
        connection = PostgresSession(self._dsn, ARCHIVE_TIMEOUT, on_disconnect=self._on_disconnect)
        batch: list[ArchiveRecord | RuntimeState] = []
        try:
            while not self._stop.is_set() or batch or not self._archive.empty():
                if not batch:
                    try:
                        first = self._archive.get(timeout=5)
                    except Empty:
                        if self._on_disconnect:
                            try:
                                connection.execute("SELECT 1")
                            except StorageUnavailable as exc:
                                self.archive_error = str(exc)
                        continue
                    if first is None:
                        return
                    batch.append(first)
                    while len(batch) < 128:
                        try:
                            item = self._archive.get_nowait()
                        except Empty:
                            break
                        if item is None:
                            break
                        batch.append(item)
                try:
                    with connection:
                        records = [record for record in batch if not isinstance(record, RuntimeState)]
                        if records:
                            connection.executemany(
                                "INSERT INTO events(at,kind,body,observed_at,archive_id) VALUES (%s,%s,%s,%s,%s) "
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
                for _ in batch:
                    self._archive.task_done()
                batch.clear()
                if self.archive_error and not self.archive_error.startswith("PostgreSQL archive backlog filled"):
                    self.archive_error = None
        finally:
            connection.close()
