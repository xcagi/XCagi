"""公开只读行动看板 API（无鉴权、无写操作）。"""

from __future__ import annotations

import logging
from typing import Literal, Optional

import httpx
from fastapi import APIRouter, Query

from modstore_server.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/public/action-board", tags=["public"])


@router.get("", summary="官网公开行动看板（脱敏只读）")
async def get_public_action_board(
    day: Optional[str] = Query(None, description="可选日历日 YYYY-MM-DD"),
    source: Literal["digest", "github"] = "digest",
):
    from modstore_server.public_action_board import (
        build_public_action_board,
        build_public_github_issue_board,
    )

    if source == "github":
        try:
            return {"ok": True, "data": await build_public_github_issue_board()}
        except (httpx.HTTPError, ValueError, TimeoutError) as exc:
            logger.warning("public GitHub issue board unavailable: %s", type(exc).__name__)
            return {"ok": False, "error": "github_issues_unavailable", "data": None}

    try:
        data = build_public_action_board(day=day)
        return {"ok": True, "data": data}
    except RECOVERABLE_ERRORS:
        logger.exception("public action board failed")
        return {"ok": False, "error": "action_board_unavailable", "data": None}
