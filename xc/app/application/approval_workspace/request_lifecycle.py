"""Submission, withdrawal, and applicant-owned retention transactions."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime, timedelta

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy import inspect
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.db.models.approval import (
    ApprovalAction,
    ApprovalFlow,
    ApprovalFlowNode,
    ApprovalRecord,
    ApprovalRequest,
    ApprovalStatus,
)
from app.db.models.user import User
from app.domain.context.current_request import current_tenant_id, tenant_scope
from app.domain.shared_services.ai_action_audit_service import has_approval_submission
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest
from app.neuro_bus.application_neuro_bridge import (
    approval_creation_event_id,
    approval_event_identity,
    notify_committed_approval,
)
from app.utils.operational_errors import INFRA_TRANSIENT

from .access import (
    FINAL_STATUSES,
    normalize_statuses,
    single_step_policy_required,
    supported_approval_flow,
)
from .protocols import ApprovalAccess, AuditWriter, JsonObject, RequestView, WorkspaceResponse
from .repository import OA_TYPES, ApprovalRepository, office_reviewer_id


class RequestLifecycle:
    def __init__(
        self,
        repository: ApprovalRepository,
        access: ApprovalAccess,
        audit: AuditWriter,
        view: RequestView,
        ordered_nodes: Callable[[Session, int], list[ApprovalFlowNode]],
        request_number: Callable[[], str],
    ) -> None:
        self.repository = repository
        self.access = access
        self.audit = audit
        self.view = view
        self.ordered_nodes = ordered_nodes
        self.request_number = request_number

    def submit_request(
        self, request: Request, body: JsonObject, x_user_id: str | None
    ) -> WorkspaceResponse:
        """提交一个新的审批请求；按 ``flow_key`` 找到流程并定位首个有效节点。"""
        flow_key = str(body.get("flow_key") or "").strip()
        business_type = str(body.get("business_type") or "general").strip()
        if (business_type in OA_TYPES) != self.repository.office:
            raise HTTPException(403, "请通过相应的业务工作台提交申请")
        title = str(body.get("title") or "").strip()
        if not flow_key or not title:
            raise HTTPException(status_code=400, detail="flow_key 与 title 为必填项")
        actor = self.access.actor(request, x_user_id)
        if actor is None:
            raise HTTPException(status_code=401, detail="请先登录")
        key = body.get("idempotency_key")
        header_key = request.headers.get("Idempotency-Key")
        if key is not None and (not isinstance(key, str) or not key.strip() or len(key) > 160):
            raise HTTPException(status_code=400, detail="idempotency_key 须为 1 至 160 个字符")
        if isinstance(header_key, str):
            if not header_key.strip() or len(header_key) > 160:
                raise HTTPException(status_code=400, detail="Idempotency-Key 须为 1 至 160 个字符")
            if key is not None and key.strip() != header_key.strip():
                raise HTTPException(status_code=400, detail="审批提交的幂等键不一致")
            key = header_key
        if key is not None:
            key = key.strip()
        business_id = body.get("business_id")
        fields = {
            "business_type": business_type,
            "business_id": int(business_id)
            if isinstance(business_id, (int, str)) and str(business_id).isdigit()
            else None,
            "business_data": json.dumps(body["business_data"], ensure_ascii=False, sort_keys=True)
            if body.get("business_data")
            else None,
            "applicant_name": str(body.get("applicant_name") or "").strip() or None,
            "applicant_department": str(body.get("applicant_department") or "").strip() or None,
            "title": title,
            "description": str(body.get("description") or "").strip() or None,
            "priority": str(body.get("priority") or "normal").strip() or "normal",
        }
        request_no = ""
        committing = False
        try:
            with self.repository.session() as db:
                tenant = self._applicant_tenant(db, actor)
                request_no = (
                    "APR-" + canonical_digest([tenant, actor, key])[:60]
                    if key is not None
                    else self.request_number()
                )
                if key is not None:
                    original = self._submitted_receipt(
                        db, actor, tenant, request_no, flow_key, fields,
                        reconcile=request.headers.get("X-Reconcile-Approval-Event") == "1",
                    )
                    if original is not None:
                        return original
                flow_query = db.query(ApprovalFlow).filter(
                    ApprovalFlow.flow_key == flow_key,
                    self.repository.business_scope(ApprovalFlow),
                    ApprovalFlow.is_active == True,
                    ApprovalFlow.is_deleted == False,
                )
                if self.repository.office:
                    flow_query = flow_query.with_for_update(read=True)
                flow = flow_query.first()
                if self.repository.office and flow and (
                    flow.business_type != business_type or not flow_key.startswith(f"oa:{tenant}:")
                ):
                    raise HTTPException(409, "所选流程与申请类别或企业不匹配")
                if not flow:
                    return JSONResponse(
                        {
                            "success": False,
                            "message": f"未找到启用的审批流程：{flow_key}",
                            "data": None,
                        },
                        status_code=404,
                    )
                nodes = self.ordered_nodes(db, flow.id)
                if not nodes:
                    return JSONResponse(
                        {"success": False, "message": "审批流程未配置任何启用节点", "data": None},
                        status_code=400,
                    )
                if (
                    len(nodes) != 1
                    or flow.allow_transfer
                    or flow.allow_delegate
                    or not supported_approval_flow(flow, nodes)
                ):
                    return single_step_policy_required()
                first_node = nodes[0]
                if self.repository.office:
                    reviewer_id = office_reviewer_id(first_node)
                    reviewer = (
                        db.query(User.id)
                        .filter(User.id == reviewer_id, User.tenant_id == tenant, User.is_active.is_(True))
                        .with_for_update(read=True)
                        .first()
                    )
                    if not reviewer:
                        raise HTTPException(409, "该流程缺少本企业有效的审批人")
                req = ApprovalRequest(
                    request_no=request_no,
                    tenant_id=tenant,
                    applicant_id=actor,
                    flow_id=flow.id,
                    current_node_id=first_node.id,
                    current_node_order=first_node.node_order,
                    status=ApprovalStatus.PENDING.value,
                    **fields,
                )
                db.add(req)
                db.flush()
                # Hold the unique request number before checking its permanent
                # creation audit, including a deletion concurrent with this insert.
                if key is not None and has_approval_submission(db, actor, request_no):
                    raise HTTPException(status_code=410, detail="原审批申请已清理")
                self.audit(
                    db,
                    actor=actor,
                    action="approval.submit",
                    payload={
                        "request_id": req.id,
                        "request_no": req.request_no,
                        "flow_id": flow.id,
                        "flow_key": flow.flow_key,
                        "business_type": business_type,
                        "business_id": req.business_id,
                        "first_node_id": first_node.id,
                    },
                )
                receipt = self.view(req, include_records=True)
                # Freeze the observer's row too. SQLAlchemy normally expires it on commit.
                db.expunge(req)
                committing = True
        except (DBAPIError, *INFRA_TRANSIENT) as exc:
            # A unique-key race or a lost commit acknowledgement can refer to a
            # durable original. Only a fresh, still-authorized read may confirm it.
            if not committing and not (key is not None and isinstance(exc, IntegrityError)):
                raise
            if self.access.actor(request, x_user_id) != actor:
                raise HTTPException(status_code=401, detail="原会话不可用") from exc
            try:
                with self.repository.session() as db:
                    if self._applicant_tenant(db, actor) != tenant:
                        raise HTTPException(status_code=403, detail="申请人企业已变更")
                    original = self._submitted_receipt(
                        db, actor, tenant, request_no, flow_key, fields
                    )
            except (DBAPIError, *INFRA_TRANSIENT):
                original = None
            if original is not None:
                if committing:
                    queued = notify_committed_approval(req, actor_id=actor, action="created")
                    original["event_delivery"] = {
                        "status": "queued" if queued else "unconfirmed", "request_no": request_no,
                    }
                return original
            if not committing:
                raise
            return JSONResponse(
                {
                    "success": False,
                    "code": "approval_commit_unconfirmed",
                    "request_no": request_no,
                    "reconciliation_required": True,
                    "retryable": False,
                    "message": "提交结果待核对，请按原申请编号查询。",
                },
                status_code=503,
            )
        queued = notify_committed_approval(req, actor_id=actor, action="created")
        return {"success": True, "data": receipt, "event_delivery": {
            "status": "queued" if queued else "unconfirmed", "request_no": request_no,
        }}

    @staticmethod
    def _applicant_tenant(db: Session, actor: int) -> int | None:
        applicant = (
            db.query(User)
            .filter(User.id == actor, User.is_active.is_(True))
            .with_for_update(read=True)
            .first()
        )
        tenant = current_tenant_id()
        if applicant is None or (tenant is not None and applicant.tenant_id != tenant):
            raise HTTPException(status_code=403, detail="申请人当前无权提交此审批")
        return applicant.tenant_id

    def _submitted_receipt(
        self,
        db: Session,
        actor: int,
        tenant: int | None,
        request_no: str,
        flow_key: str,
        fields: JsonObject,
        *,
        reconcile: bool = False,
    ) -> JsonObject | None:
        # The authenticated applicant row is the authority even outside request middleware.
        with tenant_scope(tenant):
            row = (
                db.query(ApprovalRequest)
                .filter_by(
                    request_no=request_no,
                    applicant_id=actor,
                    tenant_id=tenant,
                )
                .first()
            )
            if row is None:
                return None
            if row.flow.flow_key != flow_key or any(
                getattr(row, name) != value
                for name, value in fields.items()
                if not (self.repository.office and name == "applicant_name")
            ):
                raise HTTPException(status_code=409, detail="原申请编号已绑定其他提交内容")
            response: JsonObject = {
                "success": True,
                "data": self.view(row, include_records=True),
                "deduplicated": True,
                "replayed": True,
            }
            if reconcile:
                from app.db.models.neuro_event_log import NeuroEventLog

                identity = approval_event_identity(row)
                event_id = approval_creation_event_id(identity)
                observed = None
                if event_id and inspect(db.get_bind()).has_table(NeuroEventLog.__tablename__):
                    observed = (
                        db.query(NeuroEventLog.id)
                        .filter_by(
                            event_id=event_id,
                            correlation_id=identity["request_id"],
                            event_type="application.approval.changed",
                            domain="safety",
                        )
                        .first()
                    )
                status = "consumed" if observed else "unconfirmed"
                if not observed and event_id and notify_committed_approval(
                    row, actor_id=actor, action="created"
                ):
                    status = "queued"
                response["event_delivery"] = {
                    "status": status, "request_no": request_no, "event_id": event_id,
                }
            return response

    def cleanup_requests(
        self, request: Request, body: JsonObject, x_user_id: str | None
    ) -> WorkspaceResponse:
        """批量清理已完成的审批记录。

        Body 参数::

            {
              "statuses": ["approved", "rejected", "withdrawn", "cancelled"],
                                  # 或 "all" / "completed"；默认全部终态
              "before_days": 0,    # 仅清理 N 天之前的记录；0/不传表示不限
              "scope": "self",    # "self" 仅清理本人（默认）；其他值暂不支持
              "dry_run": false    # true 时只返回待清理数量，不真正删除
            }
        """
        actor = self.access.actor(request, x_user_id)
        if actor is None:
            raise HTTPException(status_code=401, detail="请先登录")
        try:
            if "statuses" in body and "status" in body:
                raise ValueError("请仅指定 statuses 或 status")
            status_filter = body.get("statuses", body.get("status"))
            if ("statuses" in body or "status" in body) and status_filter is None:
                raise ValueError("状态筛选不能为空")
            statuses = normalize_statuses(status_filter)
            dry_run = body.get("dry_run", False)
            if not isinstance(dry_run, bool):
                raise ValueError("dry_run 必须为布尔值")
            before_days_raw = body.get("before_days")
            before_days: int | None = None
            cutoff: datetime | None = None
            if before_days_raw is not None:
                if isinstance(before_days_raw, str) and before_days_raw.strip().isdecimal():
                    days = int(before_days_raw)
                elif type(before_days_raw) is int:
                    days = before_days_raw
                else:
                    raise ValueError("before_days 必须为非负整数")
                if days < 0:
                    raise ValueError("before_days 必须为非负整数")
                if days:
                    before_days = days
                    cutoff = datetime.now() - timedelta(days=days)
        except (ValueError, OverflowError) as exc:
            raise HTTPException(status_code=400, detail="无效的审批清理筛选") from exc
        scope = str(body.get("scope") or "self").strip() or "self"
        if scope != "self":
            return JSONResponse(
                {"success": False, "message": f"暂不支持的清理范围：{scope}"}, status_code=400
            )
        with self.repository.session() as db:
            query = db.query(ApprovalRequest).filter(
                self.repository.business_scope(ApprovalRequest),
                ApprovalRequest.applicant_id == actor,
                ApprovalRequest.status.in_(statuses),
            )
            if cutoff is not None:
                query = query.filter(ApprovalRequest.created_at < cutoff)
            items = query.all()
            matched = len(items)
            if dry_run or matched == 0:
                return {
                    "success": True,
                    "data": {
                        "matched": matched,
                        "deleted": 0,
                        "dry_run": dry_run,
                        "statuses": statuses,
                        "before_days": before_days,
                    },
                }
            ids = [req.id for req in items]
            nos = [req.request_no for req in items]
            self.audit(
                db,
                actor=actor,
                action="approval.cleanup",
                payload={
                    "count": matched,
                    "statuses": statuses,
                    "before_days": before_days,
                    "request_ids": ids[:500],
                    "request_nos": nos[:500],
                },
            )
            for req in items:
                db.delete(req)
            db.commit()
            return {
                "success": True,
                "data": {
                    "matched": matched,
                    "deleted": matched,
                    "dry_run": False,
                    "statuses": statuses,
                    "before_days": before_days,
                },
            }

    def withdraw_request(
        self, request_id: int, http_request: Request, body: JsonObject, x_user_id: str | None
    ) -> WorkspaceResponse:
        # Never accept an untrusted body user_id as withdrawal authority.
        actor = self.access.actor(http_request, x_user_id)
        if actor is None:
            raise HTTPException(status_code=401, detail="请先登录")
        with self.repository.session() as db:
            req = self.repository.request(db, request_id)
            if not req:
                return JSONResponse(
                    {"success": False, "message": "审批请求不存在"}, status_code=404
                )
            if req.applicant_id != actor:
                return JSONResponse(
                    {"success": False, "message": "只有申请人可以撤回"}, status_code=403
                )
            # Hold the original applicant row through the withdrawal commit.
            # Account deactivation or tenant transfer must not race this CAS.
            applicant = (
                db.query(User)
                .filter(User.id == actor, User.is_active.is_(True))
                .with_for_update(read=True)
                .first()
            )
            if applicant is None or (
                req.tenant_id is not None and applicant.tenant_id != req.tenant_id
            ):
                return JSONResponse(
                    {"success": False, "message": "申请人已停用或企业归属发生变更"},
                    status_code=403,
                )
            if req.status not in (ApprovalStatus.PENDING.value, ApprovalStatus.IN_PROGRESS.value):
                return JSONResponse(
                    {"success": False, "message": f"当前状态不可撤回：{req.status}"},
                    status_code=400,
                )
            flow = req.flow
            if flow is not None and flow.allow_withdraw is False:
                return JSONResponse(
                    {"success": False, "message": "该流程不允许撤回"}, status_code=400
                )
            status_before = req.status
            if self.access.is_workflow(req):
                try:
                    business = json.loads(req.business_data or "{}")
                except (ValueError, TypeError):
                    business = {}
                (business.get("durable_workflow_snapshot") if isinstance(business, dict) else None)
                conflict = isinstance(business, dict) and "agent_execution_claim" in business
                if not conflict:
                    # Reject stale snapshots and duplicate withdrawal commits.
                    conflict = (
                        db.query(ApprovalRequest)
                        .filter(
                            ApprovalRequest.id == req.id,
                            ApprovalRequest.tenant_id == req.tenant_id,
                            ApprovalRequest.status == status_before,
                            ApprovalRequest.current_node_id == req.current_node_id,
                            ApprovalRequest.current_node_order == req.current_node_order,
                            ApprovalRequest.business_data == req.business_data,
                        )
                        .update(
                            {ApprovalRequest.status: ApprovalStatus.WITHDRAWN.value},
                            synchronize_session=False,
                        )
                        != 1
                    )
                if conflict:
                    db.rollback()
                    return JSONResponse(
                        {"success": False, "message": "该审批已被领取或状态已变更，请核对原任务。"},
                        status_code=409,
                    )
            if not self.access.is_workflow(req):
                claimed = (
                    db.query(ApprovalRequest)
                    .filter(
                        ApprovalRequest.id == req.id,
                        ApprovalRequest.tenant_id == req.tenant_id,
                        ApprovalRequest.status == status_before,
                        ApprovalRequest.current_node_id == req.current_node_id,
                        ApprovalRequest.current_node_order == req.current_node_order,
                    )
                    .update(
                        {ApprovalRequest.status: ApprovalStatus.WITHDRAWN.value},
                        synchronize_session=False,
                    )
                    == 1
                )
                if not claimed:
                    db.rollback()
                    return JSONResponse(
                        {"success": False, "message": "申请已被审批或状态变更，请刷新原申请"},
                        status_code=409,
                    )
            current_node = req.current_node
            record = ApprovalRecord(
                request_id=req.id,
                node_id=current_node.id if current_node else 0,
                node_name=current_node.node_name if current_node else "",
                node_order=current_node.node_order if current_node else 0,
                approver_id=actor,
                action=ApprovalAction.WITHDRAW.value,
                opinion="申请人撤回",
                is_passed=False,
            )
            db.add(record)
            req.status = ApprovalStatus.WITHDRAWN.value
            self.audit(
                db,
                actor=actor,
                action="approval.withdraw",
                payload={
                    "request_id": req.id,
                    "request_no": req.request_no,
                    "flow_id": req.flow_id,
                    "status_before": status_before,
                    "status_after": req.status,
                },
            )
            db.commit()
            db.refresh(req)
            notify_committed_approval(req, actor_id=actor)
            return {"success": True, "data": self.view(req, include_records=True)}

    def delete_request(
        self, request_id: int, http_request: Request, x_user_id: str | None
    ) -> WorkspaceResponse:
        """物理删除单个审批申请（仅申请人本人，且必须处于终态。

        级联删除 ``approval_records``；会写入一条 ``approval.delete`` 审计。
        """
        actor = self.access.actor(http_request, x_user_id)
        if actor is None:
            raise HTTPException(status_code=401, detail="请先登录")
        with self.repository.session() as db:
            req = self.repository.request(db, request_id)
            if not req:
                return JSONResponse(
                    {"success": False, "message": "审批请求不存在"}, status_code=404
                )
            if req.applicant_id != actor:
                return JSONResponse(
                    {"success": False, "message": "只有申请人可以删除自己的审批记录"},
                    status_code=403,
                )
            if req.status not in FINAL_STATUSES:
                return JSONResponse(
                    {
                        "success": False,
                        "message": f"进行中的审批不能删除，请先撤回（当前状态：{req.status}）",
                    },
                    status_code=400,
                )
            snapshot = {
                "request_id": req.id,
                "request_no": req.request_no,
                "flow_id": req.flow_id,
                "business_type": req.business_type,
                "business_id": req.business_id,
                "title": req.title,
                "status": req.status,
            }
            self.audit(db, actor=actor, action="approval.delete", payload=snapshot)
            db.delete(req)
            db.commit()
            return {"success": True, "data": {"deleted": 1, "request_id": request_id}}
