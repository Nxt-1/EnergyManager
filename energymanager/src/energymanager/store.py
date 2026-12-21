"""Append-only decision evidence and transactional current household state."""

from __future__ import annotations

import json
import sqlite3
import zlib
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from time import monotonic
from types import TracebackType
from typing import Any, Protocol

from .domain import encode
from .load_forecast import LoadSample


STATE_UPSERT = "INSERT INTO state VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value"


class StorageUnavailable(RuntimeError):
    """A storage operation failed without a confirmed commit."""


class AdoptionExpired(RuntimeError):
    """The transaction lost its authority before committing an accepted decision."""


class StoreConnection(Protocol):
    def execute(self, statement: str, parameters: tuple[Any, ...] = (), /) -> Any: ...
    def executemany(self, statement: str, parameters: Iterable[tuple[Any, ...]], /) -> Any: ...
    def __enter__(self) -> StoreConnection: ...
    def __exit__(self, exc_type: type[BaseException] | None, exc_value: BaseException | None,
                 traceback: TracebackType | None, /) -> bool | None: ...
    def close(self) -> None: ...


def archive_json(value: Any) -> bytes:
    return zlib.compress(encode(value).encode(), level=6)


def read_archive(value: str | bytes) -> str:
    return zlib.decompress(value).decode() if isinstance(value, bytes) else value


def recorded_at(value: str | datetime) -> str:
    return value.isoformat() if isinstance(value, datetime) else value


@contextmanager
def read_history(source: Path | Store, timeout: float = 5) -> Iterator[Any]:
    """Give background readers a separate, bounded, consistent connection."""
    if isinstance(source, Store):
        with source.history(timeout) as connection:
            yield connection
        return
    deadline = monotonic() + timeout
    connection = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=min(timeout, 1))
    connection.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
    try:
        connection.execute("BEGIN")
        yield connection
    except sqlite3.OperationalError as exc:
        if monotonic() >= deadline:
            raise TimeoutError("History read exceeded its time budget") from exc
        raise
    finally:
        connection.close()


class Store:
    connection: StoreConnection
    recording_order = "rowid"
    postgres = False
    archive_error: str | None = None

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).resolve()
        self.connection = sqlite3.connect(str(path))
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (
                sequence INTEGER PRIMARY KEY, at TEXT NOT NULL, kind TEXT NOT NULL, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS decisions (
                id TEXT PRIMARY KEY, at TEXT NOT NULL, disposition TEXT NOT NULL,
                digest TEXT NOT NULL, snapshot TEXT NOT NULL, result TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS load_samples (at REAL PRIMARY KEY, power_w REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS measurement_time ON events
                (julianday(json_extract(body,'$.at')), sequence) WHERE kind='measurement';
            CREATE INDEX IF NOT EXISTS observed_time ON events
                (julianday(CASE WHEN json_valid(body) THEN json_extract(body,'$.at') END), sequence) WHERE kind='observed';
            CREATE INDEX IF NOT EXISTS decision_time ON decisions (julianday(at), id);
            CREATE INDEX IF NOT EXISTS event_time ON events (julianday(at), sequence);
            CREATE TABLE IF NOT EXISTS appliance_recordings (
                id TEXT PRIMARY KEY, mode TEXT NOT NULL, status TEXT NOT NULL, body TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS appliance_recording_mode ON appliance_recordings(mode,status);
            CREATE TABLE IF NOT EXISTS appliance_samples (
                recording_id TEXT NOT NULL, at REAL NOT NULL, power_w REAL, error TEXT,
                PRIMARY KEY(recording_id,at));
            CREATE TABLE IF NOT EXISTS background_samples (
                at REAL PRIMARY KEY, house_w REAL NOT NULL, meter_w REAL, background_w REAL, source TEXT NOT NULL, quality TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ev_incidents (
                id TEXT PRIMARY KEY, detected_at TEXT NOT NULL, body TEXT NOT NULL);
        """)

    def close(self) -> None:
        self.connection.close()

    def history(self, timeout: float) -> Any:
        return read_history(self.path, timeout)

    def archive_control(self, kind: str, command: dict[str, Any], measurement: dict[str, Any]) -> None:
        self.archive_intent(kind, command)
        self.event("measurement", measurement)

    def archive_intent(self, kind: str, command: dict[str, Any]) -> None:
        self.event(kind, command)

    def save_ess_strategy(self, key: str, span: dict[str, Any]) -> bool:
        self.put(key, span)
        return True

    def save_ev_task(self, task: Any) -> bool:
        self.put("ev_task", task)
        return True

    def save_ev_learning(self, key: str, state: dict[str, Any]) -> None:
        payload = encode(state)
        connection = sqlite3.connect(self.path.as_uri() + "?mode=rw", uri=True, timeout=1)
        try:
            with connection:
                connection.execute(STATE_UPSERT, (key, payload))
        finally:
            connection.close()

    def save_ess_reserve_use(self, used_at: str | None) -> bool:
        self.put("ess_reserve_used_at", used_at)
        return True

    def save_required_work(self, reference: dict[str, Any] | None) -> bool:
        self.put("ev_required_work", reference)
        return True

    def save_ev_progress(self, state: dict[str, Any]) -> bool:
        self.put("ev_progress", state)
        return True

    def record_background(self, sample: tuple[float, float, float | None, float | None, str, str]) -> None:
        with self.connection:
            self.connection.execute("INSERT INTO background_samples VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                                    sample)

    def record_forecast(self, forecast: dict[str, Any]) -> None:
        """SQLite retains forecast inputs in each decision archive."""

    def recorder_state_at(self, entity: str, at: datetime) -> dict[str, Any] | None:
        """Read the original Recorder state at or before the requested instant."""
        raise NotImplementedError("This backend does not provide direct Recorder history")

    def record_load(self, sample: LoadSample) -> None:
        with self.connection:
            self.connection.execute("INSERT INTO load_samples VALUES (?,?) ON CONFLICT DO NOTHING",
                                    (sample.observed_at_utc.timestamp(), sample.power_w))

    def load_samples(self, since: datetime) -> tuple[LoadSample, ...]:
        rows = self.connection.execute("SELECT at,power_w FROM load_samples WHERE at>=? ORDER BY at",
                                       (since.timestamp(),))
        return tuple(LoadSample(datetime.fromtimestamp(at, UTC), power) for at, power in rows)

    def get(self, key: str, default: Any = None) -> Any:
        row = self.connection.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key: str, value: Any) -> None:
        with self.connection:
            self.connection.execute(STATE_UPSERT, (key, encode(value)))

    def event(self, kind: str, body: Any) -> None:
        with self.connection:
            self.connection.execute(
                "INSERT INTO events(at,kind,body) VALUES (?,?,?)",
                (datetime.now(UTC).isoformat(), kind, encode(body)),
            )

    def put_states(self, values: dict[str, Any]) -> None:
        """Commit related current-state records as one crash-recoverable mutation."""
        encoded = [(key, encode(value)) for key, value in values.items()]
        with self.connection:
            self.connection.executemany(STATE_UPSERT, encoded)

    def recordings(self, mode: str, predicate: str, parameters: tuple[Any, ...], limit: int) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            f"SELECT body FROM appliance_recordings WHERE mode=? AND ({predicate}) "
            f"ORDER BY {self.recording_order} DESC LIMIT ?",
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
                "INSERT INTO appliance_recordings(id,mode,status,body) VALUES (?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET status=excluded.status,body=excluded.body",
                (identity, mode, recording["status"], encode(recording)),
            )
            if sample is not None:
                self.connection.execute(
                    "INSERT INTO appliance_samples(recording_id,at,power_w,error) VALUES (?,?,?,?)",
                    (identity, *sample),
                )

    def delete_recording(self, identity: str, mode: str, settings: tuple[str, Any]) -> None:
        with self.connection:
            self.connection.execute("DELETE FROM appliance_samples WHERE recording_id=?", (identity,))
            self.connection.execute("DELETE FROM appliance_recordings WHERE id=? AND mode=?", (identity, mode))
            self.connection.execute(STATE_UPSERT, (settings[0], encode(settings[1])))

    def recording_samples(self, identity: str) -> list[tuple[float, float | None, str | None]]:
        with self.history(5) as history:
            return history.execute(
                "SELECT at,power_w,error FROM appliance_samples WHERE recording_id=? ORDER BY at", (identity,)
            ).fetchall()

    def archive_rows(self, statement: str, parameters: tuple[Any, ...] = ()) -> list[Any]:
        return self.connection.execute(statement, parameters).fetchall()

    def events(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.archive_rows(
            "SELECT at,kind,body FROM events ORDER BY sequence DESC LIMIT ?", (min(1000, max(1, limit)),)
        )
        return [{"at": recorded_at(row[0]), "kind": row[1], "body": json.loads(row[2])} for row in rows]

    def save_ev_incident(self, incident: dict[str, Any]) -> None:
        body = encode(incident)
        with self.connection:
            self.connection.execute("INSERT INTO ev_incidents VALUES (?,?,?) "
                                    "ON CONFLICT(id) DO UPDATE SET detected_at=excluded.detected_at, body=excluded.body",
                                    (incident["id"], incident["detected_at"], body))
            self.connection.execute(STATE_UPSERT, ("ev_incident", body))
            if incident.get("status") == "rebooting":
                self.connection.execute(STATE_UPSERT, ("ev_last_reboot", encode(incident["attempted_at"])))
            self.connection.execute("INSERT INTO events(at,kind,body) VALUES (?,'ev_incident',?)",
                                    (datetime.now(UTC).isoformat(), body))

    def ev_incidents(self) -> list[dict[str, Any]]:
        rows = self.archive_rows("SELECT body FROM ev_incidents ORDER BY detected_at DESC LIMIT 20")
        return [json.loads(row[0]) for row in rows]

    def ev_incident(self, identity: str) -> dict[str, Any] | None:
        rows = self.archive_rows("SELECT body FROM ev_incidents WHERE id=?", (identity,))
        return json.loads(rows[0][0]) if rows else None

    def record(self, snapshot: Any, result: dict[str, Any], disposition: str) -> None:
        self._record(self.connection, snapshot, result, disposition)

    def _record(
        self, connection: StoreConnection, snapshot: Any, result: dict[str, Any], disposition: str,
        require_authority: Callable[[], None] | None = None,
    ) -> None:
        if snapshot is None and disposition != "failed":
            raise ValueError("Only a failed attempt may lack a snapshot")
        digest = snapshot.digest if snapshot is not None else sha256(b"null").hexdigest()
        evidence = (result["id"], datetime.now(UTC).isoformat(), disposition, digest,
                    archive_json(snapshot), archive_json(result))
        accepted = encode(result) if disposition == "accepted" else None
        if require_authority:
            require_authority()
        with connection:
            if disposition=="accepted" and result.get("format")==6 and not result.get("activation"):
                raise ValueError("V6 requires an archived activation")
            if disposition == "accepted" and "activation" in result:
                self.require_archived_candidate(connection, snapshot, result)
            connection.execute(
                "INSERT INTO decisions(id,at,disposition,digest,snapshot,result) VALUES (?,?,?,?,?,?)",
                evidence,
            )
            if require_authority:
                require_authority()
            if accepted is not None:
                connection.execute(STATE_UPSERT, ("accepted", accepted))
            if require_authority:
                require_authority()

    @contextmanager
    def decision_writer(self, timeout: float) -> Iterator[StoreConnection]:
        connection = sqlite3.connect(self.path, timeout=timeout)
        try:
            yield connection
        except sqlite3.OperationalError as exc:
            raise StorageUnavailable(f"SQLite decision write failed ({exc.sqlite_errorname})") from exc
        finally:
            connection.close()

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
    def require_archived_candidate(connection: StoreConnection, snapshot: Any, result: dict[str, Any]) -> None:
        activation = result["activation"]
        found = connection.execute(
            "SELECT digest,disposition,result FROM decisions WHERE id=?", (activation["candidate_id"],),
        ).fetchone()
        if found is None or found[:2] != (snapshot.digest, "adoption_candidate"):
            raise ValueError("Activation must refer to an archived candidate for this snapshot")
        candidate = json.loads(read_archive(found[2]))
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
            "SELECT id,at,disposition,digest,result FROM decisions ORDER BY at DESC LIMIT ?",
            (min(100, max(1, limit)),),
        )
        entries = []
        for row in rows:
            result = json.loads(read_archive(row[4]))
            entries.append({
                "id": row[0],
                "at": recorded_at(row[1]),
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
    activation_query = (
        "SELECT d.digest,d.snapshot,d.result,s.value FROM decisions d "
        "JOIN state s ON s.key='accepted' WHERE d.id=? AND d.disposition='accepted'"
    )

    def activation_matches(self, digest: str, expected: dict[str, Any]) -> bool:
        try:
            with self.history(5.) as connection:
                row = connection.execute(self.activation_query, (expected["id"],)).fetchone()
            return bool(
                row and row[0] == digest and sha256(read_archive(row[1]).encode()).hexdigest() == digest
                and json.loads(read_archive(row[2])) == expected == json.loads(read_archive(row[3]))
            )
        except (sqlite3.Error, ValueError, zlib.error, TypeError) as exc:
            raise StorageUnavailable("Cannot confirm current activation") from exc

    def decision(self, identity: str, *, separate_connection: bool = False) -> dict[str, Any] | None:
        statement = "SELECT digest,snapshot,result,disposition,at FROM decisions WHERE id=?"
        if separate_connection:
            with self.history(5.) as connection:
                row = connection.execute(statement, (identity,)).fetchone()
        else:
            rows = self.archive_rows(statement, (identity,))
            row = rows[0] if rows else None
        if row is None:
            return None
        snapshot_text = read_archive(row[1])
        if sha256(snapshot_text.encode()).hexdigest() != row[0]:
            raise ValueError("Decision snapshot checksum mismatch")
        return {
            "digest": row[0],
            "snapshot": json.loads(snapshot_text),
            "result": json.loads(read_archive(row[2])),
            "disposition": row[3],
            "at": recorded_at(row[4]),
        }
