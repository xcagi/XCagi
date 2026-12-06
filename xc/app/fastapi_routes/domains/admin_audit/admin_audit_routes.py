"""管理员审计日志只读 API（等保证据链辅助，非认证证明）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from app.domain.app_pure.audit_log_reader import (
    AuditSourceUnavailable,
    export_audit_log_csv,
    list_audit_log_entries,
    read_audit_receipt,
)
from app.infrastructure.auth.dependencies import get_logged_in_user
from app.infrastructure.auth.tenant_context import is_platform_admin

router = APIRouter(prefix="/api/admin", tags=["admin-audit"])


def _require_admin_user(user=Depends(get_logged_in_user)):
    if not is_platform_admin(user):
        raise HTTPException(
            status_code=403,
            detail={"message": {"code": "FORBIDDEN", "message": "需要管理员权限"}},
        )
    return user


@router.get("/audit-logs")
def admin_audit_logs(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    format: str = Query("json", alias="format"),
    _admin=Depends(_require_admin_user),
):
    fmt = (format or "json").strip().lower()
    if fmt == "csv":
        try:
            csv_text = export_audit_log_csv(limit=max(limit, 500))
        except AuditSourceUnavailable as exc:
            return JSONResponse(
                {"success": False, "source_status": str(exc), "message": "审计来源不完整或不可用"},
                status_code=503,
            )
        return PlainTextResponse(
            csv_text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="audit-logs.csv"'},
        )
    data = list_audit_log_entries(limit=limit, offset=offset)
    data["requested_by"] = getattr(_admin, "username", None)
    return JSONResponse({"success": True, "data": data})


@router.get("/audit-logs/{audit_id}")
def admin_audit_receipt(audit_id: int, _admin=Depends(_require_admin_user)):
    try:
        record = read_audit_receipt(audit_id)
    except AuditSourceUnavailable as exc:
        return JSONResponse(
            {"success": False, "source_status": str(exc), "message": "审计回执无法核验"},
            status_code=503,
        )
    if record is None:
        return JSONResponse({"success": False, "message": "未找到审计回执"}, status_code=404)
    return {"success": True, "audit_id": str(audit_id), "data": record}


@router.get("/audit-logs/ai_action_audit/{record_id}")
def admin_ai_action_receipt(record_id: int, _admin=Depends(_require_admin_user)):
    """Read the host AI-action source by its own primary key."""
    from sqlalchemy.exc import SQLAlchemyError

    from app.db.session import get_host_db
    from app.domain.shared_services.ai_action_audit_service import read_ai_action
    from app.utils.operational_errors import RECOVERABLE_ERRORS

    try:
        with get_host_db() as db:
            record = read_ai_action(db, f"ai_action_audit:{record_id}")
    except (SQLAlchemyError,) + RECOVERABLE_ERRORS:
        return JSONResponse(
            {"success": False, "source": "ai_action_audit", "source_status": "unavailable"},
            status_code=503,
        )
    if record is None:
        return JSONResponse(
            {"success": False, "source": "ai_action_audit", "source_status": "not_found"},
            status_code=404,
        )
    return {"success": True, "audit_id": record["audit_id"], "data": record}
