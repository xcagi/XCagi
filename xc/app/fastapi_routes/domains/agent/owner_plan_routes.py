"""Explicit owner consent before creating an original, short-lived business plan."""

import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy.exc import SQLAlchemyError

from app.application.agent_orchestrator import AgentOrchestrator
from app.application.agent_orchestrator.approval_grant import ApprovalGrantError
from app.application.agent_orchestrator.owner_preauthorization import (
    confirmed_plan,
    draft_plan,
    revoke_scope,
)
from app.application.agent_orchestrator.task_dispatcher import notify_agent_task_dispatcher
from app.application.agent_orchestrator.task_execution_repository import (
    get_task_execution_repository,
)
from app.application.agent_orchestrator.worker_repository import (
    TaskStorageMismatch,
    TaskStorageUnavailable,
)
from app.application.ai_chat.dialogue_memory import attach_execution_mode, bind_chat_turn_context
from app.fastapi_routes.domains.agent.route_support import (
    authenticated_runtime_context,
    run_response,
)
from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError
from app.infrastructure.auth.agent_principal import AgentPrincipal, require_agent_principal


class Workbook(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    name: Annotated[
        str, StringConstraints(strip_whitespace=True, pattern=r"^[\p{L}\p{N} _-]{1,64}$")
    ]
    rows: list[dict[str, str | int | float | bool]] = Field(min_length=1, max_length=128)


class OwnerConversation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    conversation_id: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)
    ]


class Preview(OwnerConversation):
    workbooks: list[Workbook] = Field(min_length=1, max_length=8)


class Confirmation(OwnerConversation):
    preview: str = Field(min_length=1, max_length=65536)
    confirmed: bool


def _context(body: OwnerConversation, principal: AgentPrincipal) -> dict:
    context = authenticated_runtime_context(
        {"conversation_id": body.conversation_id, "session_id": body.conversation_id}, principal
    )
    from app.domain.shared_services.conversation_service import ConversationRevisionError

    try:
        bind_chat_turn_context("所有者限定业务任务", context)
    except PermissionError as exc:
        raise HTTPException(403, "无权访问指定会话") from exc
    except ConversationRevisionError as exc:
        raise HTTPException(409, "会话已变更，请重新打开原会话") from exc
    if attach_execution_mode(context) != "execute":
        raise HTTPException(409, "当前会话仅允许编制计划")
    return context


def register_owner_plan_routes(router: APIRouter) -> None:
    @router.post("/api/agent/owner-plans/preview")
    def preview_owner_plan(
        body: Preview, principal: AgentPrincipal = Depends(require_agent_principal)
    ):
        context = _context(body, principal)
        from app.application.excel_export_limits import export_input_error

        steps = []
        for workbook in body.workbooks:
            params = {"file_path": f"{workbook.name}.xlsx", "rows": workbook.rows}
            if any(not row for row in workbook.rows) or export_input_error(params):
                raise HTTPException(422, "请核对工作簿的数据行和导出上限")
            if any(
                isinstance(cell, str) and cell.lstrip().startswith(("=", "+", "-", "@"))
                for row in workbook.rows
                for cell in (*row.keys(), *row.values())
            ):
                raise HTTPException(422, "此任务仅导出普通单元格，公式需要单独核对")
            steps.append({"tool_id": "excel_analysis", "action": "export", "params": params})
        if len({item.name.casefold() for item in body.workbooks}) != len(steps):
            raise HTTPException(422, "同一任务内的工作簿名称不能重复")
        if len(json.dumps(steps, ensure_ascii=False).encode()) > 12000:
            raise HTTPException(422, "此次授权的数据量超过预览上限")
        try:
            return {"success": True, "data": draft_plan(steps, context)}
        except (AgentModAuthorizationError, ApprovalGrantError) as exc:
            raise HTTPException(403, str(exc)) from exc
        except SQLAlchemyError as exc:
            raise HTTPException(503, "授权存储暂时不可用") from exc

    @router.post("/api/agent/owner-plans", status_code=202)
    def submit_owner_plan(
        body: Confirmation, principal: AgentPrincipal = Depends(require_agent_principal)
    ):
        if not body.confirmed:
            raise HTTPException(422, "请先确认本次任务的操作和期限")
        context = _context(body, principal)
        try:
            plan, claims = confirmed_plan(body.preview, context)
        except (AgentModAuthorizationError, ApprovalGrantError) as exc:
            raise HTTPException(403, str(exc)) from exc
        except SQLAlchemyError as exc:
            raise HTTPException(503, "授权存储暂时不可用") from exc
        context["turn_id"] = f"turn_{claims['jti']}"
        try:
            run = AgentOrchestrator().start_run_from_plan(
                user_id=principal.user_id,
                message=plan.intent,
                plan=plan,
                runtime_context=context,
                auto_execute=False,
                execution_queue=get_task_execution_repository(),
                owner_preapproval=claims,
            )
        except (SQLAlchemyError, TaskStorageUnavailable, TaskStorageMismatch) as exc:
            raise HTTPException(503, "任务队列暂时不可用，请在授权有效期内重试原请求") from exc
        notify_agent_task_dispatcher()
        return run_response(run, principal=principal)

    @router.post("/api/agent/owner-plans/{scope_id}/revoke")
    def revoke_owner_plan(
        scope_id: str, principal: AgentPrincipal = Depends(require_agent_principal)
    ):
        try:
            revoke_scope(scope_id, principal.user_id, principal.tenant_id)
        except ApprovalGrantError as exc:
            raise HTTPException(404, str(exc)) from exc
        except SQLAlchemyError as exc:
            raise HTTPException(503, "授权存储暂时不可用") from exc
        return {"success": True, "data": {"scope_id": scope_id, "state": "revoked"}}
