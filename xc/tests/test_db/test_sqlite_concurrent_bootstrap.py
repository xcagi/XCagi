"""Real cross-process SQLite auth/RBAC bootstrap regression.

The workers open independent SQLite connections to the same brand-new file.
Both DDL checkfirst and the read-before-insert RBAC seed must be serialized.
"""

from __future__ import annotations

import logging
import sqlite3
import time
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import closing
from pathlib import Path
from threading import Event

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.db.bootstrap.seeding import seed_rbac
from app.db.models.permission import DEFAULT_PERMISSIONS, DEFAULT_ROLES, Permission, Role
from app.db.models.user import User

_WORKER = """
import sys

from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from app.db import _create_engine_for_url
from app.db.init_db import ensure_sqlite_auth_bootstrap, ensure_sqlite_rbac_bootstrap

if sys.argv[2] == "1":
    engine = _create_engine_for_url(sys.argv[1])
else:
    engine = create_engine(sys.argv[1], connect_args={"timeout": 15}, poolclass=NullPool)
print("READY", flush=True)
if sys.stdin.readline().strip() != "GO":
    raise RuntimeError("bootstrap worker was not released")
try:
    ensure_sqlite_auth_bootstrap(engine=engine, swallow_errors=False)
    ensure_sqlite_rbac_bootstrap(engine=engine, swallow_errors=False)
finally:
    engine.dispose()
"""


def _assert_default_graph(session: Session) -> None:
    permissions = session.query(Permission).all()
    assert len(permissions) == len(DEFAULT_PERMISSIONS)
    assert {perm.code for perm in permissions} == {spec["code"] for spec in DEFAULT_PERMISSIONS}
    roles = session.query(Role).all()
    assert len(roles) == len(DEFAULT_ROLES)
    expected = {spec["name"]: set(spec["permissions"]) for spec in DEFAULT_ROLES}
    actual = {role.name: {perm.code for perm in role.permissions} for role in roles}
    assert actual == expected
    assert all(role.is_system for role in roles)
    assert all("model_payment.refund" not in grants for grants in actual.values())


@pytest.mark.parametrize("desktop_mode", ["0", "1"])
def test_concurrent_sqlite_bootstrap_seeds_one_consistent_permission_graph(
    tmp_path: Path, desktop_mode: str
):
    url = f"sqlite+pysqlite:///{tmp_path / 'concurrent.sqlite3'}"
    root = Path(__file__).resolve().parents[2]
    env = {
        **os.environ,
        "DATABASE_URL": url,
        "XCAGI_DESKTOP_MODE": desktop_mode,
        "ADMIN_USERNAME": "sqlite-bootstrap-test",
        "ADMIN_PASSWORD": "test-only-bootstrap-password",
    }
    processes: list[subprocess.Popen[str]] = []
    try:
        for _ in range(4):
            processes.append(
                subprocess.Popen(
                    [sys.executable, "-c", _WORKER, url, desktop_mode],
                    cwd=root,
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            )
        for process in processes:
            assert process.stdout is not None
            assert process.stdout.readline().strip() == "READY", (
                "concurrent bootstrap worker failed before its start barrier"
            )
        for process in processes:
            assert process.stdin is not None
            process.stdin.write("GO\n")
            process.stdin.flush()
            process.stdin.close()
            process.stdin = None

        for process in processes:
            stdout, stderr = process.communicate(timeout=90)
            assert process.returncode == 0, (
                f"concurrent bootstrap failed with {process.returncode}: "
                f"{stdout[-500:]} {stderr[-2000:]}"
            )
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate(timeout=10)

    engine = create_engine(url, poolclass=NullPool)
    try:
        with Session(engine) as session:
            assert session.query(User).count() == 1
            _assert_default_graph(session)
    finally:
        engine.dispose()


def test_sqlite_rbac_seed_failure_rolls_back_and_retry_is_idempotent(tmp_path: Path):
    from app.db.init_db import ensure_sqlite_rbac_bootstrap

    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'rollback.sqlite3'}", poolclass=NullPool
    )

    def fail_role_insert(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("INSERT INTO ROLES"):
            raise RuntimeError("injected role seed failure")

    try:
        event.listen(engine, "before_cursor_execute", fail_role_insert)
        try:
            with pytest.raises(RuntimeError, match="injected role seed failure"):
                ensure_sqlite_rbac_bootstrap(engine=engine, swallow_errors=False)
        finally:
            event.remove(engine, "before_cursor_execute", fail_role_insert)
        with Session(engine) as session:
            assert session.query(Permission).count() == 0
            assert session.query(Role).count() == 0
        for _ in range(2):
            ensure_sqlite_rbac_bootstrap(engine=engine, swallow_errors=False)
        with Session(engine) as session:
            _assert_default_graph(session)
    finally:
        engine.dispose()


def test_rbac_seed_waits_for_external_writer_without_expanding_grants(tmp_path: Path):
    from app.db.init_db import ensure_sqlite_rbac_bootstrap

    url = f"sqlite+pysqlite:///{tmp_path / 'writer.sqlite3'}"
    engine = create_engine(url, connect_args={"timeout": 15}, poolclass=NullPool)
    write_attempt = Event()

    def seed_from_independent_connection():
        worker = create_engine(url, connect_args={"timeout": 15}, poolclass=NullPool)

        def watch_begin(conn, cursor, statement, parameters, context, executemany):
            if statement.strip().upper() == "BEGIN IMMEDIATE":
                write_attempt.set()

        try:
            event.listen(worker, "before_cursor_execute", watch_begin)
            seed_rbac(worker, logger=logging.getLogger(__name__))
        finally:
            worker.dispose()

    try:
        ensure_sqlite_rbac_bootstrap(engine=engine, swallow_errors=False)
        with engine.connect() as writer, ThreadPoolExecutor(max_workers=1) as executor:
            writer.exec_driver_sql("BEGIN IMMEDIATE")
            future = executor.submit(seed_from_independent_connection)
            try:
                assert write_attempt.wait(timeout=10)
                assert not future.done()
            finally:
                writer.commit()
            future.result(timeout=30)
        with Session(engine) as session:
            _assert_default_graph(session)
    finally:
        engine.dispose()



def test_desktop_first_connect_waits_for_original_writer(tmp_path, monkeypatch):
    from app.db import _create_engine_for_url

    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    file = tmp_path / "stock.db"
    engine = _create_engine_for_url(f"sqlite:///{file}")
    attempted = Event()
    event.listen(engine, "do_connect", lambda *_: attempted.set())

    def read_stock():
        with engine.connect() as reader:
            return (
                reader.exec_driver_sql("SELECT qty FROM stock").scalars().all(),
                reader.exec_driver_sql("PRAGMA journal_mode").scalar_one(),
            )

    try:
        with closing(sqlite3.connect(file)) as owner, ThreadPoolExecutor(max_workers=1) as pool:
            owner.execute("CREATE TABLE stock(qty INTEGER)")
            owner.execute("INSERT INTO stock VALUES (1)")
            owner.commit()
            owner.execute("BEGIN IMMEDIATE")
            owner.execute("INSERT INTO stock VALUES (2)")
            try:
                pending = pool.submit(read_stock)
                assert attempted.wait(5)
                with pytest.raises(TimeoutError):
                    pending.result(timeout=0.15)
            finally:
                owner.rollback()
            assert pending.result(timeout=5) == ([1], "wal")
            owner.execute("BEGIN IMMEDIATE")
            try:
                engine.dispose()  # require another physical reader while already in WAL
                assert pool.submit(read_stock).result(timeout=5) == ([1], "wal")
            finally:
                owner.rollback()
    finally:
        engine.dispose()


def test_desktop_journal_lock_respects_connection_timeout(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    file = tmp_path / "busy.db"
    engine = create_engine(f"sqlite:///{file}", connect_args={"timeout": 0.15})
    try:
        with closing(sqlite3.connect(file)) as writer:
            writer.execute("CREATE TABLE stock(qty INTEGER)")
            writer.execute("BEGIN IMMEDIATE")
            start = time.monotonic()
            with pytest.raises(OperationalError) as failure, engine.connect():
                pass
            assert 0.10 <= time.monotonic() - start < 4
            code = failure.value.orig.sqlite_errorcode & 0xFF
            assert code in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}
    finally:
        engine.dispose()
