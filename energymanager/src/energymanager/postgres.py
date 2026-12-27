"""Bounded PostgreSQL sessions. Keep driver messages and connection strings out of user errors."""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

import psycopg
from psycopg import errors
from psycopg.rows import dict_row, tuple_row


class StorageUnavailable(RuntimeError):
    """A storage operation failed without a confirmed commit."""


class PostgresSession:
    def __init__(self, dsn: str, timeout: float, *, readonly: bool = False,
                 on_disconnect: Callable[[], None] | None = None) -> None:
        self.on_disconnect = on_disconnect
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
        except errors.QueryCanceled:
            if self.readonly:
                raise TimeoutError("PostgreSQL history read exceeded its time budget") from None
            raise StorageUnavailable("PostgreSQL write exceeded its time budget") from None
        except errors.ReadOnlySqlTransaction:
            if self.on_disconnect and not self.readonly:
                self.on_disconnect()
            raise StorageUnavailable("PostgreSQL is read-only. Check the server and login.") from None
        except errors.InsufficientPrivilege:
            raise StorageUnavailable("PostgreSQL access denied. Check the database permissions.") from None
        except psycopg.Error as exc:
            if self.on_disconnect and isinstance(exc, psycopg.OperationalError) and (
                not exc.sqlstate or exc.sqlstate.startswith(("08", "57P0")) or self._connection is None
            ):
                self.on_disconnect()
            # Driver errors can contain connection parameters or historical payloads.
            if self._connection is None:
                raise StorageUnavailable("Cannot connect to PostgreSQL. Check the address, database and login.") from None
            raise StorageUnavailable(f"PostgreSQL operation failed ({exc.sqlstate or type(exc).__name__})") from None

    def execute(self, statement: str, parameters: tuple[Any, ...] = ()) -> Any:
        with self.report_failure():
            return self.connect().execute(statement, parameters or None)

    def executemany(self, statement: str, parameters: Iterable[tuple[Any, ...]]) -> None:
        with self.report_failure(), self.connect().cursor() as cursor:
            cursor.executemany(statement, parameters)

    @contextmanager
    def stream(self, statement: str, parameters: tuple[Any, ...] = (),
               *, mapping: bool = False) -> Iterator[Any]:
        with self.report_failure(), self.connect().cursor(
            name=f"em_{uuid4().hex}", row_factory=dict_row if mapping else tuple_row
        ) as cursor:
            cursor.itersize = 256
            cursor.execute(statement, parameters or None)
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
