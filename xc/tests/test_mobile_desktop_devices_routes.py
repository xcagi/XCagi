"""桌面设备心跳/在线状态接口单测。"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.fastapi_routes.mobile_extensions.routes_desktop_devices import (
    DesktopDeviceRoutes,
    DesktopDeviceRoutesPorts,
)
from app.security.mobile_jwt import issue_mobile_tokens


class _FakeUser:
    id = 39
    tenant_id = "tenant-a"


def _bearer(uid, kind):
    token = issue_mobile_tokens(user_id=uid, session_id=f"presence-{uid}-{kind}", account_kind=kind)
    return {"Authorization": "Bearer " + token["access_token"]}


def _client(ports: DesktopDeviceRoutesPorts) -> TestClient:
    app = FastAPI()
    routes = DesktopDeviceRoutes(ports, lambda: _FakeUser())
    app.include_router(routes.router, prefix="/api/mobile/v1")
    return TestClient(app, headers=_bearer(39, "enterprise"))


def test_heartbeat_records_device_for_current_account() -> None:
    captured: dict[str, Any] = {}

    def _heartbeat(**kwargs: Any) -> dict[str, Any]:
        captured.update(kwargs)
        return {
            "device_id": kwargs["device_id"],
            "label": kwargs["label"],
            "platform": kwargs["platform"],
            "app_version": kwargs["app_version"],
            "last_seen_at": datetime(2026, 11, 13, 10, 0, 0),
            "online": True,
            "capabilities": kwargs["capabilities"],
        }

    client = _client(
        DesktopDeviceRoutesPorts(
            upsert_heartbeat=_heartbeat,
            active_web_sessions=lambda **_: 0,
            paired_desktops=lambda *_: [],
        )
    )
    response = client.post(
        "/api/mobile/v1/devices/desktop/heartbeat",
        json={
            "device_id": "mac-1",
            "label": "办公室 Mac",
            "platform": "macos",
            "app_version": "1.0.0.7",
            "capabilities": {"folders": ["/Users/a/work"]},
        },
    )
    body = response.json()

    assert response.status_code == 200
    assert body["data"]["device_id"] == "mac-1"
    assert body["data"]["online"] is False
    assert body["data"]["session_active"] is True
    assert body["data"]["presence_source"] == "web_session"
    assert captured["user_id"] == 39
    assert captured["tenant_id"] == "tenant-a"
    assert captured["capabilities"] == {"folders": ["/Users/a/work"]}


def test_heartbeat_requires_device_id() -> None:
    client = _client(
        DesktopDeviceRoutesPorts(
            upsert_heartbeat=lambda **_: {},
            active_web_sessions=lambda **_: 0,
            paired_desktops=lambda *_: [],
        )
    )
    response = client.post("/api/mobile/v1/devices/desktop/heartbeat", json={})
    assert response.status_code == 400
    assert "设备标识" in response.json()["message"]


@pytest.mark.parametrize("platform", ["macos", "windows"])
def test_paired_executor_and_page_presence_through_the_mobile_router(
    monkeypatch, tmp_path, platform
):
    from app.db.models.desktop_device import DesktopDeviceRecord
    from app.fastapi_routes import mobile_api_extensions as ext
    from app.services import mobile_relay_service as relay

    engine = create_engine(f"sqlite:///{tmp_path / 'presence.db'}")
    sessions = sessionmaker(bind=engine, expire_on_commit=False)

    @contextmanager
    def database():
        with sessions() as db:
            yield db
            db.commit()

    monkeypatch.setattr(ext, "_pairing_rate_allowed", lambda *_: True)
    monkeypatch.setattr(relay, "get_db", database)
    monkeypatch.setattr(ext.backends, "database", database)
    # The host authenticates two account kinds for the very same user ID and role.
    from sqlalchemy import create_engine as host_engine

    import app.db as hosts
    from app.db.models.user import Session, User
    from app.utils.time import utc_now_naive

    host = host_engine(f"sqlite:///{tmp_path / 'identity.db'}")
    User.__table__.create(host)
    Session.__table__.create(host)
    identities = sessionmaker(bind=host)
    monkeypatch.setattr(hosts, "HostSessionLocal", identities)
    with identities.begin() as db:
        db.add_all(
            [
                User(
                    id=uid,
                    tenant_id=17,
                    username=f"u{uid}",
                    password="unused",
                    is_active=True,
                    role="user" if uid == 41 else "admin",
                )
                for uid in (39, 40, 41)
            ]
        )
        db.add_all(
            [
                Session(
                    session_id=f"presence-{uid}-{kind}",
                    user_id=uid,
                    account_kind=kind,
                    expires_at=utc_now_naive() + timedelta(hours=1),
                )
                for uid, kind in ((39, "admin"), (39, "enterprise"), (40, "enterprise"),
                                  (41, "personal"), (41, "enterprise"))
            ]
        )
    app = FastAPI()
    app.include_router(ext.extension_router, prefix="/api/mobile/v1")
    client = TestClient(app, client=("127.0.0.1", 50000), headers=_bearer(39, "enterprise"))
    prefix = "/api/mobile/v1"

    def post(path, body, expected=200):
        response = client.post(prefix + path, json=body)
        assert response.status_code == expected, response.text
        return response.json()["data"]

    def presence():
        response = client.get(prefix + "/devices/desktop")
        assert response.status_code == 200, response.text
        return response.json()["data"]

    def observed():
        data = presence()
        return data["count"], data["online_count"], data["active_web_session_count"]

    assert observed() == (0, 0, 0)
    from app.application.desktop_relay import e2ee

    public_key = e2ee.public_key_b64(e2ee.generate_private_key_b64())
    desktop = post(
        "/relay/desktop/register",
        {
            "label": platform,
            "device_id": "shared-name",
            "relay_base_url": "https://relay.example.test",
            "capabilities": {"platform": platform},
            "public_key": public_key,
        },
    )
    creds = {field: desktop[field] for field in ("relay_id", "desktop_token")}
    poll = "/relay/desktop/poll"
    binding = {field: desktop[field] for field in ("relay_id", "pairing_code")}
    post(poll, creds)
    assert observed() == (0, 0, 0)
    post("/relay/mobile/bind-account", binding)
    assert observed() == (1, 0, 0)
    post(poll, {**creds, "desktop_token": "invalid-token-value"}, expected=404)
    assert observed() == (1, 0, 0)
    post(poll, {**creds, "max_tasks": 0})
    assert observed() == (1, 1, 0)
    assert presence()["items"][0]["device_id"] == desktop["relay_id"]
    assert presence()["items"][0]["presence_source"] == "relay_poll"

    # Expiration and reconnect use the same poll lease as task admission.
    with database() as db:
        db.execute(
            text("UPDATE mobile_relay_desktops SET last_seen_at = :expired"),
            {"expired": (datetime.now(UTC) - timedelta(seconds=31)).isoformat()},
        )
    page = {
        "device_id": desktop["relay_id"],
        "label": platform,
        "platform": platform,
        "capabilities": {"relay_poll": True},
        "presence_source": "relay_poll",
        "online": True,
    }
    seen = post("/devices/desktop/heartbeat", page)
    assert (seen["online"], seen["session_active"]) == (False, True)
    assert observed() == (1, 0, 1)
    post(poll, creds)
    assert observed() == (1, 1, 1)
    post("/relay/mobile/bind-account", binding)
    assert observed() == (1, 1, 1)

    envelope, _, _ = e2ee.seal_payload({"message": "synthetic scope regression"}, public_key)
    task_body = {
        "relay_id": desktop["relay_id"], "kind": "codex.invoke",
        "payload": envelope, "client_request_id": "presence-scope-task",
    }
    task = post("/relay/tasks", task_body)["task"]
    assert "presence_scope" not in task
    task_path = prefix + "/relay/tasks/" + task["task_id"]
    query = {key: task_body[key] for key in ("relay_id", "client_request_id")}

    def assert_tasks_denied():
        assert client.get(task_path).status_code == 404
        assert client.get(prefix + "/relay/tasks", params=query).status_code == 404
        assert client.post(task_path + "/cancel").status_code == 404
        post("/relay/tasks", task_body, expected=404)
        post("/relay/tasks", {**task_body, "client_request_id": "foreign"}, expected=404)
        with database() as db:
            assert db.execute(text("SELECT status FROM mobile_relay_tasks")).scalars().all() == ["queued"]

    client.headers.update(_bearer(40, "enterprise"))
    assert_tasks_denied()
    assert observed() == (0, 0, 0)
    client.headers.update(_bearer(39, "admin"))
    assert_tasks_denied()
    assert observed() == (0, 0, 0)
    assert client.get(prefix + "/relay/mobile/desktops").json()["data"]["items"] == []
    post("/relay/mobile/bind-account", binding, expected=404)
    post("/devices/desktop/heartbeat", page)
    assert observed() == (0, 0, 1)
    del client.headers["Authorization"]
    client.headers["X-Session-ID"] = "presence-39-enterprise"
    assert observed() == (1, 1, 1)
    client.headers["X-Session-ID"] = "presence-39-admin"
    assert observed() == (0, 0, 1)
    del client.headers["X-Session-ID"]
    client.headers.update(_bearer(39, "enterprise"))
    with identities.begin() as db:
        db.get(User, 39).tenant_id = 18
    assert_tasks_denied()
    assert observed() == (0, 0, 0)
    post("/relay/mobile/bind-account", binding, expected=404)
    with identities.begin() as db:
        db.get(User, 39).tenant_id = 17
    assert observed() == (1, 1, 1)
    assert client.get(task_path).status_code == 200
    assert client.get(prefix + "/relay/tasks", params=query).status_code == 200
    assert post("/relay/tasks", task_body)["task"]["task_id"] == task["task_id"]
    post(poll, {**creds, "max_tasks": 0})
    assert client.post(task_path + "/cancel").json()["data"]["task"]["status"] == "cancelled"
    pending = {**task_body, "client_request_id": "before-scope-upgrade"}
    historical = post("/relay/tasks", pending)["task"]["task_id"]
    # Re-pairing proves the current desktop scope. It cannot assign historical tasks.
    with database() as db:
        db.execute(text("ALTER TABLE mobile_relay_desktops DROP COLUMN presence_scope"))
        db.execute(text("ALTER TABLE desktop_devices DROP COLUMN presence_scope"))
        db.execute(text("ALTER TABLE mobile_relay_tasks DROP COLUMN presence_scope"))
    assert observed() == (0, 0, 0)
    post("/devices/desktop/heartbeat", page)
    post("/relay/mobile/bind-account", binding)
    assert observed() == (1, 0, 1)
    historical_path = prefix + "/relay/tasks/" + historical
    assert client.get(historical_path).status_code == 404
    lookup = {key: pending[key] for key in ("relay_id", "client_request_id")}
    assert client.get(prefix + "/relay/tasks", params=lookup).status_code == 404
    assert client.post(historical_path + "/cancel").status_code == 404
    post("/relay/tasks", pending, expected=404)
    with database() as db:
        assert db.execute(
            text("SELECT presence_scope, status FROM mobile_relay_tasks WHERE task_id = :id"),
            {"id": historical},
        ).one() == ("", "queued")
    post(poll, {**creds, "max_tasks": 0})
    assert observed() == (1, 1, 1)
    assert client.get(historical_path).status_code == 404
    post("/relay/tasks", pending, expected=404)
    after_upgrade = {**task_body, "client_request_id": "after-scope-upgrade"}
    current = post("/relay/tasks", after_upgrade)["task"]["task_id"]
    assert post("/relay/tasks", after_upgrade)["task"]["task_id"] == current
    cancelled = client.post(prefix + "/relay/tasks/" + current + "/cancel")
    assert cancelled.json()["data"]["task"]["status"] == "cancelled"
    # There is no public relay unbind route. Exercise its persisted revoked state.
    with database() as db:
        db.execute(text("UPDATE mobile_relay_desktops SET status = 'revoked'"))
    post(poll, creds, expected=404)
    assert observed() == (0, 0, 1)
    with database() as db:
        db.query(DesktopDeviceRecord).update(
            {DesktopDeviceRecord.last_seen_at: datetime.now() - timedelta(seconds=121)}
        )
    assert observed() == (0, 0, 0)
    service = relay.MobileRelayService()
    for unknown in ("", None):
        assert service.list_presence_desktops(user_id=39, presence_scope=unknown) == []
    client.headers.update(_bearer(41, "personal"))
    personal = post(
        "/relay/desktop/register",
        {
            "label": platform,
            "device_id": "personal",
            "relay_base_url": "https://relay.example.test",
        },
    )
    paired = post("/relay/mobile/bind-account", {"pairing_code": personal["pairing_code"]})
    assert paired["account_kind"] == "personal"
    client.headers["Authorization"] = "Bearer " + paired["access_token"]
    assert observed() == (1, 0, 0)
    client.headers.update(_bearer(41, "enterprise"))
    assert observed() == (0, 0, 0)
    host.dispose()
    engine.dispose()
