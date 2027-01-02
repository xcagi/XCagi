"""Advance the original employee handoff under the current platform operator."""

from __future__ import annotations

import re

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
async def advance(sid: int, request: Request, review: ScopeReview | None = None, parallel_intake: bool = False,
                  auto_intake: bool = False, public_contact: bool = False):
    require_execution_host(request)
    context = request_runtime_context(request)
    if not platform_employee_actor(context):
        raise HTTPException(403, "需要当前平台管理员权限。")
    if sid <= 0:
        raise HTTPException(400, "需求单号无效。")
    actor = canonical_digest([desktop_installation_id(), context["user_id"], context.get("tenant_id") or ""])
    if (auto_intake and (review is not None or parallel_intake)) or (public_contact and not auto_intake):
        raise HTTPException(409, "自动接待只允许核对原需求。")
    body = {"actor": actor}
    if parallel_intake or (auto_intake and not public_contact):
        body["include_intake"] = True
    if public_contact:
        body["public_contact"] = True
    if review is not None:
        body["review"] = review.model_dump()

    def check_actor():
        now = request_runtime_context(request)
        if not platform_employee_actor(now) or any(
            now.get(k) != context.get(k) for k in ("user_id", "tenant_id", "_actor_authorization")
        ):
            raise HTTPException(403, "当前员工调度身份已变化。")

    async def progress(**receipt):
        check_actor()
        row = await _market(sid, {**body, **receipt})
        check_actor()
        if (type(row.get("landing_contact_id")) is not int or row["landing_contact_id"] != sid
                or not re.fullmatch(r"WO-[0-9a-f]{12}", str(row.get("work_order_id")))
                or not re.fullmatch(r"[0-9a-f]{64}", str(row.get("requirements_sha256")))
                or row.get("status") not in {"service", "partner", "assessed", "awaiting_review"}):
            raise HTTPException(409, "原咨询与交接记录不一致。")
        return row

    async def advance_task(state):
        check_actor()
        result = await run_in_threadpool(dispatch_or_read, selected_task(state), context)
        check_actor()
        if result["status"] != "employee_read":
            return result, state
        receipt = {k: result[k] for k in ("employee_id", "parent_run_id", "child_run_id", "requirements_sha256", "assessment")}
        for key in ("missing_fields", "questionnaire_sha256"):
            if key in result:
                receipt[key] = result[key]
        if (receipt["requirements_sha256"] != state["requirements_sha256"]
                or result.get("work_order_id") != state["work_order_id"]):
            raise HTTPException(409, "员工核对的需求已变更。")
        updated = await progress(**receipt)
        if any(updated[key] != state[key] for key in ("work_order_id", "requirements_sha256")):
            raise HTTPException(409, "原工单已变更。")
        return result, updated

    state = await progress()
    body.pop("review", None)
    if auto_intake:
        if state["status"] == "service":
            result, updated = await advance_task(state)
            if result["status"] != "employee_read":
                return {"status": result["status"]}
            if updated["status"] == "service" or updated.get("customer_service_run_id") != result["child_run_id"]:
                raise HTTPException(409, "未读回原客服任务。")
            state = updated
        return {"status": state["status"]}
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
