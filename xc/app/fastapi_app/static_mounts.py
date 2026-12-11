"""Vue 产物静态目录挂载。"""

from __future__ import annotations

import logging
import os

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.fastapi_app.dashboard_assets import DASHBOARD_FILES, dashboard_root
from app.utils.operational_errors import RECOVERABLE_ERRORS
from app.utils.path_io.path_utils import get_base_dir

logger = logging.getLogger(__name__)


class _DashboardStaticFiles(StaticFiles):
    def lookup_path(self, path: str) -> tuple[str, os.stat_result | None]:
        if path not in DASHBOARD_FILES:
            return "", None
        candidate = os.path.join(str(self.directory), path)
        # StaticFiles confines symlinks to its root. Here the root also contains
        # private files, so even a symlink *within* that root must be rejected.
        if os.path.realpath(candidate) != candidate:
            return "", None
        return super().lookup_path(path)


def _note_missing_dist(message: str, directory: str) -> None:
    """开发服由 Vite 提供页面，缺生产 dist 时不记警告。"""
    dev = (os.environ.get("XCAGI_DEV_SERVER") or "").strip().lower() in {"1", "true", "yes", "on"}
    (logger.info if dev else logger.warning)(message, directory)


def resolve_xcmax_dashboard_dir() -> str | None:
    """Resolve the independently published dashboard artifact directory."""
    root = dashboard_root()
    entry = root / "XCAGI-Full-Pipeline.html"
    return str(root) if entry.is_file() and entry.resolve() == entry else None


def mount_xcmax_dashboard_static(app: FastAPI) -> None:
    """挂载 /xcmax-dashboard -> 发布的全景 HTML/JS/CSS（AutomationPolicy iframe）。"""
    try:
        from app.utils.deployment import is_desktop_mode

        if is_desktop_mode():
            logger.info("桌面模式跳过 /xcmax-dashboard 挂载（运维面仅网页）")
            return
    except RECOVERABLE_ERRORS as exc:
        logger.debug("desktop mode probe for xcmax dashboard skipped: %s", exc)
    directory = resolve_xcmax_dashboard_dir()
    if not directory:
        logger.warning(
            "xcmax-dashboard 目录未找到，跳过挂载（请配置 XCAGI_DASHBOARD_ASSETS_ROOT 或安装全景发布工件）"
        )
        return
    try:
        dashboard = _DashboardStaticFiles(directory=os.path.realpath(directory))

        def xcmax_dashboard_pytest_coverage_compat():
            for rel in (
                ".cache/xcmax/xcmax-pytest-coverage.json",
                "xcmax-pytest-coverage.json",
                "xc/metrics/coverage-dual-summary.json",
            ):
                path, info = dashboard.lookup_path(rel)
                if info is not None and os.path.isfile(path):
                    return FileResponse(path, media_type="application/json")
            return JSONResponse(
                {
                    "success": False,
                    "error_code": "coverage_json_missing",
                    "message": "xcmax pytest coverage json not found",
                },
                status_code=404,
            )

        for coverage_path in (
            "/xcmax-dashboard/.cache/xcmax/xcmax-pytest-coverage.json",
            "/xcmax-dashboard/xcmax-pytest-coverage.json",
        ):
            app.add_api_route(
                coverage_path,
                xcmax_dashboard_pytest_coverage_compat,
                methods=["GET"],
                include_in_schema=False,
            )

        app.mount(
            "/xcmax-dashboard",
            dashboard,
            name="xcmax_dashboard",
        )
        logger.info("Mounted xcmax-dashboard: /xcmax-dashboard -> %s", directory)
    except RECOVERABLE_ERRORS as e:
        logger.warning("挂载 /xcmax-dashboard 失败: %s", e)


def mount_admin_console_static(app: FastAPI) -> None:
    """挂载管理端 Vite 产物到 ``/admin``，避免未启动 dev server 时落入企业端 SPA。

    SSOT：管理端仅网页。桌面嵌入式后端（``is_desktop_mode``）不挂载 ``/admin``。
    """
    try:
        from app.utils.deployment import is_desktop_mode

        if is_desktop_mode():
            logger.info("桌面模式跳过 /admin 挂载（管理端仅网页 SSOT）")
            return
    except RECOVERABLE_ERRORS as e:
        logger.debug("desktop mode probe for admin mount skipped: %s", e)

    admin_dist = os.path.join(get_base_dir(), "templates", "admin-vue-dist")
    if not os.path.isdir(admin_dist):
        _note_missing_dist("Admin console dist 目录不存在，跳过 /admin 挂载: %s", admin_dist)
        return

    for sub in (
        "assets",
        "data-sources",
        "font-awesome",
        "sounds",
        "startup",
        "static",
        "workflow",
        "yuangong",
    ):
        directory = os.path.join(admin_dist, sub)
        if not os.path.isdir(directory):
            continue
        mount_path = f"/admin/{sub}"
        try:
            app.mount(mount_path, StaticFiles(directory=directory), name=f"admin-console-{sub}")
            logger.info("Mounted admin console static: %s -> %s", mount_path, directory)
        except RECOVERABLE_ERRORS as e:
            logger.warning("挂载 %s 失败: %s", mount_path, e)

    def _admin_index() -> FileResponse | JSONResponse:
        index = os.path.join(admin_dist, "index.html")
        if os.path.isfile(index):
            return FileResponse(index, media_type="text/html", headers={"Cache-Control": "no-store"})
        return JSONResponse(
            {"success": False, "message": "管理端构建产物缺少 index.html"},
            status_code=404,
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/admin", include_in_schema=False)
    @app.get("/admin/", include_in_schema=False)
    def admin_console_index():
        return _admin_index()

    @app.get("/admin/{fallback:path}", include_in_schema=False)
    def admin_console_history_fallback(fallback: str):
        root = os.path.abspath(admin_dist)
        candidate = os.path.abspath(os.path.join(root, fallback))
        # Explicit index URLs and SPA entry URLs share the release cache policy.
        # Hashed assets retain the existing StaticFiles behavior.
        if candidate == os.path.join(root, "index.html"):
            return _admin_index()
        if candidate.startswith(root + os.sep) and os.path.isfile(candidate):
            return FileResponse(candidate)
        return _admin_index()


def mount_vue_dist_public_static(app: FastAPI) -> None:
    """挂载与 Vite ``public/`` 对齐的根路径静态目录（须在 SPA fallback 之前）。"""
    vue_dist = os.path.join(get_base_dir(), "templates", "vue-dist")
    if not os.path.isdir(vue_dist):
        _note_missing_dist("Vue dist 目录不存在，跳过 public 静态挂载: %s", vue_dist)
        return
    for sub in ("font-awesome", "startup", "yuangong", "workflow", "platform"):
        directory = os.path.join(vue_dist, sub)
        if not os.path.isdir(directory):
            continue
        mount_path = f"/{sub}"
        try:
            app.mount(mount_path, StaticFiles(directory=directory), name=f"vue-dist-{sub}")
            logger.info("Mounted Vue static: %s -> %s", mount_path, directory)
        except RECOVERABLE_ERRORS as e:
            logger.warning("挂载 %s 失败: %s", mount_path, e)


def mount_vue_dist_assets_dir(app: FastAPI) -> None:
    """挂载 Vite 产物 ``vue-dist/assets`` 到 ``/assets``（须在 SPA fallback 之前）。"""
    vue_dist = os.path.join(get_base_dir(), "templates", "vue-dist")
    assets_dir = os.path.join(vue_dist, "assets")
    if not os.path.isdir(assets_dir):
        _note_missing_dist("Vue dist assets 目录不存在，跳过 /assets 挂载: %s", assets_dir)
        return
    try:
        app.mount("/assets", StaticFiles(directory=assets_dir), name="vue_dist_assets")
        logger.info("Mounted Vue dist assets: /assets -> %s", assets_dir)
    except RECOVERABLE_ERRORS as e:
        logger.warning("挂载 /assets 失败: %s", e)
