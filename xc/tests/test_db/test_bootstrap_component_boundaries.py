"""Behavioral contracts between database selection, schema repair and startup."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import sqlalchemy
from sqlalchemy import create_engine, inspect, text

import app.db as database
from app.db import init_db
from app.request_active_mod_ctx import (
    reset_request_active_mod_id,
    set_request_active_mod_id,
)


def test_auth_resolves_a_proxy_but_column_repair_uses_the_supplied_engine(monkeypatch):
    real_engine = create_engine("sqlite:///:memory:")
    proxy = MagicMock()
    global_engine = MagicMock(return_value=real_engine)
    monkeypatch.setattr(database, "_get_engine", global_engine)
    assert init_db._resolve_auth_bootstrap_engine(proxy) is real_engine
    global_engine.assert_called_once_with()
    global_engine.reset_mock()
    inspector = MagicMock()
    inspector.get_table_names.return_value = ["sessions"]
    inspector.get_columns.return_value = [{"name": "market_refresh_token"}]
    inspect_engine = MagicMock(return_value=inspector)
    monkeypatch.setattr(sqlalchemy, "inspect", inspect_engine)

    init_db.ensure_sessions_market_refresh_token_column(proxy)

    inspect_engine.assert_called_once_with(proxy)
    global_engine.assert_not_called()
    proxy.begin.assert_not_called()
    real_engine.dispose()


def test_explicit_url_selects_the_database_before_the_supplied_engine(monkeypatch):
    chosen = create_engine("sqlite:///:memory:")
    other = create_engine("sqlite:///:memory:")
    for engine in (chosen, other):
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE sessions (id INTEGER PRIMARY KEY)"))
    create = MagicMock(return_value=chosen)
    monkeypatch.setattr(database, "_create_engine_for_url", create)
    monkeypatch.setattr(database, "_get_engine", MagicMock(side_effect=AssertionError("global")))

    init_db.ensure_sessions_market_refresh_token_column(other, database_url=" sqlite:///chosen.db ")

    create.assert_called_once_with("sqlite:///chosen.db")
    assert "market_refresh_token" in {
        column["name"] for column in inspect(chosen).get_columns("sessions")
    }
    assert "market_refresh_token" not in {
        column["name"] for column in inspect(other).get_columns("sessions")
    }
    chosen.dispose()
    other.dispose()


_SQLITE_ONLY = (
    "ensure_sqlite_auth_bootstrap",
    "ensure_sqlite_rbac_bootstrap",
    "ensure_sqlite_inventory_bootstrap",
    "ensure_sqlite_enterprise_business_bootstrap",
)
_COMMON = (
    "ensure_user_preferences_bootstrap",
    "ensure_neuro_event_log_bootstrap",
    "ensure_sqlite_im_bootstrap",
    "ensure_employee_run_log_bootstrap",
    "ensure_ai_conversation_bootstrap",
    "ensure_mobile_push_bootstrap",
    "ensure_local_file_bootstrap",
    "ensure_enterprise_cognition_bootstrap",
)


@pytest.mark.parametrize("url", ["sqlite:///desktop.db", "postgresql://server/main"])
def test_runtime_bootstrap_uses_late_bound_steps_in_dependency_order(monkeypatch, url):
    calls = []
    engine = object()
    names = (
        *_SQLITE_ONLY,
        *_COMMON,
        "ensure_sqlite_elt_bootstrap",
        "ensure_erp_bootstrap",
        "ensure_postgresql_auth_bootstrap",
    )
    for name in names:

        def record(actual_engine, *, database_url, swallow_errors=None, _name=name):
            calls.append((_name, actual_engine, database_url, swallow_errors))

        monkeypatch.setattr(init_db, name, record)

    init_db.ensure_runtime_auth_bootstrap(engine, database_url=f" {url} ")

    first = list(_SQLITE_ONLY) if url.startswith("sqlite") else ["ensure_postgresql_auth_bootstrap"]
    last = (
        ["ensure_sqlite_elt_bootstrap", "ensure_erp_bootstrap"]
        if url.startswith("sqlite")
        else ["ensure_erp_bootstrap"]
    )
    assert [name for name, *_ in calls] == first + list(_COMMON) + last
    assert all(actual is engine and actual_url == url for _, actual, actual_url, _ in calls)
    assert all(
        swallow is (None if name == "ensure_postgresql_auth_bootstrap" else False)
        for name, _, _, swallow in calls
    )


@pytest.mark.parametrize("required", [False, True])
def test_only_access_token_repair_requires_the_column_after_a_ddl_failure(monkeypatch, required):
    engine = MagicMock()
    engine.dialect.name = "sqlite"
    engine.begin.side_effect = OSError("DDL unavailable")
    inspector = MagicMock()
    inspector.get_table_names.return_value = ["sessions"]
    inspector.get_columns.return_value = [{"name": "id"}]
    monkeypatch.setattr(sqlalchemy, "inspect", MagicMock(return_value=inspector))
    if required:
        with pytest.raises(RuntimeError, match="缺少 market_access_token"):
            init_db.ensure_sessions_market_access_token_column(engine)
    else:
        init_db.ensure_sessions_market_refresh_token_column(engine)


def test_seed_is_shared_across_mod_contexts_and_preserved_after_restart(monkeypatch, tmp_path):
    work = tmp_path / "work"
    seeds = [tmp_path / "first", tmp_path / "second"]
    for directory, value in zip(seeds, (1, 2), strict=True):
        directory.mkdir()
        with sqlite3.connect(directory / "products.db") as connection:
            connection.execute("CREATE TABLE seed (value INTEGER)")
            connection.execute("INSERT INTO seed VALUES (?)", (value,))
    monkeypatch.setattr(init_db, "get_app_data_dir", lambda: str(work))
    monkeypatch.setattr(init_db, "_iter_seed_dirs", lambda: [str(path) for path in seeds])

    init_db.initialize_databases(["products.db"])
    for mod, expected, updated in (("alpha", 1, 9), ("beta", 9, 12)):
        token = set_request_active_mod_id(mod)
        try:
            active_path = Path(init_db.get_db_path())
            assert active_path == work / "products.db"
            with sqlite3.connect(active_path) as connection:
                assert connection.execute("SELECT value FROM seed").fetchall() == [(expected,)]
                connection.execute("UPDATE seed SET value = ?", (updated,))
        finally:
            reset_request_active_mod_id(token)
        init_db.initialize_databases(["products.db"])
    assert sorted(work.iterdir()) == [work / "products.db"]
    with sqlite3.connect(work / "products.db") as connection:
        assert connection.execute("SELECT value FROM seed").fetchall() == [(12,)]


class _PostgresSequenceOnSQLite:
    """Exercise bootstrap order on a real schema; this is not a PostgreSQL SQL test."""

    dialect = SimpleNamespace(name="postgresql")

    def __init__(self, engine):
        self.engine = engine

    @contextmanager
    def begin(self):
        with self.engine.begin() as connection:
            yield _PortableConnection(connection)

    def connect(self):
        return self.engine.connect()


class _PortableConnection:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, statement, parameters=None):
        sql = str(statement).replace("BIGSERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
        sql = sql.replace("ADD COLUMN IF NOT EXISTS", "ADD COLUMN").replace("JSONB", "TEXT")
        # Keep typed bind parameters on portable DML; only the DDL needs translation.
        return self.connection.execute(
            statement if sql == str(statement) else text(sql), parameters or {}
        )


@pytest.mark.parametrize("existing_empty", [False, True])
def test_postgresql_sequence_prepares_existing_profile_columns_before_admin_seed(
    monkeypatch, existing_empty
):
    """The fresh PostgreSQL CREATE/seed sequence must not require a later lifespan repair."""
    underlying = create_engine("sqlite:///:memory:")
    if existing_empty:
        with underlying.begin() as connection:
            connection.execute(
                text("""
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY, username VARCHAR UNIQUE, password VARCHAR,
                    display_name VARCHAR, email VARCHAR, role VARCHAR, is_active BOOLEAN,
                    mfa_enabled BOOLEAN, tier VARCHAR(32), industry_id VARCHAR(32),
                    created_at TIMESTAMP
                )
            """)
            )
    postgres = _PostgresSequenceOnSQLite(underlying)
    # This sequence fixture translates PG DDL onto SQLite. The native PG tests
    # cover actual advisory locks and independent startup processes.
    monkeypatch.setattr(init_db.seeding, "_serialized_schema_bind", _portable_rbac_schema_bind)
    monkeypatch.setattr(init_db, "_resolve_auth_bootstrap_engine", lambda *args, **kwargs: postgres)
    monkeypatch.setattr(
        sqlalchemy,
        "inspect",
        lambda candidate: inspect(underlying if candidate is postgres else candidate),
    )
    monkeypatch.setenv("ADMIN_USERNAME", "sequence-admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "test-seed-password")

    init_db.ensure_postgresql_auth_bootstrap(postgres)

    with underlying.connect() as connection:
        assert connection.execute(text("SELECT username FROM users")).fetchall() == [
            ("sequence-admin",)
        ]
        assert connection.execute(
            text("SELECT failed_login_attempts, email_verified FROM users")
        ).fetchone() == (0, 0)
    with underlying.begin() as connection:
        connection.execute(
            text("UPDATE users SET display_name = 'retained', password = 'existing-hash'")
        )
    init_db.ensure_postgresql_auth_bootstrap(postgres)
    with underlying.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM users")).scalar_one() == 1
        assert connection.execute(text("SELECT display_name, password FROM users")).fetchone() == (
            "retained",
            "existing-hash",
        )
    underlying.dispose()


@contextmanager
def _portable_rbac_schema_bind(engine):
    """Keep portable seed assertions separate from the native PostgreSQL lock tests."""
    with engine.begin() as connection:
        yield connection


def test_postgresql_auth_bootstrap_seeds_rbac_and_preserves_custom_roles(monkeypatch, tmp_path):
    from app.db.db_base import Base
    from app.db.models import Permission, Role, User, UserSession, role_permissions
    from app.db.models.permission import DEFAULT_PERMISSIONS, DEFAULT_ROLES

    underlying = create_engine(f"sqlite:///{tmp_path / 'rbac-bootstrap.db'}")
    Base.metadata.create_all(
        underlying,
        tables=[
            User.__table__,
            UserSession.__table__,
            Permission.__table__,
            Role.__table__,
            role_permissions,
        ],
    )
    with underlying.begin() as connection:
        connection.execute(
            text("INSERT INTO roles (name, description, is_system) VALUES (:name, '', FALSE)"),
            {"name": "tenant:1:auditor"},
        )
    monkeypatch.setattr(
        init_db, "_resolve_auth_bootstrap_engine", lambda *args, **kwargs: underlying
    )
    monkeypatch.setattr(init_db, "_seed_default_admin_user", lambda engine: None)
    monkeypatch.setattr(init_db, "_serialized_schema_bind", _portable_rbac_schema_bind)
    monkeypatch.setattr(underlying.dialect, "name", "postgresql")
    # This is the SQLite-backed seed contract; native PG tests cover advisory SQL.
    monkeypatch.setattr(init_db.seeding, "_serialized_schema_bind", _portable_rbac_schema_bind)

    for _ in range(2):
        init_db.ensure_postgresql_auth_bootstrap(underlying)

    expected = {(role["name"], code) for role in DEFAULT_ROLES for code in role["permissions"]}
    with underlying.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM permissions")).scalar_one() == len(
            DEFAULT_PERMISSIONS
        )
        assert (
            connection.execute(
                text(
                    "SELECT COUNT(*) FROM roles WHERE name = 'tenant:1:auditor' AND is_system = FALSE"
                )
            ).scalar_one()
            == 1
        )
        grants = connection.execute(
            text(
                "SELECT r.name, p.code FROM role_permissions rp "
                "JOIN roles r ON r.id = rp.role_id JOIN permissions p ON p.id = rp.permission_id"
            )
        ).all()
    assert {(name, code) for name, code in grants} == expected
    assert len(grants) == len(expected)
    underlying.dispose()


def test_im_migration_step_has_only_its_historical_schema_and_preserves_rows():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy.exc import IntegrityError

    from app.db.schema_migrations.im_message_provenance import apply_message_provenance

    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE im_messages (id INTEGER PRIMARY KEY, body TEXT)"))
        connection.execute(text("INSERT INTO im_messages VALUES (1, 'retained')"))
        for _ in range(2):
            apply_message_provenance(Operations(MigrationContext.configure(connection)))
    init_db.ensure_im_customer_service_columns(engine)
    inspector = inspect(engine)
    assert inspector.get_table_names() == ["im_messages"]
    columns = {column["name"]: column for column in inspector.get_columns("im_messages")}
    assert set(columns) == {"id", "body", "origin", "operator_user_id"}
    assert columns["origin"]["nullable"] is False
    assert str(columns["origin"]["type"]) == "VARCHAR(32)"
    assert columns["origin"]["default"] == "'user'"
    assert columns["operator_user_id"]["nullable"] is True
    assert str(columns["operator_user_id"]["type"]) == "INTEGER"
    assert columns["operator_user_id"]["default"] is None
    assert [
        (index["name"], index["column_names"], index["unique"])
        for index in inspector.get_indexes("im_messages")
    ] == [("ix_im_messages_operator_user_id", ["operator_user_id"], 0)]
    with engine.connect() as connection:
        assert connection.execute(text("SELECT * FROM im_messages")).fetchall() == [
            (1, "retained", "user", None)
        ]
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(text("INSERT INTO im_messages (id, origin) VALUES (2, NULL)"))
    engine.dispose()


def test_postgresql_im_migration_compiles_concurrent_safe_ddl(monkeypatch):
    """Offline PostgreSQL compilation verifies guards, not live concurrent execution."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from app.db.schema_migrations.im_message_provenance import apply_message_provenance

    inspector = MagicMock()
    inspector.get_table_names.return_value = ["im_messages"]
    inspector.get_columns.return_value = [{"name": "id"}]
    inspector.get_indexes.return_value = []
    monkeypatch.setattr(sqlalchemy, "inspect", lambda bind: inspector)
    output = StringIO()
    operations = Operations(
        MigrationContext.configure(
            url="postgresql://", opts={"as_sql": True, "output_buffer": output}
        )
    )
    for _ in range(2):
        apply_message_provenance(operations)
    statements = output.getvalue()
    assert len([statement for statement in statements.split(";") if statement.strip()]) == 6
    assert (
        statements.count("ADD COLUMN IF NOT EXISTS origin VARCHAR(32) DEFAULT 'user' NOT NULL") == 2
    )
    assert statements.count("ADD COLUMN IF NOT EXISTS operator_user_id INTEGER") == 2
    assert statements.count("CREATE INDEX IF NOT EXISTS ix_im_messages_operator_user_id") == 2
    assert "im_cs_automation_states" not in statements
    assert "alembic_version" not in statements


def test_existing_im_revision_keeps_its_upgrade_and_downgrade_behavior():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.util import load_python_file

    directory = Path(init_db.__file__).parents[2] / "alembic" / "versions"
    revision = load_python_file(str(directory), "2026_08_31_enterprise_cs_ai.py")
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE im_conversations (id INTEGER PRIMARY KEY)"))
        connection.execute(text("CREATE TABLE im_messages (id INTEGER PRIMARY KEY, body TEXT)"))
        connection.execute(text("INSERT INTO im_messages VALUES (1, 'retained')"))
        with Operations.context(MigrationContext.configure(connection)):
            revision.upgrade()
            revision.upgrade()
            assert set(inspect(connection).get_table_names()) == {
                "im_conversations",
                "im_messages",
                "im_cs_automation_states",
            }
            assert connection.execute(text("SELECT body, origin FROM im_messages")).fetchone() == (
                "retained",
                "user",
            )
            revision.downgrade()
        assert set(inspect(connection).get_table_names()) == {
            "im_conversations",
            "im_messages",
        }
        assert connection.execute(text("SELECT * FROM im_messages")).fetchall() == [(1, "retained")]
    engine.dispose()


def test_benchmark_factory_pins_real_engine_across_mapper_writes(tmp_path, monkeypatch):
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import NullPool

    from app.db.models.permission import Permission, Role
    from tests.benchmarks.task_success_runner import _trial_session_factory

    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'benchmark-engine.sqlite3'}",
        connect_args={"timeout": 1},
        poolclass=NullPool,
    )
    try:
        init_db.ensure_sqlite_rbac_bootstrap(engine=engine, swallow_errors=False)
        monkeypatch.setattr(database, "_get_engine", lambda: engine)
        factory = _trial_session_factory()
        assert factory.kw["bind"] is engine
        with factory.begin() as session:
            role = Role(name="benchmark-engine-regression")
            role.permissions.append(Permission(name="Regression", code="test.engine.bind"))
            session.add(role)
            session.flush()
        with Session(engine) as session:
            role = session.query(Role).filter_by(name="benchmark-engine-regression").one()
            assert {permission.code for permission in role.permissions} == {"test.engine.bind"}
    finally:
        engine.dispose()


def test_benchmark_identity_and_session_share_one_sqlite_transaction(tmp_path, monkeypatch):
    from datetime import timedelta

    from sqlalchemy.orm import Session
    from sqlalchemy.pool import NullPool

    from app.db.models.user import Session as UserSession
    from app.db.models.user import User
    from app.utils.time import utc_now_naive
    from tests.benchmarks.task_success_runner import _trial_session_factory

    engine = create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'benchmark-auth.sqlite3'}",
        connect_args={"timeout": 1},
        poolclass=NullPool,
    )
    try:
        init_db.ensure_sqlite_auth_bootstrap(engine=engine, swallow_errors=False)
        init_db.ensure_sqlite_rbac_bootstrap(engine=engine, swallow_errors=False)
        monkeypatch.setattr(database, "_get_engine", lambda: engine)
        factory = _trial_session_factory()
        assert factory.kw["bind"] is engine
        with factory.begin() as session:
            actor = User(
                username="benchmark-transaction-regression",
                password="test-only",
                role="admin",
                tier="enterprise",
            )
            session.add(actor)
            session.flush()
            actor_id = actor.id
            session.add(
                UserSession(
                    session_id="benchmark-transaction-regression",
                    user_id=actor_id,
                    expires_at=utc_now_naive() + timedelta(hours=1),
                )
            )
        with Session(engine) as session:
            actor = session.get(User, actor_id)
            assert actor is not None
            receipt = (
                session.query(UserSession)
                .filter_by(session_id="benchmark-transaction-regression")
                .one()
            )
            assert receipt.user_id == actor.id
    finally:
        engine.dispose()


def test_postgresql_auth_bootstrap_seeds_rbac_idempotently_and_preserves_custom_roles(
    monkeypatch, tmp_path
):
    """Issue #2014: PostgreSQL startup bootstrap must seed RBAC defaults idempotently."""
    from sqlalchemy.orm import Session

    from app.db.models.permission import DEFAULT_PERMISSIONS, DEFAULT_ROLES, Permission, Role

    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'pg-rbac-bootstrap.sqlite3'}")
    try:
        # Simulate a PostgreSQL dialect on a real SQLAlchemy Engine so create_all + ORM seeding run.
        monkeypatch.setattr(engine.dialect, "name", "postgresql")
        # Keep this composition fixture on real SQLite transactions; native PG
        # schema and seed locking are covered in test_postgresql_rbac_concurrent.py.
        monkeypatch.setattr(init_db.seeding, "_serialized_schema_bind", _portable_rbac_schema_bind)
        monkeypatch.setattr(init_db, "_resolve_auth_bootstrap_engine", lambda *a, **kw: engine)
        monkeypatch.setattr(init_db, "_serialized_schema_bind", _portable_rbac_schema_bind)
        # Pre-create users/sessions so PostgresAuthBootstrap does not run PG-specific BIGSERIAL DDL on SQLite.
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR UNIQUE, password VARCHAR)"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE sessions (id INTEGER PRIMARY KEY, session_id VARCHAR UNIQUE, user_id INTEGER)"
                )
            )
            conn.execute(
                text("INSERT INTO users (id, username, password) VALUES (1, 'admin', 'hashed')")
            )

        # 1. Fresh DB without RBAC tables -> creates tables and seeds defaults.
        init_db.ensure_postgresql_auth_bootstrap(engine)
        with Session(engine) as session:
            perm_codes = {p.code for p in session.query(Permission).all()}
            role_names = {r.name for r in session.query(Role).all()}
            assert {p["code"] for p in DEFAULT_PERMISSIONS}.issubset(perm_codes)
            assert {r["name"] for r in DEFAULT_ROLES}.issubset(role_names)

            # Add a custom non-system role and remove a permission from a custom role.
            custom = Role(name="custom_auditor", description="Custom", is_system=False)
            session.add(custom)
            session.commit()

        # 2. Repeated execution is idempotent and preserves custom non-system roles.
        init_db.ensure_postgresql_auth_bootstrap(engine)
        with Session(engine) as session:
            custom_role = session.query(Role).filter_by(name="custom_auditor").one()
            assert custom_role.is_system is False
            assert len(custom_role.permissions) == 0
            assert session.query(Permission).count() == len(DEFAULT_PERMISSIONS)
            assert session.query(Role).count() == len(DEFAULT_ROLES) + 1
    finally:
        engine.dispose()


def _rbac_snapshot(engine):
    with engine.connect() as connection:
        return tuple(
            tuple(connection.exec_driver_sql(statement).all())
            for statement in (
                "SELECT * FROM permissions ORDER BY id",
                "SELECT * FROM roles ORDER BY id",
                "SELECT * FROM role_permissions ORDER BY role_id, permission_id",
            )
        )


@pytest.mark.parametrize("isolated_business_engine", ["postgresql"], indirect=True)
def test_postgresql_rbac_fresh_bootstrap_is_atomic_and_repeatable(
    isolated_business_engine, monkeypatch
):
    """Run native PG DDL, the existing advisory lock and its seed in one transaction."""
    from app.db.models.permission import DEFAULT_PERMISSIONS, DEFAULT_ROLES

    engine = isolated_business_engine
    assert engine.dialect.name == "postgresql"
    assert inspect(engine).get_table_names() == []
    monkeypatch.setenv("ADMIN_USERNAME", "rbac-bootstrap-admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "test-seed-password")
    original_seed = init_db.seeding.seed_rbac

    def fail_after_seed(bind, *, logger):
        original_seed(bind, logger=logger)
        raise OSError("injected RBAC seed failure")

    with monkeypatch.context() as patch:
        patch.setattr(init_db.seeding, "seed_rbac", fail_after_seed)
        init_db.ensure_postgresql_auth_bootstrap(engine)

    # A seed failure must roll back only the RBAC group, including its fresh DDL.
    assert set(inspect(engine).get_table_names()) == {"users", "sessions"}
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT username FROM users").scalars().all() == [
            "rbac-bootstrap-admin"
        ]

    init_db.ensure_postgresql_auth_bootstrap(engine)
    assert set(inspect(engine).get_table_names()) == {
        "users",
        "sessions",
        "permissions",
        "roles",
        "role_permissions",
    }
    with engine.connect() as connection:
        codes = connection.exec_driver_sql("SELECT code FROM permissions").scalars().all()
        names = connection.exec_driver_sql("SELECT name FROM roles").scalars().all()
        grants = connection.exec_driver_sql(
            "SELECT r.name, p.code FROM role_permissions rp "
            "JOIN roles r ON r.id = rp.role_id JOIN permissions p ON p.id = rp.permission_id"
        ).all()
    expected = {(role["name"], code) for role in DEFAULT_ROLES for code in role["permissions"]}
    assert set(codes) == {row["code"] for row in DEFAULT_PERMISSIONS}
    assert len(codes) == len(DEFAULT_PERMISSIONS)
    assert set(names) == {row["name"] for row in DEFAULT_ROLES}
    assert len(names) == len(DEFAULT_ROLES)
    assert set(grants) == expected and len(grants) == len(expected)
    assert all(code != "model_payment.refund" for _, code in grants)
    seeded = _rbac_snapshot(engine)
    init_db.ensure_postgresql_auth_bootstrap(engine)
    assert _rbac_snapshot(engine) == seeded


@pytest.mark.parametrize("isolated_business_engine", ["postgresql"], indirect=True)
def test_postgresql_rbac_existing_roles_keep_tenant_permission_boundaries(
    isolated_business_engine, monkeypatch
):
    """Preserve stored custom grants while retaining the live tenant projection limits."""
    from sqlalchemy.orm import Session

    from app.application import auth_app_service
    from app.application.tenant_rbac_policy import TENANT_PERMISSION_CODES
    from app.db.models import User
    from app.db.models.permission import (
        DEFAULT_PERMISSIONS,
        DEFAULT_ROLES,
        Permission,
        Role,
        role_permissions,
    )

    engine = isolated_business_engine
    assert engine.dialect.name == "postgresql"
    monkeypatch.setenv("ADMIN_USERNAME", "rbac-bootstrap-admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "test-seed-password")
    monkeypatch.delenv("XCAGI_OWNED_SOURCE_PROFILE", raising=False)
    init_db.Base.metadata.create_all(
        engine, tables=[Permission.__table__, Role.__table__, role_permissions]
    )
    assert _rbac_snapshot(engine) == ((), (), ())
    init_db.ensure_postgresql_auth_bootstrap(engine)
    with Session(engine) as session, session.begin():
        assert {row.code for row in session.query(Permission).all()} == {
            row["code"] for row in DEFAULT_PERMISSIONS
        }
        assert {row.name for row in session.query(Role).all()} == {
            row["name"] for row in DEFAULT_ROLES
        }
        permitted = session.query(Permission).filter_by(code="customer.view").one()
        restricted = session.query(Permission).filter_by(code="admin.manage_users").one()
        permitted.name = "Retained read name"
        restricted.name = "Retained admin name"
        viewer = session.query(Role).filter_by(name="viewer").one()
        viewer.description = "Retained non-system default-name role"
        viewer.is_system = False
        viewer.permissions = [permitted]
        session.add(
            Role(
                name="tenant:11:auditor",
                description="Retained tenant role",
                is_system=False,
                permissions=[permitted, restricted],
            )
        )
    retained = _rbac_snapshot(engine)

    for _ in range(2):
        init_db.ensure_postgresql_auth_bootstrap(engine)
    seeded = _rbac_snapshot(engine)
    for before, after in zip(retained, seeded, strict=True):
        assert set(before).issubset(after)
    with Session(engine) as session:
        assert session.query(Permission).count() == len(DEFAULT_PERMISSIONS)
        assert session.query(Role).count() == len(DEFAULT_ROLES) + 1
        custom = session.query(Role).filter_by(name="tenant:11:auditor").one()
        assert custom.is_system is False
        assert {permission.code for permission in custom.permissions} == {
            "customer.view",
            "admin.manage_users",
        }
        viewer = session.query(Role).filter_by(name="viewer").one()
        assert viewer.is_system is False
        assert {permission.code for permission in viewer.permissions} == {"customer.view"}
        expected = {
            (role["name"], code)
            for role in DEFAULT_ROLES
            if role["name"] != "viewer"
            for code in role["permissions"]
        } | {
            ("tenant:11:auditor", "customer.view"),
            ("tenant:11:auditor", "admin.manage_users"),
            ("viewer", "customer.view"),
        }
        grants = [
            (role.name, permission.code)
            for role in session.query(Role).all()
            for permission in role.permissions
        ]
        assert set(grants) == expected and len(grants) == len(expected)

    @contextmanager
    def native_session():
        with Session(engine) as session:
            yield session

    monkeypatch.setattr(auth_app_service, "get_db", native_session)
    monkeypatch.setattr(
        init_db,
        "ensure_runtime_auth_bootstrap",
        lambda **kwargs: init_db.ensure_postgresql_auth_bootstrap(engine),
    )
    service = auth_app_service.AuthApplicationService.__new__(
        auth_app_service.AuthApplicationService
    )
    user = User(
        id=101,
        username="tenant-auditor",
        role="tenant:11:auditor",
        tier="enterprise",
        account_tier="enterprise",
        tenant_id=11,
    )
    assert "customer.view" in TENANT_PERMISSION_CODES
    assert "admin.manage_users" not in TENANT_PERMISSION_CODES
    assert service.get_user_permissions(user) == ["customer.view"]
    user.tenant_id = 22
    assert service.get_user_permissions(user) == []
    user.role = "admin"
    user.tenant_id = None
    user.tier = "admin"
    assert set(service.get_user_permissions(user)) == {row["code"] for row in DEFAULT_PERMISSIONS}
    assert _rbac_snapshot(engine) == seeded
