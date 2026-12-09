"""Exercise workspace ownership across independent SQLite WAL and PostgreSQL transactions."""

import asyncio
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from app import db as host
from app.application import enterprise_login_flow
from app.application import tenant_subscription_app_service as subscription
from app.application.enterprise_login_finalize import finalize_enterprise_login
from app.db.models.tenant import Tenant
from app.db.models.user import Session, User
from app.utils.time import utc_now_naive


@pytest.fixture(params=["sqlite", "postgres"])
def binding_store(request, tmp_path, monkeypatch):
    with ExitStack() as resources:
        if request.param == "postgres":
            raw = os.getenv("XCAGI_TEST_POSTGRES_URL")
            if not raw:
                pytest.skip("XCAGI_TEST_POSTGRES_URL is required for PostgreSQL")
            url = make_url(raw)
            assert url.get_backend_name() == "postgresql" and url.database.endswith("_test")
            admin = create_engine(url)
            resources.callback(admin.dispose)
            schema = "binding_" + uuid4().hex
            with admin.begin() as conn:
                conn.execute(CreateSchema(schema))

            def cleanup():
                with admin.begin() as conn:
                    conn.execute(DropSchema(schema, cascade=True))

            resources.callback(cleanup)
            engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
        else:
            engine = create_engine(f"sqlite:///{tmp_path / 'host.db'}")

            @event.listens_for(engine, "connect")
            def enable_wal(connection, _):
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute("PRAGMA foreign_keys=ON")

        resources.callback(engine.dispose)
        for table in (User, Tenant, Session):
            table.__table__.create(engine)
        sessions = sessionmaker(engine, autoflush=False)
        monkeypatch.setattr(host, "HostSessionLocal", sessions)
        notify = Mock()
        monkeypatch.setattr(
            "app.neuro_bus.application_neuro_bridge.neuro_notify_tenant_changed", notify
        )
        yield engine, sessions, notify


@pytest.mark.parametrize("same_user", [True, False])
def test_parallel_login_reads_back_workspace_and_both_sessions(
    binding_store, monkeypatch, same_user
):
    engine, sessions, notify = binding_store
    ids = [1, 1 if same_user else 2]
    usernames = ["Sample", "Sample" if same_user else "sample!"]
    with sessions.begin() as db:
        for uid, name in dict(zip(ids, usernames)).items():
            db.add(User(id=uid, username=name, password="fixture"))
        db.flush()
        for ix, uid in enumerate(ids):
            db.add(
                Session(
                    session_id=f"login-{ix}",
                    user_id=uid,
                    expires_at=utc_now_naive() + timedelta(days=1),
                )
            )

    local = threading.local()
    readers = threading.Barrier(2)
    codes = threading.Barrier(2)
    connections = set()
    original = subscription.provision_trial_for_user

    def instrument(**kwargs):
        local.binding = True
        try:
            return original(**kwargs)
        finally:
            local.binding = False

    monkeypatch.setattr(subscription, "provision_trial_for_user", instrument)

    @event.listens_for(engine, "after_cursor_execute")
    def synchronize(connection, cursor, statement, *_):
        if not getattr(local, "binding", False):
            return
        sql = " ".join(statement.lower().split())
        if sql == "begin immediate":
            local.reserved_writer = True
        if (
            sql.startswith("select")
            and " from users " in sql
            and not getattr(local, "user_read", False)
        ):
            local.user_read = True
            connections.add(id(connection.connection.driver_connection))
            # Only coordinate an unlocked read; a locked read already serializes callers.
            if "for update" not in sql and not getattr(local, "reserved_writer", False):
                readers.wait(10)
        if (
            not same_user
            and engine.dialect.name == "postgresql"
            and sql.startswith("select")
            and "where tenants.code" in sql
            and not getattr(local, "code_read", False)
        ):
            local.code_read = True
            codes.wait(10)

    def login(ix):
        return asyncio.run(
            finalize_enterprise_login(
                result={"success": True, "user": {"id": ids[ix]}},
                session_id=f"login-{ix}",
                market_result=None,
                account_kind="enterprise",
                username=usernames[ix],
                sku="enterprise",
                skip_market_sync=True,
            )
        )["tenant_id"]

    with ThreadPoolExecutor(2) as pool:
        receipts = list(pool.map(login, (0, 1)))
    event.remove(engine, "after_cursor_execute", synchronize)
    assert len(connections) == 2
    assert len(set(receipts)) == len(set(ids))
    with sessions() as db:
        assert [db.get(User, uid).tenant_id for uid in ids] == receipts
        assert [row.tenant_id for row in db.query(Session).order_by(Session.session_id)] == receipts
        assert {row.code for row in db.query(Tenant)} == (
            {"sample"} if same_user else {"sample", "sample-1"}
        )
    assert notify.call_count == len(set(ids))
    assert {int(call.kwargs["tenant_id"]) for call in notify.call_args_list} == set(receipts)
    with engine.connect() as separate:
        if engine.dialect.name == "sqlite":
            separate.exec_driver_sql("BEGIN IMMEDIATE")
        assert login_again(sessions, ids[0]) == receipts[0]
    assert notify.call_count == len(set(ids))


def login_again(sessions, uid):
    with sessions() as db:
        name = db.get(User, uid).username
    return enterprise_login_flow.bind_tenant_for_login(
        user_id=uid, username=name, company_brand=""
    )["tenant_id"]


def test_failed_binding_rolls_back_trial_and_preserves_guarded_login(binding_store, monkeypatch):
    engine, sessions, notify = binding_store
    with sessions.begin() as db:
        db.add(User(id=1, username="account", password="fixture"))
    with monkeypatch.context() as scoped:
        scoped.setattr("app.db.bootstrap.guarded.enabled", lambda: True)
        with pytest.raises(RuntimeError, match="existing tenant binding"):
            login_again(sessions, 1)

    def fail_binding(connection, cursor, statement, *_):
        if (
            "update users set tenant_id=" in statement.lower()
            and "tenant_id=users.tenant_id" not in statement.lower()
        ):
            raise RuntimeError("binding storage failure")

    event.listen(engine, "before_cursor_execute", fail_binding)
    with pytest.raises(RuntimeError, match="binding storage failure"):
        subscription.provision_trial_for_user(user_id=1, username="account")
    event.remove(engine, "before_cursor_execute", fail_binding)
    with sessions() as db:
        assert db.get(User, 1).tenant_id is None and db.query(Tenant).count() == 0
    notify.assert_not_called()
    winner = subscription.provision_trial_for_user(user_id=1, username="account")
    with monkeypatch.context() as scoped:
        scoped.setattr("app.db.bootstrap.guarded.enabled", lambda: True)
        assert login_again(sessions, 1) == winner
    notify.assert_called_once()
