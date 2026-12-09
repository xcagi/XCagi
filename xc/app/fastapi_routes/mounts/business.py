"""Route mount: business routers via RouteRegistry."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.fastapi_routes._route_helpers import import_and_mount, is_ci_strict
from app.fastapi_routes.registry import RouteRegistry
from app.http.route_inventory import iter_effective_routes
from app.runtime_integrity import record_runtime_component
from app.utils.operational_errors import BOUNDARY_ERRORS, RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)

_DESKTOP_REQUIRED_ROUTES = {
    "purchase",
    "inventory",
    "finance",
    "reports",
    "mods",
    "workspace_prefs",
    "business_bridge",
    "mod_store",
    "elt_api",
    "elt_sources",
}


def _mod_taiyangniao_pro_exposes_attendance_api() -> bool:
    """仅当 taiyangniao-pro 的 /api/mod/* 已实际挂载时，跳过宿主 compat 层。"""
    try:
        from app.infrastructure.mods.mod_manager import get_mod_manager

        return "taiyangniao-pro" in get_mod_manager()._http_routes_registered
    except RECOVERABLE_ERRORS:
        return False


def _bundled_taiyangniao_pro_exposes_attendance_api() -> bool:
    """Detect the bundled taiyangniao-pro blueprint before Mod routes are mounted.

    blueprints.py 拆分后，attendance 标记可能位于同一 backend 目录内的其他模块（如 attendance_routes.py），
    故按该目录下全部 *.py 的拼接文本判定，四个标记齐全才算命中。
    """
    from app.mod_sdk.mod_source_paths import mod_source_dir

    fhd_root = Path(__file__).resolve().parents[3]
    source = mod_source_dir("taiyangniao-pro", repo_root=fhd_root)
    candidates = [
        fhd_root / "XCAGI" / "mods" / "taiyangniao-pro" / "backend" / "blueprints.py",
    ]
    if source is not None:
        candidates.insert(0, source / "backend" / "blueprints.py")
    for file_path in candidates:
        try:
            if not file_path.is_file():
                continue
            backend_dir = file_path.parent
            text = "\n".join(
                py_file.read_text(encoding="utf-8", errors="ignore")
                for py_file in sorted(backend_dir.glob("*.py"))
            )
        except OSError:
            continue
        if (
            "register_fastapi_routes" in text
            and "/attendance/rules" in text
            and "/attendance/convert-upload" in text
            and "/attendance/download" in text
        ):
            return True
    return False


def _load_taiyangniao_attendance_compat_router():
    if (
        _mod_taiyangniao_pro_exposes_attendance_api()
        or _bundled_taiyangniao_pro_exposes_attendance_api()
    ):
        from fastapi import APIRouter

        logger.info(
            "Skip taiyangniao_attendance_compat routes: taiyangniao-pro mod already exposes attendance API"
        )
        return APIRouter(tags=["sunbird-attendance-compat-skipped"])
    return __import__("app.legacy.routes.taiyangniao_attendance_compat", fromlist=["router"]).router


def _load_mobile_api_router():
    """Load mobile route components before returning their shared public router."""
    # mobile_api_extensions imports the stable get_mobile_user dependency from
    # mobile_api; import it first so it can attach a fully built extension router
    # without the former partially initialized circular-import path.
    __import__("app.fastapi_routes.mobile_api_extensions", fromlist=["extension_router"])
    return __import__("app.fastapi_routes.mobile_api", fromlist=["router"]).router


def _mount(
    registry: RouteRegistry,
    name: str,
    loader,
    *,
    priority: int = 50,
    prefix: str | None = None,
    tags: list[str] | None = None,
    required_in_ci: bool = False,
    **kwargs,
) -> None:
    try:
        router = loader()
    except BOUNDARY_ERRORS as exc:
        if is_ci_strict() and required_in_ci:
            raise RuntimeError(f"Required route mount failed in CI: {name}") from exc
        if registry.app is not None:
            record_runtime_component(
                registry.app,
                f"business_route:{name}",
                ok=False,
                required=name in _DESKTOP_REQUIRED_ROUTES,
                detail=f"business route unavailable: {name}",
            )
        logger.exception("business route unavailable: %s", name)
        return

    registry.register_router(
        name,
        router,
        priority=priority,
        prefix=prefix,
        tags=tags,
        **kwargs,
    )
    if registry.app is not None:
        record_runtime_component(
            registry.app,
            f"business_route:{name}",
            ok=True,
            required=name in _DESKTOP_REQUIRED_ROUTES,
        )


def register_business_routes(app: FastAPI, registry: RouteRegistry) -> None:
    """Register business API routers (deduplicated via registry)."""
    if registry.app is None:
        registry.app = app

    _mount(
        registry,
        "xcmax_admin",
        lambda: __import__("app.fastapi_routes.xcmax_admin", fromlist=["router"]).router,
        priority=10,
    )
    _mount(
        registry,
        "xiaoc_admin_context",
        lambda: __import__("app.fastapi_routes.xiaoc_admin_context", fromlist=["router"]).router,
        priority=10,
    )
    _mount(
        registry,
        "order_bridge_webhook",
        lambda: __import__("app.fastapi_routes.order_event_webhook", fromlist=["router"]).router,
        priority=10,
    )
    _mount(
        registry,
        "xcmax_private_delivery_admin",
        lambda: (
            __import__(
                "app.fastapi_routes.xcmax_private_delivery_admin_routes",
                fromlist=["router"],
            ).router
        ),
        priority=10,
    )
    _mount(
        registry,
        "founder_autonomy",
        lambda: __import__("app.fastapi_routes.founder_autonomy_api", fromlist=["router"]).router,
        priority=10,
        required_in_ci=True,
    )
    _mount(
        registry,
        "ops_autonomy",
        lambda: __import__("app.fastapi_routes.ops_autonomy", fromlist=["router"]).router,
        priority=10,
        required_in_ci=True,
    )
    _mount(
        registry,
        "ops_wechat_ingest",
        lambda: __import__("app.fastapi_routes.wechat_ingest", fromlist=["router"]).router,
        priority=10,
        required_in_ci=True,
    )
    _mount(
        registry,
        "admin_audit",
        lambda: (
            __import__(
                "app.fastapi_routes.domains.admin_audit.admin_audit_routes", fromlist=["router"]
            ).router
        ),
        priority=10,
    )
    _mount(
        registry,
        "genai_traces",
        lambda: (
            __import__(
                "app.fastapi_routes.domains.genai_traces.genai_traces_routes", fromlist=["router"]
            ).router
        ),
        priority=10,
    )
    _mount(
        registry,
        "aibiz_terminal",
        lambda: __import__("app.fastapi_routes.aibiz_terminal_api", fromlist=["router"]).router,
        priority=11,
    )
    _mount(
        registry,
        "agent",
        lambda: (
            __import__("app.fastapi_routes.domains.agent.agent_routes", fromlist=["router"]).router
        ),
        priority=12,
    )
    _mount(
        registry,
        "tutorial_v2",
        lambda: __import__("app.fastapi_routes.tutorial_v2", fromlist=["router"]).router,
        priority=12,
        required_in_ci=True,
    )
    _mount(
        registry,
        "knowledge_v1",
        lambda: __import__("app.fastapi_routes.knowledge_v1", fromlist=["router"]).router,
        priority=13,
    )
    _mount(
        registry,
        "knowledge_public",
        lambda: __import__("app.fastapi_routes.knowledge_public", fromlist=["router"]).router,
        priority=13,
    )
    _mount(
        registry,
        "elt_api",
        lambda: __import__("app.fastapi_routes.elt", fromlist=["router"]).router,
        priority=13,
        required_in_ci=True,
    )
    _mount(
        registry,
        "elt_auto_ingest",
        lambda: __import__("app.fastapi_routes.elt_auto_ingest", fromlist=["router"]).router,
        priority=13,
        required_in_ci=True,
    )
    _mount(
        registry,
        "elt_sources",
        lambda: __import__("app.fastapi_routes.elt", fromlist=["sources_router"]).sources_router,
        priority=13,
        required_in_ci=True,
    )
    _mount(
        registry,
        "taiyangniao_attendance_compat",
        _load_taiyangniao_attendance_compat_router,
        priority=14,
    )
    _mount(
        registry,
        "purchase",
        lambda: __import__("app.fastapi_routes.purchase", fromlist=["router"]).router,
    )
    _mount(
        registry,
        "inventory",
        lambda: __import__("app.fastapi_routes.inventory", fromlist=["router"]).router,
    )
    _mount(
        registry,
        "finance_unified_ledger",
        lambda: __import__("app.fastapi_routes.finance_unified_ledger", fromlist=["router"]).router,
    )
    _mount(
        registry,
        "finance_invoices",
        lambda: __import__("app.fastapi_routes.finance_invoices_api", fromlist=["router"]).router,
    )
    _mount(
        registry,
        "finance",
        lambda: __import__("app.fastapi_routes.finance", fromlist=["router"]).router,
    )
    _mount(
        registry,
        "reports",
        lambda: __import__("app.fastapi_routes.reports", fromlist=["router"]).router,
    )
    _mount(
        registry,
        "rbac",
        lambda: __import__("app.fastapi_routes.rbac", fromlist=["router"]).router,
    )
    _mount(
        registry,
        "mods",
        lambda: __import__(
            "app.fastapi_routes.mods_routes", fromlist=["get_mods_router"]
        ).get_mods_router(),
    )
    _mount(
        registry,
        "workspace_prefs",
        lambda: __import__("app.fastapi_routes.workspace_prefs_routes", fromlist=["router"]).router,
    )
    _mount(
        registry,
        "local_files",
        lambda: __import__("app.fastapi_routes.local_file_access", fromlist=["router"]).router,
        priority=12,
    )
    _mount(
        registry,
        "business_bridge",
        lambda: __import__("app.fastapi_routes.business_api", fromlist=["router"]).router,
    )
    _mount(
        registry,
        "mod_store",
        lambda: __import__("app.fastapi_routes.mod_store_routes", fromlist=["router"]).router,
        prefix="/api/mod-store",
    )
    _mount(
        registry,
        "control",
        lambda: __import__("app.control.control_routes", fromlist=["router"]).router,
        prefix="/api/control",
        tags=["control"],
    )
    _mount(
        registry,
        "voice",
        lambda: __import__("app.fastapi_routes.voice_routes", fromlist=["router"]).router,
    )
    _mount(
        registry,
        "attachment_artifacts",
        lambda: (
            __import__("app.application.attachment_artifacts.router", fromlist=["router"]).router
        ),
    )
    _mount(
        registry,
        "mobile_api",
        _load_mobile_api_router,
    )
    _mount(
        registry,
        "im_v0",
        lambda: __import__("app.fastapi_routes.im_routes", fromlist=["router"]).router,
    )
    _mount(
        registry,
        "internal_im",
        lambda: __import__("app.fastapi_routes.internal_im", fromlist=["router"]).router,
    )
    _mount(
        registry,
        "production_line_event",
        lambda: (
            __import__(
                "app.fastapi_routes.production_line_event_api",
                fromlist=["admin_router"],
            ).admin_router
        ),
    )
    _mount(
        registry,
        "production_line_event_xcmax",
        lambda: (
            __import__(
                "app.fastapi_routes.production_line_event_api",
                fromlist=["xcmax_router"],
            ).xcmax_router
        ),
    )


def _has_route(app: FastAPI, path: str) -> bool:
    return any(route.path == path for route in iter_effective_routes(app.routes))


def _ensure_auth_session_validate_route(app: FastAPI) -> None:
    if _has_route(app, "/api/auth/session/validate"):
        return

    @app.get("/api/auth/session/validate")
    async def auth_session_validate_essential(_request: Request):
        return JSONResponse(
            {
                "success": False,
                "valid": False,
                "error": {"code": "NO_SESSION", "message": "无会话信息"},
            },
            status_code=200,
        )

    logger.info("Registered auth_session_validate fallback (essential compat)")


def register_essential_routes(app: FastAPI) -> None:
    """精简启动仍须提供认证、系统、工具及产品的原有 API。"""
    try:
        import_and_mount(app, "app.fastapi_routes.domains.auth.auth_routes", "router", "")
        logger.info("Registered legacy_auth_router (essential compat, /api/auth/*)")
    except RECOVERABLE_ERRORS as e:
        logger.warning("essential auth routes skipped: %s", e)
    _ensure_auth_session_validate_route(app)

    try:
        import_and_mount(app, "app.fastapi_routes.system_routes", "router", "")
        logger.info("Registered system_router (essential compat, /api/system/*)")
    except RECOVERABLE_ERRORS as e:
        logger.warning("essential system routes skipped: %s", e)

    try:
        import_and_mount(app, "app.fastapi_routes.tools_execute", "router", "")
        logger.info("Registered tools_execute (essential, /api/tools/execute)")
    except RECOVERABLE_ERRORS as e:
        logger.warning("essential tools_execute skipped: %s", e)

    try:
        import_and_mount(app, "app.fastapi_routes.agent_tool_lifecycle", "router", "")
        logger.info("Registered agent tool lifecycle (/api/agent-tools)")
    except RECOVERABLE_ERRORS as e:
        logger.warning("essential agent tool lifecycle skipped: %s", e)

    try:
        import_and_mount(app, "app.fastapi_routes.domains.product.catalog_routes", "router", "/api")
        logger.info("Registered product compat (essential, /api/products/*)")
    except RECOVERABLE_ERRORS as e:
        logger.warning("essential product compat skipped: %s", e)
