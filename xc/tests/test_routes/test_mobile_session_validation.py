"""Exercise cold-start session validation through the production mobile router."""

from datetime import timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.db.models.user import Session
from app.fastapi_routes.mobile_api import router
from app.infrastructure.session.session_manager import get_session_manager
from app.security.mobile_jwt import issue_mobile_tokens
from app.utils.time import utc_now_naive
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor

VALIDATE = "/api/mobile/v1/auth/session/validate"
pytestmark = pytest.mark.release_gate


@pytest.fixture
def mobile_validation(monkeypatch):
    monkeypatch.delenv("SESSION_COOKIE_NAME", raising=False)
    monkeypatch.setenv("SECRET_KEY", "synthetic-mobile-validation-key-for-local-tests-only")
    # The route's host identity and session lookups remain real. Keep market calls local.
    entitlements = AsyncMock(return_value={"synthetic-mod"})
    access = AsyncMock(return_value="")
    refresh = Mock(return_value="")
    monkeypatch.setattr(
        "app.enterprise.mod_entitlements.sync_entitlements_for_session", entitlements
    )
    monkeypatch.setattr(
        "app.fastapi_routes.market_account.resolve_valid_market_access_token", access
    )
    monkeypatch.setattr("app.fastapi_routes.market_account.session_market_refresh_token", refresh)

    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        yield client, entitlements, access, refresh


@pytest.mark.parametrize("credential", ["cookie", "configured-cookie", "session-header", "bearer"])
def test_valid_mobile_session_returns_original_owner_and_entitlements(
    credential, mobile_validation, trusted_actor, monkeypatch
):
    client, entitlements, access, refresh = mobile_validation
    owner = trusted_actor()
    session_id = get_session_manager().create_session(owner.user_id)["session_id"]
    if credential in {"cookie", "configured-cookie"}:
        cookie = "session_id"
        if credential == "configured-cookie":
            cookie = "mobile_portal_session"
            monkeypatch.setenv("SESSION_COOKIE_NAME", cookie)
        client.cookies.set(cookie, session_id)
        headers = {}
    elif credential == "session-header":
        headers = {"X-Session-ID": session_id}
    else:
        # A signed mobile JWT keeps its original session even when another valid
        # session for this same owner is present in ambient web credentials.
        other = trusted_actor(user_id=owner.user_id)
        client.cookies.set("session_id", other.session_id)
        token = issue_mobile_tokens(user_id=owner.user_id, session_id=session_id)
        headers = {
            "Authorization": "Bearer " + token["access_token"],
            "X-Session-ID": other.session_id,
        }
    response = client.get(VALIDATE, headers=headers)
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["valid"] is True
    assert data["session_id"] == data["session"]["session_id"] == session_id
    assert data["user"]["id"] == data["session"]["user_id"] == owner.user_id
    assert data["entitled_mod_ids"] == ["synthetic-mod"]
    entitlements.assert_awaited_once_with(session_id)
    access.assert_awaited_once_with(session_id)
    refresh.assert_called_once_with(session_id)


@pytest.mark.parametrize(
    "state", ["absent", "unknown-cookie", "expired", "revoked", "owner-changed"]
)
def test_invalid_session_stops_before_market_readback(state, mobile_validation, trusted_actor):
    client, entitlements, access, refresh = mobile_validation
    owner = trusted_actor()
    session_id = get_session_manager().create_session(owner.user_id)["session_id"]
    headers = {}
    if state == "unknown-cookie":
        client.cookies.set("session_id", "unknown-test-session")
    elif state != "absent":
        if state == "owner-changed":
            # Invalidate the original binding in the isolated host database.
            other = trusted_actor()
            token = issue_mobile_tokens(user_id=owner.user_id, session_id=session_id)
            headers = {"Authorization": "Bearer " + token["access_token"]}
        else:
            client.cookies.set("session_id", session_id)
        with owner.factory.begin() as db:
            session = db.query(Session).filter_by(session_id=session_id).one()
            if state == "expired":
                session.expires_at = utc_now_naive() - timedelta(minutes=5)
            elif state == "revoked":
                db.delete(session)
            else:
                session.user_id = other.user_id
    response = client.get(VALIDATE, headers=headers)
    assert response.status_code == 401
    assert response.json()["data"]["valid"] is False
    entitlements.assert_not_awaited()
    access.assert_not_awaited()
    refresh.assert_not_called()
