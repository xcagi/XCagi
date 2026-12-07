"""Register backend routes with an explicit runtime and declared route collaborators."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field

from fastapi import FastAPI

from app.http.route_inventory import iter_effective_routes
from app.utils.operational_errors import RECOVERABLE_ERRORS

from ..artifact_constants import ARTIFACT_EMPLOYEE_PACK, normalize_artifact
from ..install_receipts import _LOCK
from ..manifest import ModMetadata
from ..registry import ModRegistry
from .paths import is_package_directory_name
from .ports import ImportBackend, MountRuntime, ParseManifest, RegisterModRoutes


@dataclass(frozen=True)
class EmployeeRouteResult:
    pack_id: str
    status: str
    reason: str = ""
    paths: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class HttpPorts:
    manager: Callable[[], MountRuntime]
    registry: Callable[[], ModRegistry]
    disabled: Callable[[], bool]
    parse: ParseManifest
    import_backend: ImportBackend
    resolve_metadata: Callable[[MountRuntime, str], ModMetadata | None]
    register_mod: RegisterModRoutes
    load_employees: Callable[[FastAPI, MountRuntime | None], list[EmployeeRouteResult]]
    mount_primary: Callable[[MountRuntime | None], list[str]]
    registered_employees: set[str]
    short_error: Callable[[BaseException], str]
    logger: logging.Logger


def _remove_routes(app: FastAPI, added: set[int]) -> None:
    from app.http.route_inventory import restore_host_aliases

    app.router.routes[:] = [route for route in app.router.routes if id(route) not in added]
    restore_host_aliases(app)
    app.openapi_schema = None


def unload_mod_routes(mod_manager: MountRuntime, mod_id: str) -> None:
    for app, added in mod_manager._mounted_mod_routes.pop(mod_id, {}).items():
        _remove_routes(app, {id(route) for route in added})
    mod_manager._http_routes_registered.discard(mod_id)


class ModHttpRoutes:
    def __init__(self, ports: HttpPorts) -> None:
        self._ports = ports

    def _employee_pack_roots(self, mod_manager: MountRuntime) -> list[str]:
        """主 mods 的 ``_employees`` + 管理端专用员工根（仅非企业平面）。"""
        roots = [os.path.join(mod_manager.mods_root, "_employees")]
        try:
            from app.mod_sdk.employee_pack_locations import admin_employee_pack_root

            admin_root = admin_employee_pack_root(mod_manager.mods_root)
            if admin_root is not None:
                resolved = str(admin_root)
                if os.path.abspath(resolved) not in {os.path.abspath(r) for r in roots}:
                    roots.append(resolved)
        except RECOVERABLE_ERRORS:
            self._ports.logger.debug("admin employee root unavailable", exc_info=True)
        return roots

    def _find_pack_path(self, mod_manager: MountRuntime, pack_id: str) -> str | None:
        for emp_root in self._employee_pack_roots(mod_manager):
            candidate = os.path.join(emp_root, pack_id)
            if os.path.isfile(os.path.join(candidate, "manifest.json")):
                return candidate
        return None

    def register_employee(
        self, app: FastAPI, mod_manager: MountRuntime | None, pack_id: str, *, force: bool = False
    ) -> EmployeeRouteResult:
        with _LOCK:
            return self._register_employee(app, mod_manager, (pack_id or "").strip(), force=force)

    def _register_employee(
        self, app: FastAPI, mod_manager: MountRuntime | None, pid: str, *, force: bool
    ) -> EmployeeRouteResult:
        from app.mod_sdk.duty_roster import is_retired_duty_employee_id
        from app.mod_sdk.product_plane import employee_pack_allowed_in_runtime

        if not is_package_directory_name(pid):
            return EmployeeRouteResult(pid, "failed", "invalid_pack_id")
        if self._ports.disabled():
            return EmployeeRouteResult(pid, "skipped", "disabled")
        if is_retired_duty_employee_id(pid):
            return EmployeeRouteResult(pid, "skipped", "retired")
        if not isinstance(app, FastAPI) and not force and pid in self._ports.registered_employees:
            return EmployeeRouteResult(pid, "ready")
        mod_manager = mod_manager or self._ports.manager()
        pack_path = self._find_pack_path(mod_manager, pid)
        if pack_path is None:
            return EmployeeRouteResult(pid, "failed", "not_installed")
        try:
            with open(os.path.join(pack_path, "manifest.json"), encoding="utf-8") as source:
                data = json.load(source)
        except (OSError, ValueError):
            return EmployeeRouteResult(pid, "failed", "invalid_manifest")
        if not isinstance(data, dict):
            return EmployeeRouteResult(pid, "failed", "invalid_manifest")
        if normalize_artifact(data) != ARTIFACT_EMPLOYEE_PACK:
            return EmployeeRouteResult(pid, "skipped", "not_employee_pack")
        resolved_id = str(data.get("id") or pid).strip()
        if resolved_id != pid:
            return EmployeeRouteResult(pid, "failed", "pack_id_mismatch")
        if not employee_pack_allowed_in_runtime(pid, data):
            return EmployeeRouteResult(pid, "skipped", "product_plane")
        backend = data.get("backend") or {}
        if not isinstance(backend, dict):
            return EmployeeRouteResult(pid, "failed", "invalid_manifest")
        entry = str(backend.get("entry") or "").strip()
        if not entry:
            return EmployeeRouteResult(pid, "skipped", "no_backend")

        try:
            module = self._ports.import_backend(pack_path, pid, entry)
            registrar = getattr(module, "register_fastapi_routes", None)
            if not callable(registrar):
                raise ValueError("employee backend has no route registrar")
            if isinstance(app, FastAPI):
                paths = self._mount_employee(app, pid, registrar, force)
            else:
                registrar(app, pid)
                paths = []
        except (*RECOVERABLE_ERRORS, SyntaxError) as exc:
            from .backend import release_backend

            release_backend(pack_path, pid)
            self._ports.logger.error(
                "employee route registration failed %s: %s", pid, exc, exc_info=True
            )
            mod_manager.record_blueprint_failure(pid, self._ports.short_error(exc))
            return EmployeeRouteResult(pid, "failed", "registration_failed")
        self._ports.registered_employees.add(pid)
        return EmployeeRouteResult(pid, "ready", paths=paths)

    @staticmethod
    def _mount_employee(app: FastAPI, pid: str, registrar: Callable, force: bool) -> list[str]:
        # Keep route ownership on the application whose dispatcher will actually serve them.
        mounts = getattr(app.state, "_employee_pack_routes", None)
        if mounts is None:
            app.state._employee_pack_routes = mounts = {}
        previous = mounts.get(pid, [])
        before = {id(route) for route in app.router.routes}
        if previous and not force and all(id(route) in before for route in previous):
            paths = sorted(
                {route.path for route in iter_effective_routes(previous) if route.methods}
            )
            if paths:
                return paths
        try:
            registrar(app, pid)
            added = [route for route in app.router.routes if id(route) not in before]
            paths = sorted({route.path for route in iter_effective_routes(added) if route.methods})
            if not paths:
                raise ValueError("employee backend did not mount any HTTP routes")
        except BaseException:
            _remove_routes(app, {id(route) for route in app.router.routes} - before)
            raise
        if previous:
            _remove_routes(app, {id(route) for route in previous})
        mounts[pid] = added
        app.openapi_schema = None
        return paths

    def load_employees(
        self, app: FastAPI, mod_manager: MountRuntime | None = None, *, pack_id: str | None = None
    ) -> list[EmployeeRouteResult]:
        if pack_id is not None:
            return [self.register_employee(app, mod_manager, pack_id)]
        if self._ports.disabled():
            return []
        mod_manager = mod_manager or self._ports.manager()
        seen: set[str] = set()
        results: list[EmployeeRouteResult] = []
        for root in self._employee_pack_roots(mod_manager):
            if not os.path.isdir(root):
                continue
            for name in sorted(os.listdir(root)):
                if name in seen or not os.path.isfile(os.path.join(root, name, "manifest.json")):
                    continue
                seen.add(name)
                results.append(self.register_employee(app, mod_manager, name))
        return results

    def resolve_metadata(self, mod_manager: MountRuntime, mod_id: str) -> ModMetadata | None:
        """通过正式加载流程登记 Mod 后，读取其 HTTP 元数据。"""
        mid = (mod_id or "").strip()
        if not mid:
            return None
        if not mod_manager.load_mod(mid):
            return None
        metadata = self._ports.registry().get_mod_metadata(mid)
        if metadata is None:
            return None
        if not (metadata.backend_entry or "").strip() or not (metadata.mod_path or "").strip():
            mod_path = mod_manager.resolve_mod_directory(mid)
            if mod_path:
                parsed = self._ports.parse(mod_path)
                if parsed and parsed.id == metadata.id and (parsed.backend_entry or "").strip():
                    metadata = parsed
        if not metadata or not (metadata.backend_entry or "").strip():
            return None
        return metadata

    def register_mod(
        self, app: FastAPI, mod_manager: MountRuntime, mod_id: str, *, force: bool = False
    ) -> bool:
        """为单个 Mod 挂载 /api/mod/{id}/*；已挂载则跳过（除非 force）。"""
        mid = (mod_id or "").strip()
        if not mid:
            return False
        try:
            with _LOCK:
                registered = mod_manager._mounted_mod_routes.get(mid)
                if (
                    not force
                    and mid in mod_manager._http_routes_registered
                    and (not isinstance(app, FastAPI) or not registered or app in registered)
                ):
                    return bool(mod_manager.load_mod(mid))
                if not isinstance(app, FastAPI):
                    return self._register_mod(app, mod_manager, mid)
                before = {id(route) for route in app.router.routes}
                try:
                    result = self._register_mod(app, mod_manager, mid)
                except BaseException:
                    _remove_routes(app, {id(route) for route in app.router.routes} - before)
                    raise
                added = [route for route in app.router.routes if id(route) not in before]
                if added:
                    mod_manager._mounted_mod_routes.setdefault(mid, {}).setdefault(app, []).extend(
                        added
                    )
                    app.openapi_schema = None
                return result
        except RECOVERABLE_ERRORS as e:
            self._ports.logger.error("Failed to register routes for %s: %s", mid, e, exc_info=True)
            mod_manager.record_blueprint_failure(mid, self._ports.short_error(e))
            return False

    def _register_mod(self, app: FastAPI, mod_manager: MountRuntime, mid: str) -> bool:
        metadata = self._ports.resolve_metadata(mod_manager, mid)
        if not metadata:
            self._ports.logger.warning(
                "Mod %s has no backend_entry; skip HTTP route registration", mid
            )
            return False
        mod_fs_path = metadata.mod_path
        if not mod_fs_path:
            mod_manager.record_blueprint_failure(mid, "manifest 缺少 mod_path，无法注册路由")
            return False
        module = mod_manager._backend_entry_modules.get(mid)
        if module is None:
            module = self._ports.import_backend(mod_fs_path, mid, metadata.backend_entry)
            mod_manager._backend_entry_modules[mid] = module
        registered = False
        if hasattr(module, "register_fastapi_routes"):
            register_fastapi_fn = module.register_fastapi_routes
            if callable(register_fastapi_fn):
                from app.http.route_inventory import (
                    iter_effective_routes,
                    remove_superseded_host_aliases,
                )

                app_router = getattr(app, "router", None)
                root_routes = getattr(app_router, "routes", []) or []
                routes_before = list(iter_effective_routes(root_routes))
                register_fastapi_fn(app, mid)
                for removed_path in remove_superseded_host_aliases(app, routes_before):
                    self._ports.logger.info(
                        "Removed superseded host alias after loading Mod %s: %s",
                        mid,
                        removed_path,
                    )
                self._ports.logger.info("FastAPI routes registered for mod: %s", mid)
                registered = True
        if hasattr(module, "register_websocket_routes"):
            ws_register_fn = module.register_websocket_routes
            if callable(ws_register_fn):
                ws_result = ws_register_fn(app)
                if ws_result is False:
                    self._ports.logger.warning("WebSocket routes not registered for mod: %s", mid)
                else:
                    self._ports.logger.info("WebSocket routes registered for mod: %s", mid)
        if registered:
            from app.infrastructure.mods.install_receipts import mark_runtime_loaded

            mark_runtime_loaded(mid, mods_root=mod_manager.mods_root, api_registered=True)
            mod_manager._http_routes_registered.add(mid)
            return True
        self._ports.logger.info("Mod %s has no HTTP route registrar, skip", mid)
        return False

    def load_all(self, app: FastAPI, mod_manager: MountRuntime | None = None) -> None:
        """加载 Mod 路由到 FastAPI 应用"""
        if mod_manager is None:
            mod_manager = self._ports.manager()
        self._ports.mount_primary(mod_manager)
        mod_manager._blueprint_failures = []
        registry = self._ports.registry()
        routable: list[str] = []
        seen_ids: set[str] = set()
        for meta in registry.list_mods():
            mid = (meta.id or "").strip()
            if not mid or not (meta.backend_entry or "").strip():
                continue
            if mid in seen_ids:
                continue
            seen_ids.add(mid)
            routable.append(mid)
        ordered_ids: list[str] = []
        seen2: set[str] = set()
        for mid in mod_manager._loaded_mods:
            if mid in seen2 or mid not in seen_ids:
                continue
            ordered_ids.append(mid)
            seen2.add(mid)
        for mid in routable:
            if mid not in seen2:
                ordered_ids.append(mid)
                seen2.add(mid)
        for mod_id in ordered_ids:
            self._ports.register_mod(app, mod_manager, mod_id)
        self._ports.load_employees(app, mod_manager)
        from app.fastapi_routes.spa_fallback import ensure_spa_fallback_last

        ensure_spa_fallback_last(app)
