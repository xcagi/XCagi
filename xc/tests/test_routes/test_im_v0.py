"""IM V0 API 冒烟。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _im_sqlite_db(monkeypatch: pytest.MonkeyPatch, tmp_path):
    """``sqlite://`` 在 SQLAlchemy 下无法持久化表；IM 测试使用临时文件库。"""
    db_file = tmp_path / "im_v0_test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    from datetime import timedelta

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.db.db_base import Base
    from app.db.init_db import ensure_sqlite_im_bootstrap, init_im_tables
    from app.db.models.user import Session as UserSession
    from app.db.models.user import User
    from app.domain.shared_services.session_service import SessionService
    from app.fastapi_routes import im_routes
    from app.utils.time import utc_now_naive

    engine = create_engine(f"sqlite:///{db_file}")
    session_factory = sessionmaker(bind=engine)
    monkeypatch.setattr("app.db.HostSessionLocal", session_factory)
    monkeypatch.setattr(
        "app.application.facades.session_facade.get_session_service", SessionService
    )
    monkeypatch.setattr(im_routes, "get_host_engine", lambda: engine)
    monkeypatch.setattr(im_routes, "HostSessionLocal", session_factory)
    monkeypatch.setattr(im_routes, "_schema_ready", False)
    # Lifespan starts background task dispatchers as well as the IM router, so
    # the isolated database must contain the complete current application
    # schema (not only the tables directly asserted by this file).
    Base.metadata.create_all(engine, checkfirst=True)
    init_im_tables(engine)
    ensure_sqlite_im_bootstrap(engine, swallow_errors=False)
    with session_factory() as session:
        for uid, username in [(1, "im_u1"), (2, "im_u2"), (9, "im_u9")]:
            if session.get(User, uid) is None:
                session.add(
                    User(
                        id=uid,
                        username=username,
                        password="test-hash",
                        display_name=username,
                        is_active=True,
                    )
                )
            session.add(
                UserSession(
                    user_id=uid,
                    session_id=f"im-session-{uid}",
                    expires_at=utc_now_naive() + timedelta(hours=1),
                )
            )
        session.commit()
    yield
    engine.dispose()


@pytest.fixture(autouse=True)
def _disable_lan_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAN_GUARD_ENABLED", "0")
    from app.security.lan_config import reset_lan_config_cache
    from app.security.lan_settings_store import LanSettingsOverride

    monkeypatch.setattr(
        "app.security.lan_settings_store.load_overrides",
        lambda: LanSettingsOverride(enabled=False),
    )
    reset_lan_config_cache()


def _csrf_headers(client: TestClient, user_id: str) -> dict[str, str]:
    client.get("/api/health")
    token = client.cookies.get("csrf_token") or ""
    return {"X-Session-ID": f"im-session-{user_id}", "X-CSRF-Token": token}


def test_im_direct_conversation_and_message(client: TestClient):
    h1 = _csrf_headers(client, "1")
    h2 = _csrf_headers(client, "2")

    r = client.post(
        "/api/im/conversations/direct",
        json={"peer_user_id": 2},
        headers=h1,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("success") is True
    conv_id = body["conversation"]["id"]

    r2 = client.post(
        f"/api/im/conversations/{conv_id}/messages",
        json={"body": "hello im v0"},
        headers=h1,
    )
    assert r2.status_code == 200, r2.text
    assert r2.json().get("success") is True

    r3 = client.get(
        f"/api/im/conversations/{conv_id}/messages",
        params={"user_id": 2},
        headers=h2,
    )
    assert r3.status_code == 200, r3.text
    msgs = r3.json().get("messages") or []
    assert any(m.get("body") == "hello im v0" for m in msgs)

    r4 = client.get("/api/im/conversations", headers=h1)
    assert r4.status_code == 200
    assert any(c["id"] == conv_id for c in r4.json().get("conversations") or [])


def test_im_websocket_ping(client: TestClient):
    with client.websocket_connect("/ws/im?session_id=im-session-9") as ws:
        ws.send_text("ping")
        data = ws.receive_text()
        assert "pong" in data


def test_im_websocket_rejects_unverified_user_id(client: TestClient, monkeypatch):
    from starlette.websockets import WebSocketDisconnect

    monkeypatch.setenv("FHD_ALLOW_X_USER_ID_HEADER", "1")
    with client.websocket_connect("/ws/im?user_id=9", headers={"X-User-ID": "9"}) as ws:
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
    assert closed.value.code == 4401
