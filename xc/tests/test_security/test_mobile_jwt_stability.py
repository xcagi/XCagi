"""移动端 JWT：稳定签名密钥 + refresh 会话有效性校验。"""

from __future__ import annotations

import pytest

from tests.fixtures.backend_ci_isolation import isolated_login_host_db as isolated_login_host_db
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor

from app.security import jwt_signing_key as signing_key
from app.security import mobile_jwt


@pytest.fixture(autouse=True)
def _reset_signing_key(monkeypatch):
    monkeypatch.delenv("SECRET_KEY", raising=False)
    monkeypatch.delenv("XCAGI_SECRET_KEY", raising=False)
    signing_key._cached_path = None
    signing_key._cached_secret = None
    signing_key._process_secret = None
    yield
    signing_key._cached_path = None
    signing_key._cached_secret = None
    signing_key._process_secret = None


def test_env_secret_takes_precedence(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "stable-test-secret-at-least-32-bytes")
    assert signing_key.resolve_jwt_signing_key() == "stable-test-secret-at-least-32-bytes"


def test_persisted_secret_survives_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    tokens = mobile_jwt.issue_mobile_tokens(user_id=7, session_id="session-7")

    # 模拟进程重启：清空模块内缓存后，仍应读回同一密钥并验签通过。
    signing_key._cached_path = None
    signing_key._cached_secret = None
    signing_key._process_secret = None

    payload = mobile_jwt.verify_mobile_jwt(tokens["access_token"])
    assert payload is not None
    assert payload["user_id"] == 7
    assert (tmp_path / ".jwt-signing-secret").is_file()


def test_refresh_rejected_when_session_no_longer_exists(isolated_login_host_db):
    tokens = mobile_jwt.issue_mobile_tokens(user_id=7, session_id="session-dead")
    assert mobile_jwt.refresh_mobile_access_token(tokens["refresh_token"]) is None


def test_refresh_allowed_when_session_is_live(trusted_actor):
    actor = trusted_actor(user_id=7)
    tokens = mobile_jwt.issue_mobile_tokens(user_id=actor.user_id, session_id=actor.session_id)
    rotated = mobile_jwt.refresh_mobile_access_token(tokens["refresh_token"])
    assert rotated is not None
    assert mobile_jwt.verify_mobile_jwt(rotated["access_token"])["user_id"] == 7


def test_relay_refresh_requires_only_durable_claim(isolated_login_host_db):
    tokens = mobile_jwt.issue_mobile_tokens(user_id=7, session_id="mobile-relay-abc123")
    assert mobile_jwt.refresh_mobile_access_token(tokens["refresh_token"]) is not None
    assert mobile_jwt.refresh_mobile_access_token(tokens["refresh_token"]) is None


def test_legacy_refresh_needs_reauthentication(monkeypatch):
    import jwt

    tokens = mobile_jwt.issue_mobile_tokens(user_id=7, session_id="mobile-relay-test")
    payload = mobile_jwt.verify_mobile_jwt(tokens["refresh_token"])
    del payload["refresh_protocol"]
    legacy = jwt.encode(payload, mobile_jwt._secret_key(), algorithm=mobile_jwt.MOBILE_JWT_ALG)
    monkeypatch.setattr(
        "app.db.session.get_host_db", lambda: pytest.fail("legacy claim reached DB")
    )
    assert mobile_jwt.refresh_mobile_access_token(legacy) is None
    assert mobile_jwt.verify_mobile_jwt(tokens["access_token"])["typ"] == "access"


def test_refresh_storage_failure_is_retryable_at_http_boundary(monkeypatch, isolated_login_host_db):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.exc import OperationalError

    from app.fastapi_routes.mobile_api import router

    app = FastAPI()
    app.include_router(router)
    tokens = mobile_jwt.issue_mobile_tokens(user_id=7, session_id="mobile-relay-test")
    body = {"refresh_token": tokens["refresh_token"]}

    def unavailable(*args, **kwargs):
        raise OperationalError("synthetic unavailable", {}, None)

    with TestClient(app) as client:
        with monkeypatch.context() as patch:
            patch.setattr(mobile_jwt, "consume_refresh_jti", unavailable)
            assert client.post("/api/mobile/v1/auth/refresh", json=body).status_code == 503
        assert client.post("/api/mobile/v1/auth/refresh", json=body).status_code == 200
        assert client.post("/api/mobile/v1/auth/refresh", json=body).status_code == 401
