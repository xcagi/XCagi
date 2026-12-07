"""自建财务统一归档 API（独立路由，避免 finance.py 依赖 finance_schema 导入链）。"""

import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.exc import DBAPIError

from app.domain.context.current_request import TenantScopeError
from app.infrastructure.auth.dependencies import get_logged_in_user
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


class FinanceLedgerRebuildBody(BaseModel):
    market_user_id: Optional[int] = Field(default=None, ge=1)


class FinanceLedgerListResponse(BaseModel):
    ok: bool = True
    items: list = Field(default_factory=list)
    finance_self_hosted: bool = True
    count: int = 0


router = APIRouter(prefix="/api/finance", tags=["finance-unified-ledger"])


def _require_ledger_session(request: Request) -> None:
    try:
        get_logged_in_user(request)
    except HTTPException as exc:
        if exc.status_code not in (401, 403):
            raise
        raise TenantScopeError("财务台账需要当前有效的企业会话") from exc


@router.get("/unified-ledger")
def finance_unified_ledger(
    request: Request,
    market_user_id: Optional[int] = Query(default=None, ge=1),
    track: Optional[str] = Query(default=None, description="contract|token|manual"),
    limit: int = Query(default=200, ge=1, le=2000),
):
    """XCAGI 自建财务统一单据：CRM 账单 + MODstore 订单 + 归档凭证。"""
    try:
        from app.application.finance_unified_ledger_app_service import list_ledger

        _require_ledger_session(request)
        items = list_ledger(
            market_user_id=market_user_id,
            track=track,
            limit=limit,
        )
        return {
            "success": True,
            "items": items,
            "finance_self_hosted": True,
            "count": len(items),
        }
    except TenantScopeError:
        return JSONResponse(
            {"success": False, "message": "财务台账需要已验证的企业范围", "items": [], "count": 0},
            status_code=403,
        )
    except (DBAPIError, *RECOVERABLE_ERRORS):
        logger.exception("unified-ledger list failed")
        return JSONResponse(
            {"success": False, "message": "财务台账服务暂时不可用", "items": [], "count": 0},
            status_code=500,
        )


@router.get("/unified-ledger/summary")
def finance_unified_ledger_summary(
    request: Request,
    market_user_id: Optional[int] = Query(default=None, ge=1),
):
    """按轨道汇总。amount_cents 仅表示人民币分；含外币的轨道改读 by_currency。"""
    try:
        from app.application.finance_unified_ledger_app_service import summarize_ledger

        _require_ledger_session(request)
        summary = summarize_ledger(market_user_id=market_user_id)
        return {
            "success": True,
            "summary": summary,
            "summary_currency": "CNY",
            "finance_self_hosted": True,
        }
    except TenantScopeError:
        return JSONResponse(
            {"success": False, "message": "财务汇总需要已验证的企业范围", "summary": None},
            status_code=403,
        )
    except (DBAPIError, *RECOVERABLE_ERRORS):
        logger.exception("unified-ledger summary failed")
        return JSONResponse(
            {"success": False, "message": "财务台账服务暂时不可用", "summary": None},
            status_code=500,
        )


@router.post("/unified-ledger/rebuild")
def finance_unified_ledger_rebuild(body: FinanceLedgerRebuildBody):
    """从 CRM 发票与 Token 订单幂等重建 financial_transactions 归档。"""
    try:
        from app.application.finance_unified_ledger_app_service import (
            rebuild_ledger_archive,
        )

        market_user_id = body.market_user_id
        result = rebuild_ledger_archive(market_user_id=market_user_id)
        if not result.get("complete"):
            return JSONResponse({"success": False, **result}, status_code=409)
        return {"success": True, **result}
    except RECOVERABLE_ERRORS:
        logger.exception("unified-ledger rebuild failed")
        return JSONResponse(
            {"success": False, "message": "财务台账服务暂时不可用"},
            status_code=500,
        )
