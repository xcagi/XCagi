"""Run with XCAGI_TEST_POSTGRES_URL naming a dedicated *_test PostgreSQL database."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.db.bootstrap.seeding import seed_rbac
from app.db.db_base import Base
from app.db.models import User
from app.db.models.permission import DEFAULT_PERMISSIONS, DEFAULT_ROLES


@pytest.fixture
def postgres(monkeypatch):
    raw = os.environ.get("XCAGI_TEST_POSTGRES_URL", "").strip()
    if not raw:
        pytest.skip("dedicated XCAGI_TEST_POSTGRES_URL is required")
    url = make_url(raw)
    if url.get_backend_name() != "postgresql" or not (url.database or "").endswith("_test"):
        pytest.fail("PostgreSQL bootstrap regression requires a dedicated *_test database")
    schema = "rbac_start_" + uuid4().hex
    manager = create_engine(url, poolclass=NullPool)
    with manager.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    options = f"{url.query.get('options', '')} -csearch_path={schema},public".strip()
    engine = create_engine(url.update_query_dict({"options": options}), poolclass=NullPool)
    monkeypatch.delenv("XCAGI_OWNED_SOURCE_PROFILE", raising=False)
    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session, session.begin():
            session.add(User(username="existing-bootstrap-user", password="unused", role="user"))
        yield engine
    finally:
        engine.dispose()
        with manager.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        manager.dispose()


def _assert_catalog(engine):
    with engine.connect() as connection:
        codes = connection.execute(text("SELECT code FROM permissions")).scalars().all()
        roles = connection.execute(text("SELECT name FROM roles")).scalars().all()
        grants = connection.execute(
            text(
                "SELECT r.name,p.code FROM role_permissions rp "
                "JOIN roles r ON r.id=rp.role_id JOIN permissions p ON p.id=rp.permission_id"
            )
        ).all()
    assert set(codes) == {row["code"] for row in DEFAULT_PERMISSIONS}
    assert len(codes) == len(set(codes))
    assert set(roles) == {row["name"] for row in DEFAULT_ROLES}
    expected = {(role["name"], code) for role in DEFAULT_ROLES for code in role["permissions"]}
    assert set(grants) == expected and len(grants) == len(expected)


@pytest.mark.parametrize("missing_tables", [False, True])
def test_postgresql_runtime_bootstrap_serializes_independent_processes(postgres, missing_tables):
    with postgres.begin() as connection:
        if missing_tables:
            for table in ("role_permissions", "roles", "permissions"):
                connection.execute(text(f"DROP TABLE {table}"))
        else:
            connection.execute(
                text(
                    "CREATE FUNCTION gate_seed() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN "
                    "PERFORM pg_advisory_xact_lock(2014,7721); RETURN NEW; END $$"
                )
            )
            connection.execute(
                text(
                    "CREATE TRIGGER gate_seed BEFORE INSERT ON permissions "
                    "FOR EACH ROW EXECUTE FUNCTION gate_seed()"
                )
            )
    ddl_gate = (
        """
from sqlalchemy import event
from sqlalchemy.engine import Engine
def pause_create(connection, cursor, statement, parameters, context, many):
    if statement.lstrip().startswith('CREATE TABLE permissions '):
        cursor.execute('SELECT pg_advisory_xact_lock(2014,7721)')
event.listen(Engine, 'before_cursor_execute', pause_create)
"""
        if missing_tables
        else ""
    )
    worker = (
        "import os; from sqlalchemy import create_engine; "
        "from app.db.init_db import ensure_runtime_auth_bootstrap; "
        "url=os.environ['DATABASE_URL']; "
        "ensure_runtime_auth_bootstrap(create_engine(url),database_url=url,swallow_errors=False)"
    )
    label = "rbac-" + uuid4().hex
    processes, output = [], []
    with postgres.connect() as gate:
        gate.execute(text("SELECT pg_advisory_lock(2014,7721)"))
        try:
            for index in range(2):
                env = dict(
                    os.environ,
                    DATABASE_URL=postgres.url.render_as_string(hide_password=False),
                    PGAPPNAME=f"{label}-{index}",
                )
                processes.append(
                    subprocess.Popen(
                        [sys.executable, "-c", ddl_gate + worker],
                        env=env,
                        text=True,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                    )
                )
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                with postgres.connect() as monitor:
                    waiting = monitor.execute(
                        text(
                            "SELECT count(*) FROM pg_stat_activity WHERE application_name LIKE :label "
                            "AND wait_event='advisory'"
                        ),
                        {"label": label + "%"},
                    ).scalar_one()
                if waiting == 2:
                    break
                assert all(p.poll() is None for p in processes), "startup exited before SQL gate"
                time.sleep(0.02)
            assert waiting == 2
        finally:
            gate.execute(text("SELECT pg_advisory_unlock(2014,7721)"))
            for process in processes:
                try:
                    stdout, _ = process.communicate(timeout=20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    stdout, _ = process.communicate()
                output.append(stdout[-1800:])
    assert [process.returncode for process in processes] == [0, 0], output
    _assert_catalog(postgres)


def test_postgresql_seed_keeps_stricter_lock_budget_and_recovers(postgres):
    options = postgres.url.query["options"] + " -clock_timeout=150ms"
    bounded = create_engine(
        postgres.url.update_query_dict({"options": options}), poolclass=NullPool
    )
    logger = logging.getLogger(__name__)
    try:
        with postgres.connect() as owner:
            owner.execute(
                text(
                    "SELECT pg_advisory_lock(hashtext('xcagi.schema.bootstrap'),hashtext(current_schema()))"
                )
            )
            try:
                before = time.monotonic()
                with pytest.raises(OperationalError):
                    seed_rbac(bounded, logger=logger)
                assert time.monotonic() - before < 3
                for table in ("permissions", "roles", "role_permissions"):
                    assert owner.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
            finally:
                owner.execute(
                    text(
                        "SELECT pg_advisory_unlock(hashtext('xcagi.schema.bootstrap'),hashtext(current_schema()))"
                    )
                )
        seed_rbac(bounded, logger=logger)
        _assert_catalog(postgres)
        with bounded.connect() as connection:
            assert connection.exec_driver_sql("SHOW lock_timeout").scalar_one() == "150ms"
    finally:
        bounded.dispose()
