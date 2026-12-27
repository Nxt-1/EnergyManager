"""One private PostgreSQL server per suite and fresh databases per test."""

import os
from contextlib import ExitStack
from time import monotonic, sleep

import pytest

from energymanager.domain import json_data
from energymanager.store import Store
from tools.postgres_lab import database, server


@pytest.fixture(scope="session")
def postgres(tmp_path_factory):
    with server(tmp_path_factory.getbasetemp()) as admin:
        yield admin


@pytest.fixture
def database_dsn(postgres):
    with database(postgres) as dsn:
        yield dsn


@pytest.fixture
def demo_dsn(postgres):
    with database(postgres, demo=True) as dsn:
        yield dsn


@pytest.fixture(autouse=True)
def isolated_stores(request):
    global _open
    with ExitStack() as cleanup:
        environment = cleanup.enter_context(pytest.MonkeyPatch.context())
        for name in tuple(os.environ):
            if name.startswith(("PG", "SUPERVISOR_", "ENERGYMANAGER_POSTGRES", "ENERGYMANAGER_DEMO_POSTGRES")):
                environment.delenv(name)
        databases = {}

        def connect(directory):
            if directory not in databases:
                admin = request.getfixturevalue("postgres")
                databases[directory] = cleanup.enter_context(database(admin))
            store = Store(databases[directory], directory)
            cleanup.callback(store.close)
            return store

        _open = connect
        try:
            yield
        finally:
            _open = None


_open = None


def open_store(directory):
    """Reuse the same isolated database on a simulated restart within this test."""
    assert _open is not None, "Use only in an isolated test"
    return _open(directory)


def measurement(store, observation):
    store.event("measurement", json_data(observation))
    if store._archive.qsize() > 2000:
        archived(store)


def archived(store):
    """Wait for the real asynchronous writer before inspecting durable evidence."""
    if store._stop.is_set():
        assert store.archive_error is None
        return store
    deadline = monotonic() + 10
    while store._archive.unfinished_tasks and monotonic() < deadline:
        sleep(.005)
    assert not store._archive.unfinished_tasks, store.archive_error
    return store


def alter_evidence(store, statement, params=()):
    """Plant a dated or corrupt historical fixture in this test's private database."""
    with store.connection as db:
        db.execute("ALTER TABLE decisions DISABLE TRIGGER immutable_decision")
        db.execute(statement, params)
        db.execute("ALTER TABLE decisions ENABLE TRIGGER immutable_decision")


def database_rows(store):
    archived(store)
    tables = store.connection.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname='energy_manager' ORDER BY tablename"
    ).fetchall()
    return {name: store.connection.execute(
        f'SELECT to_jsonb(t)::text FROM energy_manager."{name}" AS t ORDER BY 1'
    ).fetchall() for (name,) in tables}


def reject_writes(store, action):
    store.connection.execute(f"""
        CREATE FUNCTION energy_manager.reject_test_write() RETURNS trigger LANGUAGE plpgsql AS $$
          BEGIN RAISE EXCEPTION 'SYNTHETIC failure'; END
        $$;
        CREATE TRIGGER synthetic_failure BEFORE {action} FOR EACH ROW EXECUTE FUNCTION energy_manager.reject_test_write()
    """)
