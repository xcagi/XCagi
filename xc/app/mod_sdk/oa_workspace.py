"""Tenant-scoped access to the host approval ledger for the installed OA package."""

from __future__ import annotations

import json
from contextlib import contextmanager
from hashlib import sha256

from fastapi import HTTPException, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.application import approval_workspace_app_service as service
from app.application import tenant_rbac_policy
from app.application.approval_workspace.access import node_has_reviewer
from app.application.approval_workspace.repository import (
    OA_TYPES,
    ApprovalRepository,
    office_reviewer_id,
)
from app.db.models.approval import ApprovalFlow, ApprovalFlowNode, ApprovalRecord, ApprovalRequest
from app.db.models.user import User
from app.domain.context.current_request import current_tenant_id, owned_tenant_scope
from app.mod_sdk import runtime_frontend

OA_WORKSPACE_API_VERSION = 1
_OPEN = ("pending", "in_progress")


def _can_configure(user) -> bool:
    return user.tier == "admin" or tenant_rbac_policy.owner_permission_for_user(user)


@contextmanager
def _workspace(request: Request, *, admin: bool = False):
    user = service.get_logged_in_user(request)
    tenant = user.tenant_id
    if type(tenant) is not int or tenant <= 0 or current_tenant_id() not in (None, tenant):
        raise HTTPException(403, "OA 需要已绑定当前企业的账号")
    runtime_frontend.authorized_install(request, "xcagi-oa")
    if admin and not _can_configure(user):
        raise HTTPException(403, "仅本企业负责人或管理账号可以配置 OA 流程")
    with owned_tenant_scope(tenant):
        yield user, ApprovalRepository(lambda: service.get_db(), office=True)


def _name(user):
    return (user.display_name or user.username)[:64]


def _view(row, actor: int, *, detail: bool):
    data = service._request_to_dict(row, include_records=detail)
    active = row.status in _OPEN
    data["can_approve"] = active and node_has_reviewer(row.current_node, actor)
    data["can_withdraw"] = active and row.applicant_id == actor and row.flow.allow_withdraw
    return data


def flows(request: Request, business_type: str | None):
    with _workspace(request) as (user, repo), repo.session() as db:
        query = db.query(ApprovalFlow).filter(
            repo.business_scope(ApprovalFlow),
            ApprovalFlow.is_active.is_(True),
            ApprovalFlow.is_deleted.is_(False),
            ApprovalFlow.flow_key.startswith(f"oa:{user.tenant_id}:"),
        )
        if business_type:
            query = query.filter(ApprovalFlow.business_type == business_type)
        rows = query.options(selectinload(ApprovalFlow.nodes)).order_by(ApprovalFlow.id).all()
        reviewer_ids = {
            office_reviewer_id(node) for row in rows for node in row.nodes if node.is_active
        }
        valid = (
            {
                uid
                for (uid,) in db.query(User.id)
                .filter(
                    User.id.in_(reviewer_ids),
                    User.tenant_id == user.tenant_id,
                    User.is_active.is_(True),
                )
                .all()
            }
            if reviewer_ids
            else set()
        )
        data = []
        for row in rows:
            nodes = [node for node in row.nodes if node.is_active]
            if len(nodes) == 1 and office_reviewer_id(nodes[0]) in valid:
                data.append(
                    {
                        "id": row.id,
                        "flow_name": row.flow_name,
                        "flow_key": row.flow_key,
                        "business_type": row.business_type,
                    }
                )
        return {"success": True, "data": data, "can_configure": _can_configure(user)}


def reviewers(request: Request):
    with _workspace(request, admin=True) as (user, repo), repo.session() as db:
        rows = (
            db.query(User)
            .filter(User.tenant_id == user.tenant_id, User.is_active.is_(True))
            .order_by(User.id)
            .all()
        )
        return {"success": True, "data": [{"id": row.id, "name": _name(row)} for row in rows]}


def create_flow(request: Request, kind: str, name: str, reviewer: int):
    with _workspace(request, admin=True) as (user, repo):
        if kind not in OA_TYPES:
            raise HTTPException(422, "未知办公事项")
        with repo.session() as db:
            available = (
                db.query(User.id)
                .filter(
                    User.id == reviewer, User.tenant_id == user.tenant_id, User.is_active.is_(True)
                )
                .first()
            )
            if not available:
                raise HTTPException(422, "请选择本企业有效审批人")
        identity = json.dumps([kind, name, reviewer], ensure_ascii=False).encode()
        key = f"oa:{user.tenant_id}:{sha256(identity).hexdigest()[:40]}"
        payload = {
            "flow": {"business_type": kind, "flow_name": name, "flow_key": key},
            "nodes": [
                {"node_name": "办公审批", "approver_type": "user", "approver_ids": [reviewer]}
            ],
        }
        try:
            result = service._flows(repo).create_flow(payload, user.id)
        except IntegrityError:
            result = None
        if result is not None and getattr(result, "status_code", None) != 409:
            return result
        with repo.session() as db:
            existing = db.query(ApprovalFlow).filter_by(flow_key=key, is_deleted=False).first()
            if existing and existing.is_active:
                return {"success": True, "data": existing.to_dict(), "deduplicated": True}
            if existing is not None:
                raise HTTPException(409, "此流程已停用，如需重新配置请使用新的流程名称")
            raise HTTPException(409, "流程发生变更，请刷新后重试")


def disable_flow(request: Request, flow_id: int):
    with _workspace(request, admin=True) as (user, repo):
        return service._flows(repo).toggle_flow_active(flow_id, {"is_active": False}, user.id)


def submit(request: Request, body: dict):
    with _workspace(request) as (user, repo):
        payload = {**body, "applicant_name": _name(user)}
        return service._requests(repo).submit_request(request, payload, None)


def _assigned(db, user):
    nodes = (
        db.query(ApprovalFlowNode)
        .join(ApprovalFlow)
        .filter(
            ApprovalFlow.flow_key.startswith(f"oa:{user.tenant_id}:"),
            ApprovalFlow.business_type.in_(OA_TYPES),
        )
    )
    ids = [node.id for node in nodes if node_has_reviewer(node, user.id)]
    return ApprovalRequest.current_node_id.in_(ids)


def _reviewed(actor: int):
    return ApprovalRequest.records.any(
        (ApprovalRecord.approver_id == actor) & ApprovalRecord.action.in_(("approve", "reject"))
    )


def list_requests(request: Request, queue: str, page: int, page_size: int):
    with _workspace(request) as (user, repo), repo.session() as db:
        query = db.query(ApprovalRequest).filter(
            repo.business_scope(ApprovalRequest), ApprovalRequest.tenant_id == user.tenant_id
        )
        if queue == "pending":
            query = query.filter(ApprovalRequest.status.in_(_OPEN), _assigned(db, user))
        elif queue == "reviewed":
            query = query.filter(_reviewed(user.id))
        else:
            query = query.filter(ApprovalRequest.applicant_id == user.id)
        total = query.count()
        rows = (
            query.options(
                selectinload(ApprovalRequest.flow), selectinload(ApprovalRequest.current_node)
            )
            .order_by(ApprovalRequest.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
            .all()
        )
        return {
            "success": True,
            "data": [_view(row, user.id, detail=False) for row in rows],
            "pagination": {"total": total, "page": page, "page_size": page_size},
        }


def _visible_request(db, repo, request_id, actor):
    row = repo.request(db, request_id)
    if row is not None and (
        row.applicant_id == actor
        or node_has_reviewer(row.current_node, actor)
        or any(r.approver_id == actor and r.action in ("approve", "reject") for r in row.records)
    ):
        return row
    raise HTTPException(404, "未找到可查看的办公申请")


def detail(request: Request, request_id: int):
    with _workspace(request) as (user, repo), repo.session() as db:
        row = _visible_request(db, repo, request_id, user.id)
        return {"success": True, "data": _view(row, user.id, detail=True)}


def decide(request: Request, request_id: int, action: str, body: dict):
    with _workspace(request) as (user, repo):
        with repo.session() as db:
            _visible_request(db, repo, request_id, user.id)
        if action == "withdraw":
            return service._requests(repo).withdraw_request(request_id, request, {}, None)
        decisions = service._decisions(repo)
        handler = {"approve": decisions.approve_request, "reject": decisions.reject_request}[action]
        return handler(request_id, request, {**body, "approver_name": _name(user)}, None)
