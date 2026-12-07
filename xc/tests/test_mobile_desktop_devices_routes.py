"""桌面设备心跳/在线状态接口单测。"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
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


class _FakeUser:
    id = 39
    tenant_id = "tenant-a"


def _client(ports: DesktopDeviceRoutesPorts) -> TestClient:
    app = FastAPI()
    routes = DesktopDeviceRoutes(ports, lambda: _FakeUser())
    app.include_router(routes.router, prefix="/api/mobile/v1")
    return TestClient(app)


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
            paired_desktops=lambda _: [],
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
            paired_desktops=lambda _: [],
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

    monkeypatch.setattr(relay, "get_db", database)
    monkeypatch.setattr(ext.backends, "database", database)
    user = SimpleNamespace(id=39, tenant_id="tenant-a", is_active=True, username="presence")
    app = FastAPI()
    app.include_router(ext.extension_router, prefix="/api/mobile/v1")
    app.dependency_overrides[ext.get_mobile_user] = lambda: user
    client = TestClient(app, client=("127.0.0.1", 50000))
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
    desktop = post(
        "/relay/desktop/register",
        {
            "label": platform,
            "device_id": "shared-name",
            "relay_base_url": "https://relay.example.test",
            "capabilities": {"platform": platform},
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

    user.id = 40
    assert observed() == (0, 0, 0)
    user.id = 39
    user.tenant_id = ""
    assert presence()["active_web_session_count"] == 0
    user.tenant_id = "tenant-a"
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
    engine.dispose()
