"""数据主体请求：本人资料更正、请求审计及异步处理能力状态。"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
from datetime import UTC, datetime
from typing import Any, Literal

from anyio.to_thread import run_sync
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field, field_validator

from app.db.models import User
from app.domain.app_pure.feature_flag_app import FeatureFlagName, is_enabled
from app.errors import ErrorCode
from app.exceptions import (
    AuthenticationError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from app.infrastructure.auth.dependencies import get_current_user as get_current_user
from app.infrastructure.auth.dependencies import get_logged_in_user
from app.utils.logging.audit_logger import audit_log as log_audit_event

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/gdpr", tags=["gdpr"])

_MANUAL_REQUEST_GUIDANCE = (
    "如需人工处理，请打开产品登录页的《隐私政策》（/login/legal/privacy-policy），"
    "按“七 您的权利”中的邮箱说明请求类型、相关账号及处理范围。"
)


# =============================================================================
# Request / Response Schemas
# =============================================================================


class GdprExportRequest(BaseModel):
    """数据导出请求"""

    include_audit: bool = Field(
        default=True,
        description="是否包含审计日志（默认包含）",
    )
    include_sessions: bool = Field(
        default=True,
        description="是否包含活跃会话（默认包含）",
    )
    format: str = Field(
        default="json",
        pattern="^(json|csv)$",
        description="导出格式：json / csv",
    )


class GdprTaskReceipt(BaseModel):
    success: Literal[False] = False
    status: Literal["not_accepted", "unverified", "not_found"] | None = None
    error_code: str
    message: str
    audit_id: str | None = None
    audit_persisted: bool | None = None
    receipt_id: str | None = Field(default=None, description="仅供本人核验申请回执的编号")


class GdprEraseRequest(BaseModel):
    """数据擦除请求（被遗忘权）"""

    reason: str = Field(
        min_length=1,
        max_length=500,
        description="擦除原因（必填，用于审计）",
    )
    confirmation: str = Field(
        description='必须输入 "ERASE MY DATA" 以确认',
    )
    anonymize_only: bool = Field(
        default=False,
        description="仅匿名化（保留业务统计价值）；False = 完全删除",
    )

    @field_validator("confirmation")
    @classmethod
    def _validate_confirmation(cls, v: str) -> str:
        """必须是 ERASE_CONFIRMATION_PHRASE，否则拒绝（防误操作）。"""
        if v != ERASE_CONFIRMATION_PHRASE:
            raise ValueError(
                f'confirmation 必须为 "{ERASE_CONFIRMATION_PHRASE}"，当前值: {v!r}',
            )
        return v


class GdprRectifyRequest(BaseModel):
    """数据更正请求"""

    fields: dict[str, Any] = Field(
        min_length=1,
        description='字段名 → 新值，例如 {"email": "new@example.com", "display_name": "新名"}',
    )
    reason: str = Field(
        min_length=1,
        max_length=500,
    )


class GdprRectifyResponse(BaseModel):
    user_id: int
    rectified_at: datetime
    fields: list[str]
    audit_id: int | None = None
    audit_persisted: bool = False


# =============================================================================
# Helpers
# =============================================================================


def _require_gdpr_enabled() -> None:
    """检查 Feature Flag 是否启用。"""
    if not is_enabled(FeatureFlagName.EXPERIMENTAL_GDPR_API, default=False):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": ErrorCode.FEATURE_DISABLED.value,
                "error_code": ErrorCode.FEATURE_DISABLED.value,
                "message": f"GDPR API 未启用（experimental.gdpr_api）。{_MANUAL_REQUEST_GUIDANCE}",
            },
        )


def _require_self_or_admin(target_user_id: int, current_user: User) -> None:
    """仅本人或管理员可访问。"""
    if current_user.id == target_user_id:
        return
    if getattr(current_user, "role", None) in ("admin", "super_admin"):
        return
    raise PermissionDeniedError("仅本人或管理员可访问此端点")


def _client_ip(request: Request) -> str:
    """获取客户端 IP（与项目其他端点保持一致）。"""
    return (
        request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or request.client.host
        if request.client
        else ""
    )


def _record_unaccepted_request(
    operation: Literal["export", "erase"],
    request: Request,
    user_id: int,
    details: dict[str, Any],
) -> GdprTaskReceipt:
    reference = secrets.token_hex(16)
    audit_id = log_audit_event(
        event_type=f"gdpr.{operation}.requested",
        actor_id=user_id,
        ip=_client_ip(request),
        payload={
            **details,
            "status": "not_accepted",
            "request_reference_sha256": hashlib.sha256(reference.encode("ascii")).hexdigest(),
        },
        success=False,
        severity="critical" if operation == "erase" else "info",
    )
    mode = "anonymize" if details.get("anonymize_only") else operation
    logger.info("GDPR %s request %s not accepted for user %s", mode, audit_id, user_id)
    return GdprTaskReceipt(
        status="not_accepted",
        error_code="gdpr_task_executor_unavailable",
        message=f"当前服务尚未提供此操作的执行器，请求未加入处理队列。{_MANUAL_REQUEST_GUIDANCE}",
        audit_id=str(audit_id) if audit_id is not None else None,
        audit_persisted=audit_id is not None,
        receipt_id=f"gdpr-receipt-{audit_id}-{reference}" if audit_id is not None else None,
    )


@router.post(
    "/export",
    response_model=GdprTaskReceipt,
    response_model_exclude_none=True,
    summary="请求导出当前用户的个人数据（GDPR Art. 15/20）",
    description="记录本次申请。当导出执行器尚未提供时，返回未受理状态和审计编号。",
    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    response_description="请求未受理",
)
async def gdpr_export(
    body: GdprExportRequest,
    request: Request,
    current_user: User = Depends(get_logged_in_user),
) -> GdprTaskReceipt:
    _require_gdpr_enabled()
    if not current_user:
        raise AuthenticationError(message="需要登录")
    return _record_unaccepted_request(
        "export",
        request,
        current_user.id,
        {
            "include_audit": body.include_audit,
            "include_sessions": body.include_sessions,
            "format": body.format,
        },
    )


ERASE_CONFIRMATION_PHRASE = "ERASE MY DATA"


@router.post(
    "/erase",
    response_model=GdprTaskReceipt,
    response_model_exclude_none=True,
    summary="请求擦除当前用户的个人数据（GDPR Art. 17）",
    description="校验确认语并记录申请。当执行器尚未提供时，返回未受理状态和审计编号。",
    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    response_description="请求未受理",
)
async def gdpr_erase(
    body: GdprEraseRequest,
    request: Request,
    current_user: User = Depends(get_logged_in_user),
) -> GdprTaskReceipt:
    _require_gdpr_enabled()
    if not current_user:
        raise AuthenticationError(message="需要登录")
    if body.confirmation != ERASE_CONFIRMATION_PHRASE:
        raise ValidationError(f'必须输入 "{ERASE_CONFIRMATION_PHRASE}" 以确认操作（不可逆）')
    return _record_unaccepted_request(
        "erase",
        request,
        current_user.id,
        {"reason": body.reason, "anonymize_only": body.anonymize_only, "irreversible": True},
    )


# =============================================================================
# 3. POST /api/gdpr/rectify — 更正权
# =============================================================================


ALLOWED_RECTIFY_FIELDS = {User.display_name.key, User.email.key}


@router.post(
    "/rectify",
    response_model=GdprRectifyResponse,
    summary="更正当前用户的个人数据（GDPR Art. 16）",
    description="更正允许修改的个人资料字段，并记录对应的审计事件。",
    status_code=status.HTTP_200_OK,
)
async def gdpr_rectify(
    body: GdprRectifyRequest,
    request: Request,
    current_user: User = Depends(get_logged_in_user),
) -> GdprRectifyResponse:
    _require_gdpr_enabled()

    invalid_fields = set(body.fields.keys()) - ALLOWED_RECTIFY_FIELDS
    if invalid_fields:
        raise ValidationError(
            f"不允许更正的字段: {sorted(invalid_fields)}。允许: {sorted(ALLOWED_RECTIFY_FIELDS)}",
        )

    from app.db.session import get_host_db

    with get_host_db() as db:
        user = db.get(User, current_user.id)
        if not user:
            raise NotFoundError(f"用户 {current_user.id} 不存在")
        for field_name, new_value in body.fields.items():
            setattr(user, field_name, new_value)

    audit_id = log_audit_event(
        actor_id=current_user.id,
        event_type="gdpr.rectify.applied",
        ip=_client_ip(request),
        payload={
            "fields": sorted(body.fields.keys()),
            "reason": body.reason,
        },
    )

    return GdprRectifyResponse(
        user_id=current_user.id,
        rectified_at=datetime.now(UTC),
        fields=sorted(body.fields.keys()),
        audit_id=audit_id,
        audit_persisted=audit_id is not None,
    )


# =============================================================================
# 4. GET /api/gdpr/status — 任务状态查询
# =============================================================================


_REQUEST_RECEIPT = re.compile(r"gdpr-receipt-([1-9][0-9]{0,18})-([0-9a-f]{32})")
_HISTORICAL_TASK_ID = re.compile(r"gdpr-(?:export|erase)-[0-9a-f]{12}")


@router.get(
    "/status/{task_id}",
    response_model=GdprTaskReceipt,
    response_model_exclude_none=True,
    summary="查询 GDPR 异步任务状态",
    description="使用本人申请时返回的 receipt_id 从原审计记录核验受理结果。旧版异步编号缺少历史事实源。",
    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
    response_description="历史状态无法核验",
    responses={
        200: {"model": GdprTaskReceipt, "description": "查到本人的原申请回执"},
        404: {"model": GdprTaskReceipt, "description": "无此任务或本人回执"},
    },
)
async def gdpr_status(
    task_id: str,
    response: Response,
    current_user: User = Depends(get_logged_in_user),
) -> GdprTaskReceipt:
    _require_gdpr_enabled()
    if not current_user:
        raise AuthenticationError(message="需要登录")
    match = _REQUEST_RECEIPT.fullmatch(task_id)
    if match:
        response.headers["Cache-Control"] = "private, no-store"
        from app.domain.app_pure.audit_log_reader import AuditSourceUnavailable, read_audit_receipt

        audit_id, reference = match.groups()
        try:
            row = await run_sync(read_audit_receipt, int(audit_id))
        except AuditSourceUnavailable:
            return GdprTaskReceipt(
                status="unverified",
                error_code="gdpr_receipt_source_unavailable",
                message=f"暂时无法核验原申请回执。{_MANUAL_REQUEST_GUIDANCE}",
            )
        if row:
            details = row.get("details")
            if (
                type(row.get("actor")) is int
                and row["actor"] == current_user.id
                and row.get("action") in ("gdpr.export.requested", "gdpr.erase.requested")
                and row.get("success") is False
                and isinstance(details, dict)
                and details.get("status") == "not_accepted"
                and details.get("request_reference_sha256")
                == hashlib.sha256(reference.encode("ascii")).hexdigest()
            ):
                response.status_code = status.HTTP_200_OK
                return GdprTaskReceipt(
                    status="not_accepted",
                    error_code="gdpr_task_executor_unavailable",
                    message=f"原申请未加入处理队列。{_MANUAL_REQUEST_GUIDANCE}",
                    audit_id=audit_id,
                    audit_persisted=True,
                    receipt_id=task_id,
                )
    if not _HISTORICAL_TASK_ID.fullmatch(task_id):
        response.status_code = status.HTTP_404_NOT_FOUND
        return GdprTaskReceipt(
            status="not_found",
            error_code="gdpr_task_not_found",
            message="无此数据主体任务编号。",
        )
    return GdprTaskReceipt(
        status="unverified",
        error_code="gdpr_task_status_unavailable",
        message=f"当前服务缺少可核验的历史任务记录。{_MANUAL_REQUEST_GUIDANCE}",
    )
