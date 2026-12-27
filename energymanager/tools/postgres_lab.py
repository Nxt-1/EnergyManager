"""Disposable loopback PostgreSQL for synthetic checks. Never use installation settings."""

from __future__ import annotations

import os
import secrets
import shutil
import socket
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo


def binary(name: str) -> str:
    location = shutil.which(name)
    if location:
        return location
    bindir = subprocess.check_output(["pg_config", "--bindir"], text=True).strip()
    return str(Path(bindir) / name)


@contextmanager
def server(parent: Path | None = None, *, container: bool = False) -> Iterator[str]:
    """Start a new cluster with private credentials, including local socket authentication."""
    if container:
        # verify_image.sh mounts the private lab socket in a networkless container.
        yield make_conninfo(host="/fixture-postgres", port=5432, dbname="postgres",
                            user="fixture", password=os.environ["EM_CONTAINER_FIXTURE_PASSWORD"],
                            connect_timeout=3, sslmode="disable")
        return
    password = secrets.token_hex(24)
    with TemporaryDirectory(prefix="em-pg-", dir=parent) as work:
        root = Path(work)
        data = root / "data"
        secret = root / "password"
        secret.write_text(password + "\n", encoding="ascii")
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        subprocess.run([binary("initdb"), "-D", str(data), "-U", "fixture", "-E", "UTF8",
                        "--no-locale", "--no-sync", "-A", "scram-sha-256", "--pwfile", str(secret)],
                       check=True, stdout=subprocess.DEVNULL, env=env)
        secret.unlink()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        # Only the disposable lab trades crash durability for faster fixture creation.
        with (data / "postgresql.conf").open("a", encoding="utf-8") as config:
            config.write(f"\nlisten_addresses = '127.0.0.1'\nport = {port}\nunix_socket_directories = ''\n"
                         "fsync = off\nsynchronous_commit = off\nfull_page_writes = off\n")
        with (root / "server.log").open("wb") as log, subprocess.Popen(
            [binary("postgres"), "-D", str(data)], stdout=log, stderr=subprocess.STDOUT, env=env,
        ) as process:
            pid_file = data / "postmaster.pid"
            try:
                deadline = time.monotonic() + 30
                while process.poll() is None and time.monotonic() < deadline:
                    if pid_file.exists():
                        lines = pid_file.read_text(encoding="utf-8").splitlines()
                        if len(lines) >= 8 and lines[7].strip() == "ready":
                            if (int(lines[0]) != process.pid or Path(lines[1]).resolve() != data.resolve()
                                    or int(lines[3]) != port or lines[5] != "127.0.0.1"):
                                raise RuntimeError("Unexpected synthetic PostgreSQL instance")
                            break
                    time.sleep(.05)
                else:
                    raise RuntimeError((root / "server.log").read_text(errors="replace")[-2000:])
                yield make_conninfo(host="127.0.0.1", hostaddr="127.0.0.1", port=port, dbname="postgres",
                                    user="fixture", password=password, connect_timeout=3, sslmode="disable")
            finally:
                if process.poll() is None:
                    try:
                        subprocess.run([binary("pg_ctl"), "-D", str(data), "-s", "-w", "-m", "fast", "stop"],
                                       check=True, env=env, timeout=30)
                        process.wait(timeout=5)
                    finally:
                        if process.poll() is None:
                            process.terminate()


@contextmanager
def database(admin_dsn: str, *, demo: bool = False) -> Iterator[str]:
    """Give each test an empty application database and a read-only synthetic Recorder."""
    name = ("energymanager_demo_" if demo else "synthetic_") + uuid4().hex
    role = "app_" + uuid4().hex
    password = secrets.token_hex(24)
    identifier = sql.Identifier(name)
    user = sql.Identifier(role)
    with psycopg.connect(admin_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(user, sql.Literal(password)))
        try:
            admin.execute(sql.SQL("CREATE DATABASE {}").format(identifier))
            try:
                with psycopg.connect(admin_dsn, dbname=name) as conn:
                    conn.execute(sql.SQL("""
                        REVOKE CREATE ON SCHEMA public FROM PUBLIC;
                        CREATE SCHEMA energy_manager AUTHORIZATION {0};
                        CREATE SCHEMA energy_analysis AUTHORIZATION {0};
                        CREATE SCHEMA ha_recorder;
                        CREATE TABLE ha_recorder.states_meta (entity_id text,metadata_id int);
                        CREATE TABLE ha_recorder.states (last_updated_ts float,last_changed_ts float,
                            state_id bigint,state text,metadata_id int,attributes_id int);
                        CREATE TABLE ha_recorder.state_attributes (attributes_id int,shared_attrs text);
                        GRANT USAGE ON SCHEMA ha_recorder TO {0};
                        GRANT SELECT ON ALL TABLES IN SCHEMA ha_recorder TO {0};
                    """).format(user))
                yield make_conninfo(admin_dsn, dbname=name, user=role, password=password)
            finally:
                admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(identifier))
        finally:
            admin.execute(sql.SQL("DROP ROLE {}").format(user))
