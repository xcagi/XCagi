"""Isolated databases and host-owned accounts for the original ledger service."""

import os
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, insert
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker


@contextmanager
def ledger_storage(tmp_path, monkeypatch, *, postgres=False, tenant_id=1):
    from app import db
    from app.db import session as db_session
    from app.db.models.finance import FinancialTransaction
    from app.db.models.user import Session as UserSession
    from app.db.models.user import User
    from app.domain.context.current_request import owned_tenant_scope, tenant_scope
    from app.domain.shared_services import user_cs_crm_store, user_cs_pipeline

    with ExitStack() as cleanup:
        if postgres:
            raw = os.environ.get("XCAGI_TEST_POSTGRES_URL")
            if not raw:
                pytest.skip("XCAGI_TEST_POSTGRES_URL is required for the PostgreSQL ledger check")
            url = make_url(raw)
            if url.get_backend_name() != "postgresql" or not (url.database or "").endswith("_test"):
                pytest.fail("Ledger tests need a dedicated PostgreSQL database ending in _test")
            admin = create_engine(url)
            cleanup.callback(admin.dispose)
            schema = "ledger_test_" + uuid4().hex
            with admin.begin() as conn:
                conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')

            def drop_schema():
                with admin.begin() as conn:
                    conn.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')

            cleanup.callback(drop_schema)
            engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
        else:
            engine = create_engine(f"sqlite:///{tmp_path / 'ledger.db'}")
        cleanup.callback(engine.dispose)
        User.__table__.create(engine)
        FinancialTransaction.__table__.create(engine)
        UserSession.__table__.create(engine)
        sessions = sessionmaker(engine)
        monkeypatch.setattr(db, "SessionLocal", sessions)
        monkeypatch.setattr(db_session, "SessionLocal", sessions)
        monkeypatch.setattr(db, "HostSessionLocal", sessions)
        pipeline = tmp_path / "pipeline"
        pipeline.mkdir()
        monkeypatch.setattr(user_cs_crm_store, "_crm_db_path", lambda: tmp_path / "crm.db")
        monkeypatch.setattr(user_cs_pipeline, "_pipeline_roots", lambda: [pipeline])
        with engine.begin() as conn:
            conn.execute(
                insert(User),
                [
                    {
                        "tenant_id": tid,
                        "market_user_id": uid,
                        "is_active": active,
                        "username": str(uid),
                        "password": "unused",
                    }
                    for tid, uid, active in [
                        (1, 10, True),
                        (1, 11, True),
                        (2, 12, True),
                        (1, 13, False),
                    ]
                ],
            )
            now = datetime.now(UTC)
            for user in conn.execute(User.__table__.select()).mappings():
                conn.execute(
                    insert(UserSession),
                    {
                        "session_id": f"finance-fixture-{user['market_user_id']}",
                        "user_id": user["id"],
                        "tenant_id": user["tenant_id"],
                        "created_at": now,
                        "expires_at": now + timedelta(days=1),
                    },
                )
        cleanup.enter_context(
            tenant_scope(None) if tenant_id is None else owned_tenant_scope(tenant_id)
        )
        yield engine


def transactions(engine, rows):
    from app.db.models.finance import FinancialTransaction

    if rows:
        with engine.begin() as conn:
            conn.execute(
                insert(FinancialTransaction),
                [
                    {
                        "transaction_type": track,
                        "amount": Decimal(cents) / 100,
                        "tenant_id": tenant,
                        "counterparty_id": user,
                    }
                    for track, cents, tenant, user in rows
                ],
            )
