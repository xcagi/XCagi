"""Shared helpers for FastAPI route registration."""

from __future__ import annotations

import importlib
import logging
import os
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException, Request

from app.runtime_integrity import record_runtime_component
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def require_execution_host(request: Request) -> None:
    """Reject core actions on peers and with credentials issued for cloud relay only."""
    from app.node_role import company_platform_host, passive_node_enabled
    from app.security.mobile_jwt import mobile_bearer_requires_desktop

    if passive_node_enabled() or mobile_bearer_requires_desktop(
        request.headers.get("authorization", "")
    ):
        raise HTTPException(status_code=503, detail="desktop_host_required")
    if company_platform_host():
        from app.infrastructure.auth.agent_mod_scope import company_control_session
        from app.infrastructure.auth.agent_principal import require_agent_principal

        principal = require_agent_principal(request, x_user_id=None)
        if not company_control_session(principal.actor_authorization):
            raise HTTPException(status_code=503, detail="desktop_host_required")


def is_ci_strict() -> bool:
    """When CI=1, optional route import failures should fail the build."""
    return os.environ.get("CI", "").strip().lower() in ("1", "true", "yes", "on")


def import_and_mount(app: FastAPI, module_path: str, router_attr: str, prefix: str) -> None:
    """Record the mount result without changing the caller's exception strategy."""
    ok = False
    try:
        module = importlib.import_module(module_path)
        router = getattr(module, router_attr)
        if prefix:
            app.include_router(router, prefix=prefix)
        else:
            app.include_router(router)
        ok = True
    finally:
        record_runtime_component(
            app,
            f"route:{module_path}:{router_attr}:{prefix}",
            ok=ok,
            detail="" if ok else "Route registration failed",
        )


def try_include_router(
    app: FastAPI,
    name: str,
    loader: Callable[[], APIRouter],
    *,
    prefix: str | None = None,
    tags: list[str] | None = None,
    required_in_ci: bool = False,
    log_level: int = logging.WARNING,
    **include_kwargs: Any,
) -> bool:
    """Import and mount a router; re-raise in CI when ``required_in_ci``."""
    try:
        router = loader()
        kwargs = dict(include_kwargs)
        if prefix is not None:
            kwargs["prefix"] = prefix
        if tags is not None:
            kwargs["tags"] = tags
        app.include_router(router, **kwargs)
        logger.info("Registered %s", name)
        return True
    except RECOVERABLE_ERRORS as exc:
        if is_ci_strict() and required_in_ci:
            raise RuntimeError(f"Required route mount failed in CI: {name}") from exc
        logger.log(log_level, "%s not available: %s", name, exc)
        return False


def try_call_register(
    app: FastAPI,
    name: str,
    register_fn: Callable[[FastAPI], None],
    *,
    required_in_ci: bool = False,
) -> bool:
    """Call a register function; re-raise in CI when ``required_in_ci``."""
    try:
        register_fn(app)
        logger.info("Registered %s", name)
        return True
    except RECOVERABLE_ERRORS as exc:
        if is_ci_strict() and required_in_ci:
            raise RuntimeError(f"Required route registration failed in CI: {name}") from exc
        logger.warning("%s skipped: %s", name, exc)
        return False
