"""Shared fixtures / import-order guards for route tests.

torch is imported lazily and transitively by several FastAPI endpoints (via
``app.application`` → ``app.ai_engines.bert``). When the *first* torch import
happens inside Starlette ``TestClient``'s anyio worker thread, the native
extension initializes off the main thread and segfaults on macOS/arm64.

Pre-importing torch here — on the main thread, before any TestClient request —
side-steps that crash. It is a best-effort no-op when torch is not installed
(desktop / slim-server builds), matching the optional-torch posture in
``app/ai_engines/__init__.py``.
"""

from __future__ import annotations

import pytest

from app.utils.operational_errors import BOUNDARY_ERRORS

try:  # pragma: no cover - environment dependent
    import torch
except BOUNDARY_ERRORS:
    pass


@pytest.fixture
def digest_admin_branch(monkeypatch):
    """Opt in only for digest business-branch units; HTTP auth tests use the real gate."""
    monkeypatch.setattr(
        "app.fastapi_routes.xcmax_admin._require_market_admin_session", lambda request: None
    )


@pytest.fixture
def sync_stream_request(monkeypatch):
    """Verified reader for synthetic stream transport tests; real-session coverage is separate."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from starlette.requests import Request

    from app.fastapi_routes import xcmax_admin

    monkeypatch.setattr(
        "app.infrastructure.auth.dependencies.get_logged_in_user",
        lambda request: SimpleNamespace(id=7, tenant_id=11),
    )
    monkeypatch.setattr(xcmax_admin, "_require_market_admin_session", lambda request: None)
    monkeypatch.setattr(xcmax_admin, "SYNC_POLL_INTERVAL_S", 0)

    def make(status_only=False):
        query = b"view=status" if status_only else b""
        req = Request({"type": "http", "headers": [], "query_string": query})
        req.is_disconnected = AsyncMock(return_value=False)
        req.state.sync_subscriber = xcmax_admin._synchronization._stream_subscriber(req)
        return req

    return make


@pytest.fixture
def workspace_prefs_app():
    """Mount the production workspace preferences router in a fresh app for each test."""
    from fastapi import FastAPI

    from app.fastapi_routes.workspace_prefs_routes import router

    app = FastAPI()
    app.include_router(router)
    return app
