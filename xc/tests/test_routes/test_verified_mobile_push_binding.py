"""Verify registrations on real host sessions and the existing account-scoped sender."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.db.db_base import Base
from app.db.models.mobile_device import MobileDeviceToken
from app.db.models.mobile_notification import MobileNotificationOutbox
from app.db.models.user import Session, User
from app.di import get_service_registry
from app.domain.shared_services import mobile_push
from app.domain.shared_services.mobile_push_binding import bind_installation, eligible, endpoint_id
from app.fastapi_routes.mobile_extensions.models import DeviceRegisterBody
from app.fastapi_routes.mobile_extensions.routes_devices import DeviceRoutes, DeviceRoutesPorts
from app.infrastructure.auth.dependencies import resolve_session_user
from app.infrastructure.session.session_manager import session_has_expired
from app.utils.time import utc_now_naive
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.task_admission import admission_sessions as admission_sessions


@pytest.mark.parametrize("provider", ["", " ", "\t", " \n\t ", "fcm", " FCM "])
def test_blank_provider_registration_remains_eligible_and_idempotent(
    trusted_actor, monkeypatch, provider
):
    actor = trusted_actor(tenant_id=3)
    app = FastAPI()
    app.include_router(
        DeviceRoutes(
            DeviceRoutesPorts(
                actor.factory.begin, lambda *_: None, lambda: None, utc_now_naive, lambda: None
            ),
            resolve_session_user,
        ).router
    )
    monkeypatch.setattr("app.db.session.get_db", actor.factory.begin)
    monkeypatch.setattr("app.db.session.get_host_db", actor.factory.begin)
    body = {
        "fcm_token": "canonical-provider-device",
        "push_provider": provider,
        "installation_proof": "p" * 43,
        "binding_sequence": 1,
    }
    with TestClient(app) as client:
        assert client.post("/devices/register", headers=actor.headers, json=body).status_code == 200
        # The same logical request must keep the original binding sequence.
        body["push_provider"] = "fcm"
        assert client.post("/devices/register", headers=actor.headers, json=body).status_code == 200
    with actor.factory() as db:
        row = db.query(MobileDeviceToken).one()
        assert row.push_provider == "fcm"
        assert row.endpoint_hash == endpoint_id("fcm", body["fcm_token"])
        assert eligible(db, row, is_expired=session_has_expired)


def test_historical_blank_endpoint_requires_a_new_authorized_sequence(trusted_actor):
    actor = trusted_actor(tenant_id=3)
    body = DeviceRegisterBody(
        fcm_token="historical-provider-device",
        installation_proof="h" * 43,
        binding_sequence=1,
    )

    def register():
        with actor.factory.begin() as db:
            bind_installation(
                db,
                body,
                actor.user_id,
                actor.session_id,
                utc_now_naive(),
                is_expired=session_has_expired,
            )

    register()
    with actor.factory.begin() as db:
        row = db.query(MobileDeviceToken).one()
        row.push_provider = ""
        row.endpoint_hash = endpoint_id("", body.fcm_token)
    with actor.factory() as db:
        assert not eligible(db, db.query(MobileDeviceToken).one(), is_expired=session_has_expired)
    with pytest.raises(HTTPException) as conflict:
        register()
    assert conflict.value.status_code == 409
    body.binding_sequence = 2
    body.push_provider = " \t "
    register()
    with actor.factory() as db:
        row = db.query(MobileDeviceToken).one()
        assert row.binding_sequence == 2 and row.push_provider == "fcm"
        assert eligible(db, row, is_expired=session_has_expired)


def test_formal_device_handoff_and_private_outbox(trusted_actor, monkeypatch):
    a, b = trusted_actor(tenant_id=3), trusted_actor(tenant_id=4)
    app = FastAPI()
    app.include_router(
        DeviceRoutes(
            DeviceRoutesPorts(
                a.factory.begin, lambda *_: None, lambda: None, utc_now_naive, lambda: None
            ),
            resolve_session_user,
        ).router
    )
    monkeypatch.setattr("app.db.session.get_db", a.factory.begin)
    monkeypatch.setattr("app.db.session.get_host_db", a.factory.begin)
    packets = []

    def send(tokens, title, body, data=None):
        packets.append((list(tokens), title, body, data))
        return bool(tokens)

    monkeypatch.setattr(mobile_push, "send_fcm", send)
    with TestClient(app) as client:

        def register(actor, serial, token="valid-device-token", proof="a" * 43, active=True):
            return client.post(
                "/devices/register",
                headers=actor.headers,
                json={
                    "fcm_token": token,
                    "installation_proof": proof,
                    "binding_sequence": serial,
                    "binding_enabled": active,
                },
            )

        assert register(a, 1).status_code == register(a, 1).status_code == 200
        assert register(a, 1, "independent-device", "c" * 43).status_code == 200
        assert register(b, 2, proof="b" * 43).status_code == 409
        assert register(b, 2).status_code == 200
        assert (
            client.delete(
                "/devices/unregister", params={"fcm_token": "valid-device-token"}, headers=b.headers
            ).status_code
            == 409
        )
        assert register(a, 1).status_code == 409
        mobile_push.notify_user(a.user_id, "a private title", "a private body", {"sensitive": "a"})
        assert packets[-1][0] == ["independent-device"]
        mobile_push.notify_user(b.user_id, "b private title", "b private body", {"sensitive": "b"})
        assert packets[-1][0] == ["valid-device-token"]
        assert all(
            "private" not in str(packet) and "sensitive" not in str(packet) for packet in packets
        )
        with monkeypatch.context() as denied:
            manager = get_service_registry().session_manager
            denied.setattr(manager, "has_expired", lambda db, row: True)
            assert register(b, 3, "rotated-token").status_code == 403
            mobile_push.notify_user(b.user_id, "blocked private", "body")
            assert packets[-1][0] == []
        assert register(b, 3, "rotated-token").status_code == 200
        mobile_push.notify_user(b.user_id, "rotated private", "body")
        assert packets[-1][0] == ["rotated-token"]
        assert register(b, 4, "rotated-token", active=False).status_code == 200
        mobile_push.notify_user(b.user_id, "logout private", "body")
        assert packets[-1][0] == []
        assert register(b, 3, "rotated-token").status_code == 409
        assert register(b, 5, "rotated-token").status_code == 200
        with a.factory.begin() as db:
            db.query(Session).filter_by(session_id=b.session_id).delete()
        mobile_push.notify_user(b.user_id, "revoked private", "body")
        assert packets[-1][0] == []
        assert register(b, 6, "rotated-token").status_code == 401
    with a.factory() as db:
        assert db.query(MobileDeviceToken).count() == 2
        assert db.query(MobileNotificationOutbox).filter_by(user_id=b.user_id).count() == 5
        assert (
            db.query(MobileNotificationOutbox).filter_by(user_id=a.user_id).one().body
            == "a private body"
        )


def test_simultaneous_device_switch_keeps_newest_authorized_claim(admission_sessions):
    factory = admission_sessions
    with factory() as db:
        Base.metadata.create_all(db.get_bind())
    with factory.begin() as db:
        for uid in (1, 2):
            db.add(User(id=uid, username=f"push{uid}", password="unused", is_active=True))
        db.flush()
        for uid in (1, 2):
            db.add(
                Session(
                    session_id=f"s{uid}",
                    user_id=uid,
                    expires_at=utc_now_naive() + timedelta(hours=1),
                )
            )

    def update(uid, serial):
        try:
            with factory.begin() as db:
                bind_installation(
                    db,
                    DeviceRegisterBody(
                        fcm_token="same-provider-device",
                        installation_proof="i" * 43,
                        binding_sequence=serial,
                    ),
                    uid,
                    f"s{uid}",
                    utc_now_naive(),
                    is_expired=session_has_expired,
                )
            return 200
        except HTTPException as error:
            return error.status_code

    assert update(1, 1) == 200
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda pair: update(*pair), [(1, 2), (2, 3)]))
    assert results[0] in {200, 409} and results[1] == 200
    with factory.begin() as db:
        original = db.query(MobileDeviceToken).one()
        assert (
            original.user_id == 2
            and original.binding_sequence == 3
            and eligible(db, original, is_expired=session_has_expired)
        )
        db.query(Session).filter_by(session_id="s2").one().expires_at = utc_now_naive() - timedelta(
            seconds=1
        )
    with factory() as db:
        assert not eligible(db, db.query(MobileDeviceToken).one(), is_expired=session_has_expired)


def test_migration_preserves_and_reports_historical_conflicts(admission_sessions, caplog):
    from pathlib import Path

    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory
    from sqlalchemy import inspect, text

    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    migration = ScriptDirectory.from_config(config).get_revision("2026_12_08_push_binding")
    with admission_sessions() as session:
        engine = session.get_bind()
    with engine.begin() as db:
        db.execute(
            text(
                "CREATE TABLE mobile_device_tokens (id INTEGER PRIMARY KEY, user_id INTEGER, "
                "fcm_token TEXT, push_token TEXT, push_provider TEXT)"
            )
        )
        db.execute(
            text(
                "INSERT INTO mobile_device_tokens VALUES "
                "(1,101,'legacy','same-device','FCM'), (2,102,'same-device','','fcm')"
            )
        )
        with Operations.context(MigrationContext.configure(db)):
            migration.module.upgrade()
            migration.module.upgrade()
        assert db.execute(
            text("SELECT id,user_id,binding_hash FROM mobile_device_tokens ORDER BY id")
        ).all() == [(1, 101, None), (2, 102, None)]
        indexes = {
            row["name"]: row["unique"] for row in inspect(db).get_indexes("mobile_device_tokens")
        }
        assert indexes["uq_mobile_push_binding_hash"] and indexes["uq_mobile_push_endpoint_hash"]
    assert "Preserved 1 ambiguous" in caplog.text
