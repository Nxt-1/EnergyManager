"""Labelled synthetic Diagnostics export and lifecycle evidence."""
import asyncio
import base64
import hashlib
import json
import time
import zipfile
from datetime import UTC, datetime

import pytest
from aiohttp.test_utils import TestClient, TestServer

from energymanager.diagnostics import Diagnostics, decode_archive
from energymanager.domain import encode
from energymanager.service import Application
from pg_fixture import open_store, alter_evidence, database_rows
from energymanager.web import create_web
from test_first_slice import tiny


def test_typed_candidate_and_legacy_free_text_are_distinct():
    from energymanager.diagnostics import safe_decision
    data = b'[  ' + b','.join([b'{"item":"' + b'a' * 795 + b'"}'] * 975) + b']'
    candidate = {'@': 'bytes', 'v': base64.b64encode(data).decode()}
    result = {'evidence': {'candidate': candidate}}
    before = encode(result)
    assert safe_decision(result) and encode(result) == before
    assert not safe_decision({**result, 'reason': 'Bearer synthetic'})
    assert not safe_decision({**result, 'reason': 'prefix eyJ' + 'x' * 150 + '.synthetic'})
    assert not safe_decision({'evidence': {'candidate': {**candidate, 'token': 'synthetic'}}})
    candidate['v'] = 'api_key=SECRET'
    assert not safe_decision(result)


def test_export_login_failure_does_not_signal_controller(tmp_path, database_dsn, monkeypatch):
    from psycopg.conninfo import make_conninfo
    from energymanager.store import Store
    lost = []
    store = Store(database_dsn, tmp_path, on_disconnect=lambda: lost.append(True))
    manager = Diagnostics(store, 'UTC')
    manager.initialize()
    try:
        # A nonexistent database on this same disposable server fails before a snapshot.
        bad = make_conninfo(database_dsn, dbname='missing_synthetic_export_database')
        monkeypatch.setattr(store, '_dsn', bad)
        manager.start('coverage', {})
        job = wait(manager)
        assert job['state'] == 'failed' and job['stage'] == 'StorageUnavailable'
        assert not lost and not (manager.root / job['id']).exists()
        store.put('synthetic_ping', 'available')
        assert store.get('synthetic_ping') == 'available'
    finally:
        manager.executor.shutdown()
        store.close()


def test_real_worker_cancellation_while_reading(tmp_path, monkeypatch):
    import os
    store = fixture(tmp_path / 'synthetic')
    manager = Diagnostics(store, 'UTC')
    manager.initialize()
    original = manager.update
    children = []

    def cancel(**progress):
        original(**progress)
        if progress.get('stage') == 'Reading events':
            children.append(manager.process)
            manager.action(manager.job['id'], 'cancel')

    monkeypatch.setattr(manager, 'update', cancel)
    manager.start('coverage', {})
    job = wait(manager)
    assert job['state'] == 'cancelled'
    assert len(children) == 1 and children[0].pid != os.getpid() and children[0].poll() is not None
    assert not (manager.root / job['id']).exists()
    manager.executor.shutdown()


def fixture(path):
    store = open_store(path)
    snapshot = tiny()
    for identity, at, disposition, legacy in (
        ('before', '2026-10-22T12:00:00+00:00', 'accepted', True),
        ('accepted', '2026-10-23T01:00:00+00:00', 'accepted', False),
        ('rejected', '2026-10-23T02:00:00+00:00', 'rejected', True),
        ('corrupt', '2026-10-23T03:00:00+00:00', 'rejected', False),
    ):
        store.record(snapshot, {'id': identity, 'status': 'SYNTHETIC', 'flows': {'ev': [0.123456789012345]}}, disposition)
        alter_evidence(store, 'UPDATE decisions SET at=%s WHERE id=%s', (at, identity))
        if legacy:
            alter_evidence(store, 'UPDATE decisions SET snapshot=%s,result=%s WHERE id=%s',
                                     (encode(snapshot), json.dumps({'id': identity}), identity))
    alter_evidence(store, "UPDATE decisions SET digest='bad' WHERE id='corrupt'")
    events = [
        ('2026-10-22T10:00:00+00:00', 'observed', {'at': '2026-10-22T10:00:00+00:00', 'house_kw': 1}),
        ('2026-10-22T13:00:00+00:00', 'hardware_control', {'enabled': False}),
        ('2026-10-23T03:00:00+00:00', 'measurement', {'at': '2026-10-23T01:00:00+00:00', 'house_kw': 2, 'quality': None}),
        ('2026-10-25T03:00:00+00:00', 'measurement', {'at': '2026-10-23T01:01:00+00:00', 'house_kw': 3}),
        ('2026-10-23T04:00:00+00:00', 'measurement', {'at': '2026-10-23T02:00:00+00:00', 'house_kw': 4}),
        ('2026-10-25T02:12:34Z', 'measurement', {'at': 'invalid', 'house_kw': 5}),
        ('2026-10-23T04:00:00+00:00', 'notification_queued', {'message': 'PRIVATE NOTIFICATION'}),
        ('2026-10-23T04:00:00+00:00', 'actuator_error', {'reason': 'Bearer planted-secret-value'}),
        ('2026-10-23T04:00:00+00:00', 'measurement', {'at': '2026-10-23T04:00:00+00:00', 'token': 'SECRET'}),
        ('2026-10-23T04:00:00+00:00', 'planning_requested',
         {'request_id': 'synthetic-request', 'budget_seconds': 600}),
        ('2026-10-23T04:10:00+00:00', 'planning_overrun',
         {'request_id': 'synthetic-request', 'snapshot_id': 'tiny', 'budget_seconds': 600}),
    ]
    store.connection.executemany('INSERT INTO events(at,kind,body,observed_at) VALUES (%s,%s,%s,%s)',
        [(at, kind, json.dumps(body), body['at'] if kind == 'measurement' and body['at'] != 'invalid' else None)
         for at, kind, body in events])
    store.connection.executemany('INSERT INTO load_samples VALUES (%s,%s)', [(datetime(2026, 10, day, tzinfo=UTC).timestamp(), 123.4) for day in (22, 23, 24)])
    store.put('private', {'token': 'STATE-SECRET'})

    return store


def wait(manager):
    manager.future.result(timeout=20)
    return manager.status()['job']


def test_consistent_archive_selection_boundary_hashes_and_privacy(tmp_path):
    source = tmp_path / 'synthetic'
    store = fixture(source)
    manager = Diagnostics(store, 'Europe/Brussels')
    manager.initialize()
    manager.start('dataset', {'start': '2026-10-23T00:00:00Z', 'end': '2026-10-24T00:00:00Z'})
    job = wait(manager)
    assert job['state'] == 'ready', job
    with zipfile.ZipFile(manager.acquire(job['id'], 'dataset')) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        for name, metadata in manifest['members'].items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == metadata['sha256']
        decisions = [json.loads(line) for line in archive.read('decisions.jsonl').splitlines()]
        assert {row['id'] for row in decisions} == {'before', 'accepted', 'rejected'}
        for row in decisions:
            assert hashlib.sha256(archive.read(row['snapshot'])).hexdigest() == row['digest']
            assert archive.read(row['snapshot']) == encode(tiny()).encode()
        events = [json.loads(line) for line in archive.read('events.jsonl').splitlines()]
        late = next(row for row in events if row['sequence'] == 4)
        assert late['selection_reasons'] == ['observation_time']
        assert len({row['sequence'] for row in events}) == len(events)
        for kind in ('planning_requested', 'planning_overrun'):
            planning_event = next(row for row in events if row['kind'] == kind)
            assert planning_event['body']['request_id'] == 'synthetic-request'
            assert planning_event['body']['budget_seconds'] == 600
        boundary = [json.loads(line) for line in archive.read('boundary-events.jsonl').splitlines()]
        assert {row['sequence'] for row in boundary} == {1, 2}
        coverage = json.loads(archive.read('coverage.json'))
        assert coverage['boundary']['accepted_decision_included']
        assert manifest['completeness_limitations'] == coverage['limitations']
        assert manifest['validation_failures'] == coverage['omissions']
        assert manifest['boundary'] == coverage['boundary']
        assert coverage['boundary']['missing_observation_context'] == ['measurement']
        assert coverage['omissions']['corrupt_sensitive_or_unsupported_decision'] == 1
        assert coverage['series']['measurement']['gap_count'] >= 1
        assert coverage['event_kinds']['notification_queued']['supported'] is False
        payload = b' '.join(archive.read(name) for name in archive.namelist())
        assert b'planted-secret-value' not in payload and b'STATE-SECRET' not in payload and b'PRIVATE NOTIFICATION' not in payload
        assert b'"token"' not in payload
    manager.release(job['id'])
    assert {p.name for p in (manager.root / job['id']).iterdir()} == {'ready.json', 'coverage.json', 'dataset.zip'}
    manager.executor.shutdown()


def test_coverage_empty_period_duplicate_cancel_and_restart(tmp_path):
    source = tmp_path / 'synthetic'
    store = fixture(source)
    manager = Diagnostics(store, 'Europe/Brussels')
    manager.initialize()
    manager.start('coverage', {})
    coverage_job = wait(manager)
    assert coverage_job['state'] == 'ready', coverage_job
    assert coverage_job['coverage']['load_samples']['stored'] == 3
    manager.start('dataset', {'start': '2020-01-01T00:00:00Z', 'end': '2020-01-02T00:00:00Z'})
    job = wait(manager)
    assert job['state'] == 'failed' and 'No records' in job['stage']
    assert not (manager.root / job['id']).exists()
    manager.start('coverage', {})
    identity = manager.job['id']
    manager.start('coverage', {})
    assert manager.job['id'] == identity
    manager.action(identity, 'cancel')
    assert wait(manager)['state'] == 'cancelled'
    assert not (manager.root / identity).exists()
    (manager.root / 'orphan').mkdir()
    (manager.root / 'orphan' / 'partial').write_text('private')
    manager.initialize()
    assert manager.job['state'] == 'interrupted' and not (manager.root / 'orphan').exists()
    manager.executor.shutdown()


def test_disk_failure_and_download_expiry_protection(tmp_path, monkeypatch):
    source = tmp_path / 'synthetic'
    store = fixture(source)
    manager = Diagnostics(store, 'Europe/Brussels')
    manager.initialize()
    manager.start('coverage', {})
    job = wait(manager)
    manager.acquire(job['id'], 'coverage')
    manager.job['expires_epoch'] = time.time() - 1
    manager.artifacts[job['id']]['expires_epoch'] = time.time() - 1
    manager.expire()
    assert manager.job['state'] == 'ready'
    with pytest.raises(ValueError, match='active downloads'):
        manager.action(job['id'], 'delete')
    manager.release(job['id'])
    manager.expire()
    assert manager.job['state'] == 'expired'
    import energymanager.diagnostics as module
    monkeypatch.setattr(module, 'RESERVE_BYTES', 10**30)
    manager.start('coverage', {})
    failed = wait(manager)
    assert failed['state'] == 'failed' and 'Not enough space' in failed['stage']
    assert not (manager.root / failed['id']).exists()
    manager.executor.shutdown()


def test_bounded_archive_and_unsupported_schema(tmp_path):
    import energymanager.diagnostics as module
    original = module.MAX_RECORD_BYTES
    module.MAX_RECORD_BYTES = 100
    try:
        with pytest.raises(ValueError):
            decode_archive('a' * 1000)
    finally:
        module.MAX_RECORD_BYTES = original
    source = tmp_path / 'old'
    store = open_store(source)
    store.connection.execute("ALTER TABLE events RENAME COLUMN body TO missing")
    manager = Diagnostics(store, 'UTC')
    manager.initialize()
    manager.start('coverage', {})
    assert 'Unsupported PostgreSQL schema' in wait(manager)['stage']
    manager.executor.shutdown()


async def test_browser_api_download_boundary_and_no_operational_mutation(tmp_path):
    store = open_store(tmp_path / 'synthetic')
    snapshot = tiny()
    store.record(snapshot, {'id': 'synthetic', 'status': 'accepted'}, 'accepted')
    application = Application(store, snapshot=snapshot)
    # Keep this fixture deterministic; exercise the web lifecycle without starting control/planning.
    async def noop():
        pass
    application.start = noop
    application.close = noop
    async with TestClient(TestServer(create_web(application))) as client:
        assert (await (await client.get('/api/diagnostics')).json())['job'] is None
        headers = {'X-EnergyManager': '1'}
        assert (await client.post('/api/diagnostics/coverage', json={})).status == 403
        assert (await client.post('/api/diagnostics/coverage', json={}, headers={**headers, 'Origin': 'https://attacker.invalid'})).status == 403
        result = await (await client.post('/api/diagnostics/coverage', json={}, headers=headers)).json()
        identity = result['job']['id']
        for _ in range(200):
            status = await (await client.get('/api/diagnostics')).json()
            if status['job']['state'] != 'running':
                break
            await asyncio.sleep(.01)
        assert status['job']['state'] == 'ready', status
        response = await client.get(f'/api/diagnostics/{identity}/download/coverage')
        assert response.status == 200 and response.headers['Cache-Control'] == 'no-store'
        assert (await response.json())['capture']['id'] == identity
        assert (await client.get('/api/diagnostics/not-a-job/download/coverage')).status == 400
        assert (await client.get(f'/api/diagnostics/{identity}/download/snapshot')).status == 400
        assert store.connection.execute('SELECT COUNT(*) FROM events').fetchone()[0] == 0
        assert application.revision == 1
        assert (await client.post(f'/api/diagnostics/{identity}/delete', json={}, headers=headers)).status == 200


def test_retained_artifacts_survive_new_jobs_and_source_is_unchanged(tmp_path):
    source = tmp_path / 'synthetic'
    store = fixture(source)
    original = database_rows(store)
    manager = Diagnostics(store, 'UTC')
    manager.initialize()
    manager.start('coverage', {})
    first = wait(manager)
    manager.start('coverage', {})
    second = wait(manager)
    assert first['id'] != second['id']
    assert {item['id'] for item in manager.status()['artifacts']} == {first['id'], second['id']}
    path = manager.acquire(first['id'], 'coverage')
    assert path.exists()
    manager.release(first['id'])
    manager.action(first['id'], 'delete')
    assert len(manager.status()['artifacts']) == 1
    assert database_rows(store) == original
    manager.initialize()
    assert manager.job['id'] == second['id'] and manager.job['state'] == 'ready'
    manager.executor.shutdown()


def test_missing_context_predecessors_and_sensitive_original_decisions(tmp_path):
    from dataclasses import replace
    source = tmp_path / 'synthetic'
    store = open_store(source)
    predecessor = tiny()
    store.record(predecessor, {'id': 'predecessor'}, 'rejected')
    snapshot = replace(predecessor, execution={'running_task': {'plan_id': 'predecessor'}})
    store.record(snapshot, {'id': 'selected'}, 'accepted')
    store.record(predecessor, {'id': 'sensitive', 'reason': 'api_key=PLANTED-KEY'}, 'rejected')
    alter_evidence(store, "UPDATE decisions SET at='2026-10-20T00:00:00Z' WHERE id='predecessor'")
    alter_evidence(store, "UPDATE decisions SET at='2026-10-23T00:00:00Z' WHERE id!='predecessor'")

    manager = Diagnostics(store, 'Europe/Brussels')
    manager.initialize()
    manager.start('dataset', {'start': '2026-10-23T00:00:00Z', 'end': '2026-10-24T00:00:00Z'})
    job = wait(manager)
    assert job['state'] == 'ready', job
    with zipfile.ZipFile(manager.acquire(job['id'], 'dataset')) as archive:
        rows = [json.loads(line) for line in archive.read('decisions.jsonl').splitlines()]
        assert {row['id'] for row in rows} == {'selected', 'predecessor'}
        coverage = json.loads(archive.read('coverage.json'))
        assert coverage['boundary']['missing_accepted_baseline']
        assert coverage['omissions']['corrupt_sensitive_or_unsupported_decision'] == 1
        assert b'PLANTED-KEY' not in b''.join(archive.read(name) for name in archive.namelist())
    manager.release(job['id'])
    manager.executor.shutdown()


def test_worker_failure_timeout_and_packaging_cancellation_remove_partials(tmp_path, monkeypatch):
    import energymanager.diagnostics as module
    source = tmp_path / 'synthetic'
    store = fixture(source)
    manager = Diagnostics(store, 'UTC')
    manager.initialize()
    def failed(*args):
        raise RuntimeError('synthetic worker failure')
    with monkeypatch.context() as patch:
        patch.setattr(manager, 'scan', failed)
        manager.start('coverage', {})
        job = wait(manager)
        assert job['state'] == 'failed' and job['stage'] == 'RuntimeError'
        assert not (manager.root / job['id']).exists()
    with monkeypatch.context() as patch:
        patch.setattr(module, 'MAX_SECONDS', -1)
        manager.start('coverage', {})
        job = wait(manager)
        assert job['state'] == 'failed' and not (manager.root / job['id']).exists()
    original_update = manager.update
    def cancel_packaging(**values):
        original_update(**values)
        if values.get('stage') == 'Packaging':
            manager.cancelled.set()
    monkeypatch.setattr(manager, 'update', cancel_packaging)
    manager.start('dataset', {'start': '2026-10-23T00:00:00Z', 'end': '2026-10-24T00:00:00Z'})
    job = wait(manager)
    assert job['state'] == 'cancelled' and not (manager.root / job['id']).exists()
    manager.executor.shutdown()


def test_disk_reserve_failure_during_packaging_removes_partial_zip(tmp_path, monkeypatch):
    from collections import namedtuple
    import energymanager.diagnostics as module
    source = tmp_path / 'synthetic'
    store = fixture(source)
    manager = Diagnostics(store, 'UTC')
    manager.initialize()
    original_update = manager.update
    def exhaust_disk(**values):
        original_update(**values)
        if values.get('stage') == 'Packaging':
            usage = namedtuple('usage', 'total used free')
            monkeypatch.setattr(module.shutil, 'disk_usage', lambda path: usage(1000, 1000, 0))
            manager.last_check = 0
    monkeypatch.setattr(manager, 'update', exhaust_disk)
    manager.start('dataset', {'start': '2026-10-23T00:00:00Z', 'end': '2026-10-24T00:00:00Z'})
    job = wait(manager)
    assert job['state'] == 'failed' and 'disk reserve' in job['stage']
    assert not (manager.root / job['id']).exists() and not manager.artifacts
    manager.executor.shutdown()


def test_valid_digest_does_not_make_an_unknown_snapshot_schema_valid_replay(tmp_path):
    source = tmp_path / 'synthetic'
    store = fixture(source)
    raw = '{}'
    alter_evidence(store, 'UPDATE decisions SET snapshot=%s,digest=%s WHERE id=%s',
                   (raw, hashlib.sha256(raw.encode()).hexdigest(), 'accepted'))
    manager = Diagnostics(store, 'UTC')
    manager.initialize()
    manager.start('dataset', {'start': '2026-10-23T00:00:00Z', 'end': '2026-10-24T00:00:00Z'})
    job = wait(manager)
    assert job['state'] == 'ready', job
    with zipfile.ZipFile(manager.acquire(job['id'], 'dataset')) as archive:
        rows = [json.loads(line) for line in archive.read('decisions.jsonl').splitlines()]
        assert 'accepted' not in {row['id'] for row in rows}
        omissions = [json.loads(line) for line in archive.read('decision-omissions.jsonl').splitlines()]
        assert {row['id'] for row in omissions} == {'accepted', 'corrupt'}
    manager.release(job['id'])
    manager.executor.shutdown()


def test_boundary_decision_uses_full_timestamp_precision(tmp_path):
    source = tmp_path / 'synthetic'
    store = open_store(source)
    for identity, at in (('before', '2026-10-22T23:59:59.999999Z'), ('selected', '2026-10-23T00:00:00.000001Z')):
        store.record(tiny(), {'id': identity}, 'accepted')
        alter_evidence(store, 'UPDATE decisions SET at=%s WHERE id=%s', (at, identity))

    manager = Diagnostics(store, 'UTC')
    manager.initialize()
    manager.start('dataset', {'start': '2026-10-23T00:00:00Z', 'end': '2026-10-24T00:00:00Z'})
    job = wait(manager)
    assert job['state'] == 'ready', job
    assert job['coverage']['boundary']['accepted_decision'] == 'before'
    assert job['coverage']['boundary']['accepted_decision_included']
    manager.executor.shutdown()


@pytest.mark.parametrize('before_solver', [True, False])
async def test_failed_attempt_persists_after_inputs_recover_and_downloads(tmp_path, monkeypatch, before_solver):
    from unittest.mock import AsyncMock

    store = open_store(tmp_path / 'synthetic')
    snapshot = tiny()
    app = Application(store, snapshot=snapshot)
    request = app.request_plan('synthetic')['planning_activity']
    reason = 'SYNTHETIC missing forecast' if before_solver else 'SYNTHETIC solver exception'

    def fail_inputs():
        raise ValueError(reason)

    async def fail_solver(*args):
        app.planning_activity['stage'] = 'LP2'
        raise RuntimeError(reason)

    async def stop(*args):
        app.shutdown = True

    monkeypatch.setattr(app, 'build_snapshot', fail_inputs if before_solver else lambda: snapshot)
    monkeypatch.setattr(app, 'run_calculation', fail_solver)
    monkeypatch.setattr(app, 'planning_retry_failed', stop)
    await asyncio.wait_for(app.planning_loop(), 2)
    app.status, app.error = 'inputs_ready', None
    failure = app.state()['planning_failure']
    assert failure['reason'] == reason and failure['request_id'] == request['request_id']
    assert not store.get('planning_issue')
    identity = failure['decision_id']
    restored = Application(store, snapshot=snapshot)
    assert restored.state()['planning_failure'] == failure
    restored.start = restored.close = AsyncMock()
    async with TestClient(TestServer(create_web(restored))) as client:
        rows = await (await client.get('/api/decisions')).json()
        assert rows[0]['id'] == identity and rows[0]['reason'] == reason and rows[0]['disposition'] == 'failed'
        response = await client.get(f'/api/decisions/{identity}?download=1')
        assert 'energymanager-attempt-' in response.headers['Content-Disposition']
        record = await response.json()
        result = record['result']
        assert result['requested_at'] and result['started_at'] and result['finished_at']
        assert result['stage'] == ('inputs' if before_solver else 'LP2')
        assert result['exception_type'] == ('ValueError' if before_solver else 'RuntimeError')
        if before_solver:
            assert record['snapshot'] is None and result['available_inputs']['observation']['ev_kwh'] == snapshot.observation.ev_kwh
        else:
            assert record['digest'] == snapshot.digest and record['snapshot']['id'] == snapshot.id
        assert (await (await client.get('/api/diagnostics/dates')).json())['first']
        trace = await client.get('/api/diagnostics/recent')
        assert trace.headers['Cache-Control'] == 'no-store'
        assert 'attachment' in trace.headers['Content-Disposition']
        events = (await trace.json())['events']
        assert any(row['body'].get('decision_id') == identity for row in events)
        assert (await (await client.get('/api/diagnostics')).json())['job'] is None
        restored.resolve_planning_issue('synthetic-replacement')
        assert restored.state()['planning_failure'] is None and store.get('planning_failure') is None
        assert store.decision(identity) == {**record, 'at': rows[0]['at']}
    store.close()


def test_recent_diagnostics_exact_window_allowlist_and_sensitive_omissions(tmp_path, monkeypatch):
    store = open_store(tmp_path / 'synthetic')
    manager = Diagnostics(store, 'UTC')
    store.connection.executemany('INSERT INTO events(at,kind,body) VALUES (%s,%s,%s)', [
        ('2026-10-23T00:29:59.999999Z', 'input_error', '{"reason":"too old"}'),
        ('2026-10-23T00:30:00Z', 'snapshot_error', '{"reason":"SYNTHETIC","unknown":"private"}'),
        ('2026-10-23T00:45:00Z', 'solver_error', '{"reason":"Bearer secret"}'),
        ('2026-10-23T00:46:00Z', 'notification_queued', '{"message":"private"}'),
        ('2026-10-23T00:59:59.999999Z', 'planning_requested', '{"budget_seconds":240}'),
        ('2026-10-23T01:00:00Z', 'input_error', '{"reason":"outside"}'),
    ])

    monkeypatch.setattr(time, 'time', lambda: datetime(2026, 10, 23, 1, tzinfo=UTC).timestamp())
    trace = json.loads(manager.recent())
    assert trace['omitted'] == 1
    assert [row['body'] for row in trace['events']] == [{'reason': 'SYNTHETIC'}, {'budget_seconds': 240}]
    store.close()


def test_short_export_reads_only_period_and_context(tmp_path):
    store = open_store(tmp_path / 'synthetic')
    store.connection.execute(
        "INSERT INTO events(at,kind,body,observed_at) "
        "SELECT t,'measurement',json_build_object('at',t)::text,t FROM "
        "generate_series('2026-01-01 10:00Z'::timestamptz, '2026-01-01 11:23:19Z', '1 second') AS t")
    store.connection.execute("INSERT INTO events(at,kind,body,observed_at) VALUES (%s,%s,%s,'2026-01-02T03:00:00Z')",
                             ('2026-01-02T03:00:00Z', 'measurement', '{"at":"2026-01-02T03:00:00Z"}'))
    store.connection.execute("INSERT INTO events(at,kind,body) VALUES (%s,%s,%s)",
                             ('2026-01-03T03:00:00Z', 'observed', '{"at":"2026-01-02T04:00:00Z"}'))

    manager = Diagnostics(store, 'UTC')
    manager.initialize()
    manager.start('dataset', {'start': '2026-01-02T04:00:00Z', 'end': '2026-01-02T04:01:00Z'})
    job = wait(manager)
    assert job['state'] == 'ready', job
    assert job['records'] == 2 and job['coverage']['selected_records'] == 1
    assert job['coverage']['boundary']['latest_context_sequences'] == {'measurement': 5001}
    manager.executor.shutdown()
    store.close()


def test_brussels_sixteen_minute_dataset_excludes_end(tmp_path):
    source = tmp_path / 'synthetic'
    store = open_store(source)
    start = datetime(2026, 12, 18, 12, 29, tzinfo=UTC).timestamp()
    store.connection.executemany('INSERT INTO load_samples VALUES (%s,%s)',
                                 [(start + delta, 123) for delta in (0, 300, 601, 959, 960)])

    manager = Diagnostics(store, 'Europe/Brussels')
    manager.initialize()
    manager.start('dataset', {'start': '2026-12-18T12:29:00.000Z', 'end': '2026-12-18T12:45:00.000Z'})
    job = wait(manager)
    assert job['state'] == 'ready', job
    assert job['coverage']['series']['load_samples']['selected_gap_count'] == 2
    with zipfile.ZipFile(manager.acquire(job['id'], 'dataset')) as archive:
        samples = [json.loads(line)['at'] for line in archive.read('load_samples.jsonl').splitlines()]
        assert sorted(samples) == [start, start + 300, start + 601, start + 959]
    manager.release(job['id'])
    manager.executor.shutdown()
