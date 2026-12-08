"""Narrow bridge for the installed business key audit module and its employee."""

from __future__ import annotations

from collections.abc import Callable

from fastapi import HTTPException, Request

MODULE_ID = "xcagi-data-key-audit"
EMPLOYEE_ID = "data-key-audit-employee"


def _verified_module(owner: str, *, mods_root: str | None = None) -> dict:
    from app.infrastructure.mods.install_receipts import read_verified_install

    install = read_verified_install(MODULE_ID, mods_root=mods_root)
    if (
        not install
        or install.get("requires_restart")
        or install.get("runtime_status") not in {"running", "backend_loaded"}
        or install.get("owner_scope") not in ("", None, owner)
    ):
        raise PermissionError("数据主键审计模块未完成当前账号的签名安装及启用")
    return install


def _authorize(context: dict, *, employee: bool, mods_root: str | None = None) -> dict:
    from app.db import HostSessionLocal
    from app.db.models.user import Session as UserSession
    from app.infrastructure.auth.agent_mod_scope import (
        AgentModAuthorizationError,
        _bound_actor,
        _check_row,
    )

    try:
        with HostSessionLocal() as db:
            actor = _bound_actor(context, session=db)
            binding = context["_actor_authorization"]
            tenant = str(actor.tenant_id or "")
            if not tenant or str(context.get("tenant_id") or "") != tenant:
                raise AgentModAuthorizationError("企业租户授权不匹配")
            allowed_scope = {"", EMPLOYEE_ID} if employee else {"", MODULE_ID}
            if binding.get("mod_id") not in allowed_scope:
                raise AgentModAuthorizationError("请求绑定了其他扩展")
            row = db.get(UserSession, binding["session_row_id"])
            for product_id in (MODULE_ID, EMPLOYEE_ID) if employee else (MODULE_ID,):
                _check_row(db, row, user_id=str(actor.id), mod_id=product_id)
            return _verified_module(f"tenant:{tenant}", mods_root=mods_root)
    except AgentModAuthorizationError as exc:
        raise PermissionError("当前企业账号缺少有效商品授权") from exc


def is_audit_employee(employee_id: str) -> bool:
    normalized = employee_id.replace("_", "-")
    return normalized in {EMPLOYEE_ID, EMPLOYEE_ID.removesuffix("-employee")}


def employee_admission_denial(
    employee_id: str, context: dict, *, payload: dict | None = None
) -> dict | None:
    if not is_audit_employee(employee_id):
        return None
    try:
        _authorize(context, employee=True)
    except (PermissionError, ValueError, OSError):
        return {
            "success": False,
            "error_code": "data_key_audit_entitlement_required",
            "error": "请核对当前企业账号的模块与员工授权，以及已验证的模块安装状态",
            "retryable": False,
        }
    # This SKU has only a deterministic audit handler. Do not let a caller
    # divert the employee to the generic specialized-tool dispatcher.
    if str((payload or {}).get("handler") or "").strip() == "specialized":
        return {
            "success": False,
            "error_code": "data_key_audit_action_unsupported",
            "error": "主键质检员仅支持主键审计，不支持专属工具转发",
            "retryable": False,
        }
    return None


def run_installed(payload: dict, *, context: dict, employee: bool) -> dict:
    from app.infrastructure.mods.install_receipts import _root, _state_dir, state_lock
    from app.mod_sdk.mods_bus import import_mod_backend_py

    # The installation writers already use this receipt lock. Reauthorize at
    # execution, consume that exact verified receipt, and keep the package
    # stable through the bounded read-only audit. Never fall back to source.
    root = _root(None)
    with state_lock(_state_dir(root, MODULE_ID)):
        install = _authorize(context, employee=employee, mods_root=str(root))
        module = import_mod_backend_py(install["installed_root"], MODULE_ID, "audit")
        if module is None or not callable(getattr(module, "audit", None)):
            raise PermissionError("数据主键审计模块后端不可用")
        return module.audit(payload)


def employee_audit_runner(context: dict) -> Callable[[dict], dict]:
    # Host-only closure; do not place the sealed actor binding in worker input.
    def run(payload: dict) -> dict:
        return run_installed(payload, context=context, employee=True)

    return run


def audit_request(request: Request, payload: dict) -> dict:
    from app.fastapi_routes.domains.agent.route_support import request_runtime_context

    try:
        return run_installed(payload, context=request_runtime_context(request), employee=False)
    except PermissionError as exc:
        raise HTTPException(403, "当前账号无权使用该模块或模块未启用") from exc
    except OSError as exc:
        raise HTTPException(503, "模块安装状态暂不可用，请稍后重试") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
