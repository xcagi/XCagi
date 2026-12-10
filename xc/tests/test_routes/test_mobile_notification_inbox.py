from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.db.models.mobile_notification import MobileNotificationOutbox
from app.db.models.user import User
from app.fastapi_routes.mobile_extensions.routes_devices import DeviceRoutes, DeviceRoutesPorts


def test_notification_read_is_independent_of_delivery_and_scoped(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'outbox.db'}")
    principal = User(id=7, tenant_id=2, is_active=True, username="owner", password="unused")
    now = datetime(2026, 11, 25, 12)
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    scripts = ScriptDirectory.from_config(config)
    with engine.begin() as connection, Operations.context(MigrationContext.configure(connection)):
        scripts.get_revision("2026_06_25_mobile_outbox").module.upgrade()
        connection.execute(
            text(
                "INSERT INTO mobile_notification_outbox (id, user_id, title, delivered, created_at) "
                "VALUES (4, 7, 'unbound legacy', true, :created_at)"
            ),
            {"created_at": now.isoformat(sep=" ")},
        )
        scripts.get_revision("2026_11_25_notification_read").module.upgrade()

    @contextmanager
    def database():
        with Session(engine) as db, db.begin():
            yield db

    with database() as db:
        db.add_all(
            [
                MobileNotificationOutbox(
                    id=1, user_id=7, recipient_scope="tenant:2", title="original", delivered=True
                ),
                MobileNotificationOutbox(
                    id=2, user_id=7, recipient_scope="tenant:3", title="other tenant"
                ),
                MobileNotificationOutbox(
                    id=3, user_id=8, recipient_scope="tenant:2", title="other user"
                ),
                MobileNotificationOutbox(
                    id=5, user_id=7, recipient_scope="tenant:2", title="undelivered"
                ),
            ]
        )

    async def get_user():
        return principal

    app = FastAPI()
    ports = DeviceRoutesPorts(
        database=database,
        warning=lambda *_: None,
        ensure_mobile_device_table=lambda: None,
        now=lambda: now,
        ensure_outbox_table=lambda: None,
    )
    app.include_router(DeviceRoutes(ports, get_user).router)
    desktop = TestClient(app)
    mobile = TestClient(app)
    first = desktop.get("/notifications/inbox?limit=1").json()["data"]
    assert [item["id"] for item in first["notifications"]] == [5]
    assert first["notifications"][0]["is_read"] is False
    assert first["next_before_id"] == 5
    second = desktop.get("/notifications/inbox?before_id=5").json()["data"]
    assert [item["id"] for item in second["notifications"]] == [1]
    assert second["notifications"][0]["is_read"] is False
    assert mobile.post("/notifications/2/read").status_code == 404
    assert mobile.post("/notifications/3/read").status_code == 404
    assert mobile.post("/notifications/4/read").status_code == 404
    receipt = mobile.post("/notifications/5/read").json()["data"]
    assert receipt["is_read"] is True
    now += timedelta(seconds=10)
    assert desktop.post("/notifications/5/read").json()["data"] == receipt
    assert desktop.get("/notifications/inbox").json()["data"]["notifications"][0] == receipt
    with database() as db:
        assert db.get(MobileNotificationOutbox, 5).delivered is False
        assert db.get(MobileNotificationOutbox, 1).read_at is None
        historical = db.get(MobileNotificationOutbox, 4)
        assert (
            historical.title,
            historical.delivered,
            historical.recipient_scope,
            historical.read_at,
        ) == ("unbound legacy", True, "", None)
    # A lost response or an interrupted client must leave the item pending.
    for path in ("/notifications/pending", "/notifications/pending/ack-required"):
        for _ in range(2):
            pending = mobile.get(path).json()["data"]["notifications"]
            assert [item["id"] for item in pending] == [5]
    with database() as db:
        assert db.get(MobileNotificationOutbox, 5).delivered is False
        assert db.get(MobileNotificationOutbox, 5).delivered_at is None
    for denied_id in (2, 3, 4, 99):
        assert mobile.post(f"/notifications/{denied_id}/delivered").status_code == 404
    delivery = mobile.post("/notifications/5/delivered").json()["data"]
    assert delivery == {"id": 5, "delivered": True, "delivered_at": now.isoformat()}
    now += timedelta(seconds=10)
    assert mobile.post("/notifications/5/delivered").json()["data"] == delivery
    assert mobile.get("/notifications/pending/ack-required").json()["data"]["notifications"] == []
    with database() as db:
        assert db.get(MobileNotificationOutbox, 5).read_at.isoformat() == receipt["read_at"]
        assert db.get(MobileNotificationOutbox, 2).delivered is False
        assert db.get(MobileNotificationOutbox, 3).delivered is False
    principal = SimpleNamespace(id=7, tenant_id=2, is_active=True)
    assert desktop.get("/notifications/inbox").status_code == 401
    assert mobile.get("/notifications/pending/ack-required").status_code == 401
    assert mobile.post("/notifications/5/delivered").status_code == 401
    engine.dispose()


@pytest.mark.parametrize(
    "raw",
    ['{"x":NaN}', '{"x":Infinity}', '{"x":-Infinity}', '{"a":[NaN]}',
     '{"x":1e999}', '{"x":"\\ud800"}', "bad", "[]", ""],
)
def test_pending_skips_invalid_payload_without_consuming_it(tmp_path, raw):
    engine = create_engine(f"sqlite:///{tmp_path / 'outbox.db'}")
    MobileNotificationOutbox.__table__.create(engine)
    principal = User(id=7, tenant_id=2, is_active=True, username="owner", password="unused")
    now = datetime(2026, 11, 25, 12)

    @contextmanager
    def database():
        with Session(engine) as db, db.begin():
            yield db

    with database() as db:
        db.add_all([
            MobileNotificationOutbox(
                id=i, user_id=7, recipient_scope="tenant:2", title="bad",
                data_json=raw, created_at=now,
            )
            for i in range(1, 4)
        ] + [
            MobileNotificationOutbox(
                id=4, user_id=7, recipient_scope="tenant:3", title="other", created_at=now,
            ),
            MobileNotificationOutbox(
                id=5, user_id=7, recipient_scope="tenant:2", title="healthy",
                data_json='{"metric":1.5}', created_at=now,
            ),
        ])

    async def get_user():
        return principal

    warnings = []
    ports = DeviceRoutesPorts(
        database=database,
        warning=lambda *args: warnings.append(args),
        ensure_mobile_device_table=lambda: None,
        now=lambda: now,
        ensure_outbox_table=lambda: None,
    )
    app = FastAPI()
    app.include_router(DeviceRoutes(ports, get_user).router)
    with TestClient(app) as client:
        for path in ("pending", "pending/ack-required"):
            response = client.get(f"/notifications/{path}?limit=1")
            assert response.status_code == 200
            items = response.json()["data"]["notifications"]
            assert [item["id"] for item in items] == [5]
            assert items[0]["data"] == {"metric": 1.5}
        assert len(warnings) == 2
        assert client.post("/notifications/4/delivered").status_code == 404
        receipt = client.post("/notifications/5/delivered").json()["data"]
        assert receipt["delivered"] is True
        assert client.post("/notifications/5/delivered").json()["data"] == receipt
        assert client.get("/notifications/pending?limit=1").json()["data"]["notifications"] == []
    with database() as db:
        for i in range(1, 4):
            row = db.get(MobileNotificationOutbox, i)
            assert row.data_json == raw
            assert row.delivered is False
            assert row.delivered_at is None
        assert db.get(MobileNotificationOutbox, 4).delivered is False
    engine.dispose()


@pytest.mark.parametrize(
    "payload",
    [
        {"x": float("nan")}, {"x": float("inf")}, {"x": float("-inf")},
        {"a": [{"x": float("nan")}]}, {"x": "\ud800"},
    ],
)
def test_enqueue_rejects_non_transportable_payload(tmp_path, monkeypatch, payload):
    from app.db import session
    from app.domain.shared_services.mobile_push import enqueue_outbox

    engine = create_engine(f"sqlite:///{tmp_path / 'outbox.db'}")
    MobileNotificationOutbox.__table__.create(engine)
    principal = User(id=7, tenant_id=2, is_active=True, username="owner", password="unused")

    @contextmanager
    def database():
        with Session(engine) as db, db.begin():
            yield db

    @contextmanager
    def host_database():
        yield SimpleNamespace(get=lambda *_: principal)

    monkeypatch.setattr(session, "get_db", database)
    monkeypatch.setattr(session, "get_host_db", host_database)
    assert enqueue_outbox(7, "invalid", "body", payload) is False
    with database() as db:
        assert db.query(MobileNotificationOutbox).count() == 0
    assert enqueue_outbox(7, "healthy", "body", {"metric": [1.5, None, "中文"]}) is True
    with database() as db:
        row = db.query(MobileNotificationOutbox).one()
        assert row.recipient_scope == "tenant:2"
        assert row.delivered is False
    engine.dispose()
