"""企业端 / 管理端分壳会话 Cookie 隔离。"""

from __future__ import annotations

import pytest
from starlette.requests import Request

from app.infrastructure.auth.client_shell_session import (
    ADMIN_SHELL,
    attach_session_cookie,
    client_shell_from_request,
    resolve_session_id_from_request,
    session_cookie_name_for_request,
    session_cookie_name_for_shell,
)
from app.infrastructure.auth.dependencies import session_id_from_request


def _make_request(
    *,
    shell: str = "enterprise",
    cookie_header: str = "",
) -> Request:
    hdrs: list[tuple[bytes, bytes]] = [(b"x-xcmax-client-shell", shell.encode())]
    if cookie_header:
        hdrs.append((b"cookie", cookie_header.encode()))
    scope = {
        "type": "http",
        "headers": hdrs,
        "method": "GET",
        "path": "/",
        "client": ("127.0.0.1", 12345),
    }
    return Request(scope)


def test_session_cookie_name_by_shell_header() -> None:
    admin_req = _make_request(shell="admin")
    ent_req = _make_request(shell="enterprise")
    assert session_cookie_name_for_request(admin_req) == "admin_session_id"
    assert session_cookie_name_for_request(ent_req) == "session_id"
    assert client_shell_from_request(admin_req) == ADMIN_SHELL


@pytest.mark.parametrize("resolve", [resolve_session_id_from_request, session_id_from_request])
def test_resolve_session_id_uses_shell_cookie(resolve) -> None:
    admin_req = _make_request(
        shell="admin",
        cookie_header="admin_session_id=adm-sid; session_id=ent-sid",
    )
    ent_req = _make_request(
        shell="enterprise",
        cookie_header="admin_session_id=adm-sid; session_id=ent-sid",
    )
    assert resolve(admin_req) == "adm-sid"
    assert resolve(ent_req) == "ent-sid"


@pytest.mark.parametrize("resolve", [resolve_session_id_from_request, session_id_from_request])
def test_other_shell_cookie_cannot_supply_identity(resolve) -> None:
    assert resolve(_make_request(shell="admin", cookie_header="session_id=ent-sid")) == ""
    assert (
        resolve(_make_request(shell="enterprise", cookie_header="admin_session_id=adm-sid")) == ""
    )


def test_attach_session_cookie_writes_separate_names() -> None:
    from fastapi.responses import JSONResponse

    admin_req = _make_request(shell="admin")
    ent_req = _make_request(shell="enterprise")
    admin_resp = attach_session_cookie(JSONResponse({}), "sid-admin", admin_req)
    ent_resp = attach_session_cookie(JSONResponse({}), "sid-ent", ent_req)
    assert admin_resp.headers.get("set-cookie", "").startswith("admin_session_id=")
    assert ent_resp.headers.get("set-cookie", "").startswith("session_id=")
    assert session_cookie_name_for_shell(ADMIN_SHELL) == "admin_session_id"



def test_password_login_cookie_roundtrip_and_logout_are_shell_isolated(monkeypatch) -> None:
    """Exercise the real route wiring, not just the cookie helper."""
    from unittest.mock import AsyncMock, MagicMock

    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient

    from app.fastapi_routes.domains.auth import routes

    monkeypatch.delenv("SESSION_COOKIE_NAME", raising=False)
    monkeypatch.delenv("ADMIN_SESSION_COOKIE_NAME", raising=False)
    monkeypatch.delenv("SESSION_COOKIE_SECURE", raising=False)
    monkeypatch.setattr("app.mod_sdk.product_skus.resolve_product_sku", lambda: "enterprise")

    async def login(**kwargs):
        kind = kwargs["account_kind"]
        return {"success": True, "session_id": f"{kind}-session", "account_kind": kind}, None

    monkeypatch.setattr("app.application.enterprise_login_flow.run_market_first_login", AsyncMock(side_effect=login))
    service = MagicMock()
    service.logout.return_value = True
    monkeypatch.setattr("app.application.auth_app_service.get_auth_app_service", lambda: service)
    monkeypatch.setattr("app.fastapi_routes.market_account.clear_session_market_token", MagicMock())
    monkeypatch.setattr("app.enterprise.mod_entitlements.clear_session_entitlements", MagicMock())

    app = FastAPI()
    app.add_api_route("/api/auth/login", routes.auth_login, methods=["POST"])
    app.add_api_route("/api/auth/logout", routes.auth_logout, methods=["POST"])

    @app.get("/session-readback")
    def readback(request: Request):
        return {"session_id": session_id_from_request(request)}

    with TestClient(app) as client:
        enterprise = {"X-XCMAX-Client-Shell": "enterprise"}
        admin = {"X-XCMAX-Client-Shell": "admin"}
        for shell, headers in (("enterprise", enterprise), ("admin", admin)):
            response = client.post(
                "/api/auth/login",
                headers=headers,
                json={"username": "fixture", "password": "fixture-password", "account_kind": shell},
            )
            assert response.status_code == 200
            assert response.json()["success"] is True
            cookie = "admin_session_id" if shell == "admin" else "session_id"
            assert client.cookies.get(cookie) == f"{shell}-session"
            assert "HttpOnly" in response.headers["set-cookie"]
            assert client.get("/session-readback", headers=headers).json() == {
                "session_id": f"{shell}-session"
            }

        assert client.get("/session-readback", headers=enterprise).json() == {
            "session_id": "enterprise-session"
        }
        assert client.get("/session-readback", headers=admin).json() == {
            "session_id": "admin-session"
        }
        response = client.post("/api/auth/logout", headers=admin)
        assert response.status_code == 200
        service.logout.assert_called_once_with("admin-session")
        assert client.get("/session-readback", headers=admin).json() == {"session_id": ""}
        assert client.get("/session-readback", headers=enterprise).json() == {
            "session_id": "enterprise-session"
        }
