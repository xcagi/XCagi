"""Opt-in actor, database and upstream fixtures for mobile route tests."""

from contextlib import contextmanager
from importlib import import_module
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.fixture
def mobile_api():
    return import_module("app.fastapi_routes.mobile_api_extensions")


@pytest.fixture
def mobile_admin(trusted_actor):
    from app.db.models.user import Session as HostSession

    actor = trusted_actor(user_id=5, role="admin")
    with actor.factory.begin() as db:
        db.get(HostSession, actor.session_row_id).account_kind = "admin"
    return actor


@pytest.fixture
def offline_circle_reports(monkeypatch):
    monkeypatch.setattr(
        "app.domain.app_pure.employee_circle_sync.sync_modstore_reports", AsyncMock(return_value={})
    )


@pytest.fixture
def local_mobile_upstreams(monkeypatch, offline_circle_reports):
    monkeypatch.setattr(
        "app.fastapi_routes.mobile_api_extensions._load_market_ai_employee_profile_index",
        AsyncMock(return_value=({}, False, "")),
    )
    monkeypatch.setattr(
        "app.fastapi_routes.mobile_api_extensions._pairing_rate_allowed", lambda *_args: True
    )


@contextmanager
def group_actor(user_id):
    """Allow the group route gate and supply the account used by its local service."""
    with (
        patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin_or_enterprise",
            return_value=({}, None),
        ),
        patch("app.fastapi_routes.mobile_api_extensions._mobile_group_uid", return_value=user_id),
    ):
        yield


@contextmanager
def admin_actor(user_id):
    """Allow the administration gate and supply the authenticated request user."""
    with (
        patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin",
            return_value=({}, None),
        ),
        patch(
            "app.fastapi_routes.mobile_api_extensions._mobile_request_user_id", return_value=user_id
        ),
    ):
        yield


def mobile_user(uid: int = 1, role: str = "admin"):
    u = MagicMock()
    u.id = uid
    u.tenant_id = None
    u.role = role
    u.username = "tester"
    u.display_name = "Tester"
    u.is_active = True
    u.wx_avatar_url = None
    return u


def enterprise_user():
    user = MagicMock()
    user.id = 1
    user.username = "testuser"
    user.role = "enterprise"
    user.is_active = True
    return user


def context_db(db):
    """Make db usable as a context manager."""
    db.__enter__ = MagicMock(return_value=db)
    db.__exit__ = MagicMock(return_value=False)
    return db


def recoverable_error(mobile_api):
    return list(mobile_api.RECOVERABLE_ERRORS)[0] if mobile_api.RECOVERABLE_ERRORS else Exception
