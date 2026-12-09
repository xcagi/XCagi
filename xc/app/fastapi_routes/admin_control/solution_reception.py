"""Advance the original employee handoff under the current platform operator."""

from __future__ import annotations

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from app.application.admin_control.duty_dispatch import platform_employee_actor
from app.application.admin_control.solution_reception import dispatch_or_read, selected_task
from app.application.desktop_delivery_receipt import desktop_installation_id
from app.application.modstore_local_client import internal_auth_headers, modstore_base_url
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest
from app.fastapi_routes._route_helpers import require_execution_host
from app.fastapi_routes.domains.agent.route_support import request_runtime_context

router = APIRouter()


class ScopeReview(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    scope: str = Field(min_length=1, max_length=1000)
    acceptance: str = Field(min_length=1, max_length=1000)
    dependencies: str = Field(min_length=1, max_length=1000)


async def _market(sid: int, body: dict) -> dict:
    headers = internal_auth_headers()
    if not headers:
        raise HTTPException(503, "市场服务间身份尚未配置，原咨询待交接。")
    url = f"{modstore_base_url()}/api/internal/solution-receptions/{sid}/progress"
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=10) as client:
            health = await client.get(f"{modstore_base_url()}/api/health")
            health.raise_for_status()
            csrf = client.cookies.get("csrf_token")
            if csrf:
                headers["X-CSRF-Token"] = csrf
            response = await client.post(url, json=body, headers=headers)
        if response.status_code in (404, 409):
            raise HTTPException(response.status_code, response.json().get("detail", "无法核对原工单。"))
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(503, "市场交接暂不可用，请恢复后核对原工单。") from exc


@router.post("/local/solution-receptions/{sid}/advance")
async def advance(sid: int, request: Request, review: ScopeReview | None = None, parallel_intake: bool = False):
    require_execution_host(request)
    context = request_runtime_context(request)
    if not platform_employee_actor(context):
        raise HTTPException(403, "需要当前平台管理员权限。")
    if sid <= 0:
        raise HTTPException(400, "需求单号无效。")
    actor = canonical_digest([desktop_installation_id(), context["user_id"], context.get("tenant_id") or ""])
    body = {"actor": actor}
    if parallel_intake:
        body["include_intake"] = True

    async def advance_task(state):
        if not platform_employee_actor(request_runtime_context(request)):
            raise HTTPException(403, "当前员工调度权限已变化。")
        result = await run_in_threadpool(dispatch_or_read, selected_task(state), context)
        if result["status"] != "employee_read":
            return result, state
        if not platform_employee_actor(request_runtime_context(request)):
            raise HTTPException(403, "当前员工调度权限已变化。")
        receipt = {k: result[k] for k in ("employee_id", "parent_run_id", "child_run_id", "requirements_sha256", "assessment")}
        for key in ("missing_fields", "questionnaire_sha256"):
            if key in result:
                receipt[key] = result[key]
        return result, await _market(sid, {**body, **receipt})

    if review is not None:
        state = await _market(sid, {**body, "review": review.model_dump()})
    else:
        state = await _market(sid, body)
    if state["status"] not in {"service", "partner", "assessed", "awaiting_review"}:
        raise HTTPException(409, "待交接状态无法核对。")
    intake = None
    if parallel_intake:
        if state.get("intake_receipt"):
            intake = {"status": "employee_read", **state["intake_receipt"]}
        elif state["status"] != "assessed":
            # Queue independent, scoped work immediately. The formal assessment
            # below still requires a completed customer-service task and brief.
            intake, refreshed = await advance_task({**state, "status": "partner_intake",
                                                    "requirements": state["intake_requirements"]})
            if intake["status"] == "employee_read":
                state = refreshed
    if state["status"] in {"service", "partner"}:
        result, refreshed = await advance_task(state)
        if result["status"] != "employee_read":
            response = result
        else:
            state = refreshed
            response = state
    else:
        response = state
    # Keep raw intake analysis on the host bridge. The operator sees the
    # original application and customer answers via the existing work order.
    response = {k: v for k, v in response.items() if k not in {"intake_requirements", "known_fields", "intake_receipt", "brief_answers", "brief_questionnaire", "service_questionnaire"}}
    if parallel_intake:
        response.update(intake_review=intake, customer_answers=state.get("customer_answers") or {},
                        confirmed_questionnaire=state.get("confirmed_questionnaire") or {})
    return response
