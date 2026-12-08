"""FastAPI lifespan 延后加载：桌面冷启先监听 HTTP，重服务后台补齐。"""

from __future__ import annotations

import asyncio
import logging
import os

from fastapi import FastAPI

from app.runtime_integrity import record_runtime_component
from app.utils.operational_errors import BOUNDARY_ERRORS

logger = logging.getLogger(__name__)


def _desktop_fast_start_enabled() -> bool:
    raw = os.environ.get("XCAGI_DESKTOP_FAST_START", "1").strip().lower()
    return raw not in {"0", "false", "off", "no"}


def _ensure_spa_fallback_after_deferred(app: FastAPI) -> None:
    """deferred / Mod 路由若追加在 SPA catch-all 之后，GET /api/* 会被吞成 404。"""
    from app.fastapi_routes.spa_fallback import ensure_spa_fallback_last

    ensure_spa_fallback_last(app)


async def _deferred_route_registration(app: FastAPI) -> None:
    if not getattr(app.state, "deferred_routes_pending", False):
        return
    from app.fastapi_app.startup_timing import mark_startup
    from app.fastapi_routes import register_deferred_routes

    await asyncio.to_thread(register_deferred_routes, app)
    await asyncio.to_thread(_ensure_spa_fallback_after_deferred, app)
    app.state.deferred_routes_pending = False
    mark_startup("routes_ready")


async def _deferred_mod_bootstrap(app: FastAPI) -> None:
    if not getattr(app.state, "mods_deferred_bootstrap", False):
        return
    if getattr(app.state, "mods_routes_loaded", False):
        app.state.mods_deferred_bootstrap = False
        return
    from app.fastapi_app.mod_startup import bootstrap_mod_extensions_sync

    await asyncio.to_thread(bootstrap_mod_extensions_sync, app)
    app.state.mods_deferred_bootstrap = False


async def _deferred_heavy_startup(app: FastAPI) -> None:
    """Mod 分阶段挂载 + NeuroBus / 员工调度 / 云中继等，不阻塞 uvicorn 首包。"""
    from app.fastapi_app.startup_timing import mark_startup

    async def stage(name, work, *, required=True):
        try:
            await work()
        except BOUNDARY_ERRORS as exc:
            logger.exception("Deferred startup stage failed: %s", name)
            record_runtime_component(app, name, ok=False, required=required, detail=type(exc).__name__)
            return False
        record_runtime_component(app, name, ok=True, required=required)
        return True

    # Route and Mod registration mutate the same router. Serialize them and isolate failures.
    routes_ok = await stage("deferred_routes", lambda: _deferred_route_registration(app))
    mods_ok = await stage("deferred_mods", lambda: _deferred_mod_bootstrap(app))
    # Mod 后台挂载也可能再追加路由；再顶一次 SPA 到末尾。
    spa_ok = await stage("deferred_spa", lambda: asyncio.to_thread(_ensure_spa_fallback_after_deferred, app))

    async def deliverable():
        from app.mod_sdk.desktop_deliverable import ensure_deliverable_runtime

        await ensure_deliverable_runtime(app)

    async def performance():
        from app.utils.performance.performance_initializer import (
            init_performance_optimization_deferred,
        )

        await init_performance_optimization_deferred(app)
        mark_startup("performance_optimizer_ready")

    deliverable_ok = await stage("deferred_deliverable", deliverable)
    await stage("deferred_performance", performance, required=False)

    from app.fastapi_app.lifespan import (
        _init_employee_runtime_async,
        _init_mobile_relay_desktop_async,
        _init_neuro_ddd_async,
        _start_desktop_schedulers,
    )

    neuro_ok = await stage("deferred_neuro", lambda: _init_neuro_ddd_async(app))
    employee_ok = await stage("deferred_employee", lambda: _init_employee_runtime_async(app))
    relay_ok = await stage("deferred_relay", lambda: _init_mobile_relay_desktop_async(app), required=False)
    schedulers_ok = await stage("deferred_schedulers", lambda: asyncio.to_thread(_start_desktop_schedulers))
    if all((routes_ok, mods_ok, spa_ok, deliverable_ok, neuro_ok, employee_ok, schedulers_ok)):
        mark_startup("deferred_heavy_ready")
    if not relay_ok:
        logger.warning("Deferred mobile relay remains degraded")


async def _observe_deferred_startup(app: FastAPI) -> None:
    try:
        await _deferred_heavy_startup(app)
    except BOUNDARY_ERRORS as exc:
        record_runtime_component(app, "deferred_startup", ok=False, required=True, detail=type(exc).__name__)
        logger.exception("Deferred startup ended unexpectedly")
    else:
        failed = any(
            not value.get("ok") and value.get("required")
            for name, value in (getattr(app.state, "runtime_components", {}) or {}).items()
            if name.startswith("deferred_") and name != "deferred_startup"
        )
        record_runtime_component(
            app, "deferred_startup", ok=not failed, required=True,
            detail="required deferred stage failed" if failed else "",
        )


async def schedule_deferred_heavy_startup(app: FastAPI) -> None:
    if not _desktop_fast_start_enabled():
        return
    existing = getattr(app.state, "deferred_startup_task", None)
    if existing and not existing.done():
        return
    record_runtime_component(app, "deferred_startup", ok=False, required=True, detail="initializing")
    app.state.deferred_startup_task = asyncio.create_task(
        _observe_deferred_startup(app),
        name="xcagi-deferred-heavy-startup",
    )


async def cancel_deferred_heavy_startup(app: FastAPI) -> None:
    task = getattr(app.state, "deferred_startup_task", None)
    if not task:
        return
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except BOUNDARY_ERRORS as exc:
        record_runtime_component(app, "deferred_startup", ok=False, required=True, detail=type(exc).__name__)
        logger.exception("Deferred startup ended unexpectedly")
