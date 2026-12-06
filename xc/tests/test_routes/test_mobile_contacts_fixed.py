"""/contacts/fixed 端点集成守卫:完整路径 + 端 gating 真生效。"""

from __future__ import annotations

import importlib
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import Request


def _ext():
    return importlib.import_module("app.fastapi_routes.mobile_api_extensions")


def _user():
    u = MagicMock()
    u.id = 1
    u.username = "tester"
    return u


def _payload(result):
    if hasattr(result, "body"):
        return json.loads(result.body)
    return result


@pytest.mark.asyncio
async def test_fixed_unauthorized_401():
    ext = _ext()
    result = await ext.get_mobile_fixed_contacts(request=MagicMock(), user=None)
    assert result.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("account_kind", "current_session", "side", "name"),
    [
        ("admin", True, "admin", "小X"),
        ("admin_portal", True, "admin", "小X"),
        ("admin_portal", False, "enterprise", "小C"),
        ("enterprise", True, "enterprise", "小C"),
    ],
)
async def test_fixed_contacts_use_current_platform_session(
    monkeypatch, account_kind, current_session, side, name
):
    from app.fastapi_routes.mobile_extensions import admin_helpers

    user = _user()
    user.role = "owner"
    payload = {
        "typ": "access",
        "account_kind": account_kind,
        "session_id": "mobile-contact-test",
        "user_id": user.id,
    }
    monkeypatch.setattr(admin_helpers, "_mobile_session_meta", lambda request: payload)
    monkeypatch.setattr("app.security.mobile_jwt.verify_mobile_jwt", lambda token: payload)
    monkeypatch.setattr(
        "app.infrastructure.auth.mobile_session.current_mobile_admin",
        lambda uid, sid: (
            user if current_session and (uid, sid) == (user.id, payload["session_id"]) else None
        ),
    )
    request = Request({"type": "http", "headers": [(b"authorization", b"Bearer test")]})
    data = _payload(await _ext().get_mobile_fixed_contacts(request=request, user=user))["data"]
    assert data["side"] == side
    assert data["top"][0]["name"] == name
    kinds = [e["kind"] for e in data["top"] + data["bottom"]]
    assert ("dedicated_cs" in kinds) == (side == "enterprise")
    assert ("super" in kinds) == (side == "admin")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("gate_result", "display_options"),
    [
        ({"account_kind": "admin_portal"}, {"assistant_side": "admin"}),
        ({"account_kind": "enterprise"}, {}),
        (SimpleNamespace(account_kind="admin_portal"), {}),
    ],
    ids=["verified-portal", "enterprise", "principal-only"],
)
async def test_group_display_keeps_existing_group_mode(monkeypatch, gate_result, display_options):
    from unittest.mock import Mock

    ext = _ext()
    service = Mock(return_value=SimpleNamespace(list_groups=lambda user_id: []))
    monkeypatch.setattr(ext, "AiGroupChatService", service)
    monkeypatch.setattr(ext, "_mobile_group_mode", lambda request: "enterprise")
    monkeypatch.setattr(ext, "_mobile_group_uid", lambda request, user: 1)
    monkeypatch.setattr(
        ext,
        "_require_mobile_admin_or_enterprise",
        lambda request, user: (gate_result, None),
    )
    await ext.mobile_ai_groups_list(request=Request({"type": "http", "headers": []}), user=_user())
    service.assert_called_once_with(mode="enterprise", **display_options)
