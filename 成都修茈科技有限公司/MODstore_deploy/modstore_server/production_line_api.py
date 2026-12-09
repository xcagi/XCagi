"""双线全流程 API：制作线 + 运营线 + 五线状态，触发、审批、状态查询。"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from modstore_server.api.service_auth import (
    require_admin_or_internal,
    require_admin_user,
    require_ops_line_peer_or_admin,
)
from modstore_server.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin/production-line", tags=["admin-production-line"])
_READ = [Depends(require_admin_or_internal)]
_ADMIN = [Depends(require_admin_user)]
_OPS_PEER = [Depends(require_ops_line_peer_or_admin)]


class PipelineRunRequest(BaseModel):
    line: str = "production"
    start_from: Optional[str] = None
    context: Optional[Dict[str, Any]] = None


class StepRejectionRequest(BaseModel):
    reason: str = ""


@router.get("/five-line-status", dependencies=_READ)
async def api_five_line_status():
    from modstore_server.production_line_orchestrator import get_five_line_status

    return {"ok": True, "data": get_five_line_status()}


@router.get("/status", dependencies=_READ)
async def api_pipeline_status():
    from modstore_server.production_line_orchestrator import get_production_line_status

    return {"ok": True, "data": get_production_line_status()}


@router.get("/dispatches/{queue_id}/handoff", dependencies=_ADMIN)
def api_dispatch_handoff(queue_id: int):
    from modstore_server.production_line_employee import read_management_handoff

    try:
        return read_management_handoff(queue_id)
    except RECOVERABLE_ERRORS as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/run")
async def api_pipeline_run(
    body: PipelineRunRequest = PipelineRunRequest(),
    _admin: Any = Depends(require_admin_user),
):
    from modstore_server.production_line_orchestrator import run_production_line

    result = await run_production_line(
        line=body.line,
        start_from=body.start_from,
        context={**(body.context or {}), "created_by_user_id": int(_admin.id)},
    )
    return {"ok": True, "data": result}


@router.post("/steps/{step_id}/approve")
async def api_step_approve(step_id: str, admin: Any = Depends(require_admin_user)):
    from modstore_server.production_line_orchestrator import (
        approve_production_line_step,
    )

    result = await approve_production_line_step(step_id, admin_user_id=int(admin.id))
    return {
        "ok": True,
        "data": {"step_id": result.step_id, "status": result.status.value},
    }


@router.post("/steps/{step_id}/reject")
async def api_step_reject(
    step_id: str,
    body: StepRejectionRequest = StepRejectionRequest(),
    admin: Any = Depends(require_admin_user),
):
    from modstore_server.production_line_orchestrator import reject_production_line_step

    result = await reject_production_line_step(
        step_id, admin_user_id=int(admin.id), reason=body.reason
    )
    return {
        "ok": True,
        "data": {"step_id": result.step_id, "status": result.status.value},
    }


@router.post("/stop")
async def api_pipeline_stop(_admin: Any = Depends(require_admin_user)):
    from modstore_server.production_line_orchestrator import (
        get_production_line_orchestrator,
    )

    orch = get_production_line_orchestrator()
    orch.stop_pipeline()
    return {"ok": True, "message": "流水线已停止"}


@router.get("/operations-health", dependencies=_READ)
async def api_operations_health():
    """运营线逐步健康度（优先拉 FHD，失败则仅返回 orchestrator 摘要）。"""
    import os

    import httpx

    fhd = (
        os.environ.get("XCAGI_FHD_INTERNAL_URL") or os.environ.get("FHD_INTERNAL_URL") or ""
    ).rstrip("/")
    if fhd:
        try:
            resp = httpx.get(f"{fhd}/api/operations-line/health", timeout=8.0)
            if resp.status_code < 400:
                data = resp.json()
                if isinstance(data, dict) and data.get("success"):
                    return {"ok": True, "source": "fhd", "data": data.get("data")}
        except RECOVERABLE_ERRORS:
            logger.debug("FHD operations-health fetch failed", exc_info=True)
    from modstore_server.production_line_orchestrator import get_production_line_status

    return {"ok": True, "source": "orchestrator", "data": get_production_line_status()}


@router.post("/event", dependencies=_OPS_PEER)
async def api_operations_event(body: Dict[str, Any]):
    """接收 FHD operations_line_bridge 事件 → 六线事件轨路由（须 X-Ops-Line-Secret 或管理员）。"""
    from modstore_server.six_line_event_router import handle_operations_line_event

    routed = handle_operations_line_event(body if isinstance(body, dict) else {})
    logger.info(
        "production-line event: step=%s routed=%s",
        body.get("step_id"),
        routed.get("routed"),
    )
    return {"ok": True, "received": body.get("step_id"), "routing": routed}


@router.post("/incident", dependencies=_OPS_PEER)
async def api_operations_incident(body: Dict[str, Any]):
    """对齐 FHD `/api/admin/production-line/incident`：写入 incident-bus，避免事件只进 outbox。"""
    from modstore_server.incident_bus import publish_unified_incident
    from modstore_server.six_line_event_router import handle_operations_line_event

    payload = body if isinstance(body, dict) else {}
    routed = handle_operations_line_event(payload)
    event_type = str(
        payload.get("event_type")
        or payload.get("type")
        or payload.get("kind")
        or "ops.line.incident"
    ).strip()
    summary = str(
        payload.get("summary")
        or payload.get("title")
        or payload.get("message")
        or payload.get("step_id")
        or event_type
    )[:1000]
    published = False
    try:
        published = bool(
            publish_unified_incident(
                scope=str(payload.get("scope") or "ops")[:64],
                summary=summary,
                source=str(payload.get("source") or "fhd_production_line_incident")[:64],
                event_type=event_type,
                payload=payload,
                priority=(
                    payload.get("priority") if isinstance(payload.get("priority"), int) else None
                ),
            )
        )
    except RECOVERABLE_ERRORS:
        logger.exception("production-line incident publish failed")
    logger.info(
        "production-line incident: event_type=%s published=%s routed=%s",
        event_type,
        published,
        routed.get("routed"),
    )
    return {
        "ok": True,
        "received": payload.get("step_id") or event_type,
        "published": published,
        "routing": routed,
    }


@router.get("/event-rail/status", dependencies=_READ)
async def api_event_rail_status():
    """事件轨状态：路由表条数、digest backlog 积压。"""
    from modstore_server.six_line_event_router import get_event_rail_status

    return {"ok": True, "data": get_event_rail_status()}


@router.get("/time-rail/graph", dependencies=_READ)
async def api_time_rail_graph():
    """时间轨机器可读 workflow 图（节点 + 边 + phase）。"""
    from modstore_server.time_rail_workflow import graph_api_payload

    return graph_api_payload()


@router.get("/time-rail/status", dependencies=_READ)
async def api_time_rail_status(node_id: Optional[str] = None):
    """时间轨节点 runtime：last_run / ok / guard_active。"""
    from modstore_server.time_rail_workflow import collect_node_runtime_status

    ids = [node_id.strip()] if node_id and node_id.strip() else None
    data = collect_node_runtime_status(node_ids=ids)
    return {"ok": True, "data": data}


@router.post("/time-rail/maintenance/sync", dependencies=_ADMIN)
async def api_time_rail_maintenance_sync(limit: int = 32):
    """把缺证时间轨节点同步进事件轨 backlog，供下一次 Vibe 自维护。"""
    from modstore_server.time_rail_workflow import sync_missing_evidence_backlog

    return {"ok": True, "data": sync_missing_evidence_backlog(limit=limit)}


@router.post("/webhook-outbox/process", dependencies=_ADMIN)
async def api_webhook_outbox_process(limit: int = 20):
    from modstore_server.cs_webhook_outbox import process_pending_outbox

    return {"ok": True, "data": process_pending_outbox(limit=limit)}


@router.get("/webhook-outbox/status", dependencies=_READ)
async def api_webhook_outbox_status():
    """Non-PII retry-queue health; imported legacy rows are never replayed here."""
    from modstore_server.cs_webhook_outbox import outbox_status_summary

    return {"ok": True, "data": outbox_status_summary()}


@router.post("/webhook-outbox/replay/{landing_contact_id}", dependencies=_ADMIN)
async def api_webhook_replay(landing_contact_id: int):
    from modstore_server.cs_webhook_outbox import replay_by_landing_contact_id

    return {"ok": True, "data": replay_by_landing_contact_id(int(landing_contact_id))}


@router.get("/steps", dependencies=_READ)
async def api_pipeline_steps(line: str = "production"):
    from modstore_server.production_line_orchestrator import (
        OPERATIONS_LINE_STEPS,
        PRODUCTION_LINE_STEPS,
        get_production_line_orchestrator,
    )

    orch = get_production_line_orchestrator()
    steps_list = PRODUCTION_LINE_STEPS if line == "production" else OPERATIONS_LINE_STEPS
    steps = []
    for s in steps_list:
        status = orch.get_step_status(s.step_id)
        steps.append(
            {
                "step_id": s.step_id,
                "name": s.name,
                "description": s.description,
                "employee_ids": s.employee_ids,
                "sub_steps": s.sub_steps,
                "approval_gate": s.approval_gate.value,
                "auto_trigger_next": s.auto_trigger_next,
                "cross_line_trigger": s.cross_line_trigger,
                "status": status.value,
            }
        )
    return {"ok": True, "data": steps, "line": line}
