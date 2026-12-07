"""Common FastAPI client, requests and administrator execution gates."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    from app.fastapi_routes import xcmax_admin

    app = FastAPI()
    app.include_router(xcmax_admin.router)
    return TestClient(app, raise_server_exceptions=False)


def admin_request(cookies: dict | None = None, headers: dict | None = None) -> MagicMock:
    req = MagicMock(spec=Request)
    req.cookies = cookies or {}
    req.headers = headers or {}
    return req


def admin_request_with_query(cookies=None, headers=None):
    request = admin_request(cookies, headers)
    request.query_params = {}
    return request


def authenticated_admin():
    """Patch _require_market_admin_session to return None (admin OK)."""
    return patch(
        "app.fastapi_routes.xcmax_admin._require_market_admin_session",
        return_value=None,
    )


def session_cookie(sid: str = "sid123"):
    return patch(
        "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
        return_value=sid,
    )


@contextmanager
def employee_execution_session():
    """Mirror the session, tenant and permission checks before local execution."""
    user = MagicMock(id=1)
    with (
        patch(
            "app.fastapi_routes.domains.misc.helpers._session_id_from_request", return_value="sid"
        ),
        patch("app.infrastructure.auth.dependencies.resolve_session_user", return_value=user),
        patch(
            "app.application.session_account_meta.enrich_session_meta_with_tenant",
            return_value={"tenant_id": 1, "account_kind": "admin"},
        ),
        patch("app.application.auth_permission_resolver.require_allowed", return_value=None),
    ):
        yield


def assert_admin_list(client, operation, path):
    with patch(operation, new=AsyncMock(return_value={"success": True, "data": []})):
        response = client.get(path)
    assert response.status_code == 200


def assert_admin_dispatch(client, path, field, value):
    with patch(
        "app.fastapi_routes.xcmax_admin._market_admin_proxy",
        new=AsyncMock(return_value={"success": True}),
    ):
        response = client.post(path, json={field: value})
    assert response.status_code == 200
