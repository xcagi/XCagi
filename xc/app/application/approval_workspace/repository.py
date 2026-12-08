"""Session-scoped approval lookups; no tenant or active-Mod context is cached."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import cast

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.models.approval import ApprovalFlow, ApprovalFlowNode, ApprovalRequest

from .protocols import SessionFactory

OA_TYPES = frozenset({"oa_leave", "oa_travel", "oa_expense", "oa_seal"})


@dataclass(frozen=True)
class ApprovalRepository:
    session: SessionFactory
    office: bool = False

    @contextmanager
    def receipt_session(self, identity: dict[str, int | str]) -> Iterator[Session]:
        """A lost commit acknowledgement must name the original request for readback."""
        try:
            with self.session() as db:
                yield db
        except (OSError, SQLAlchemyError) as exc:
            if not identity:
                raise
            raise HTTPException(
                status_code=503,
                detail={
                    "code": "approval_commit_unconfirmed",
                    "requires_reconciliation": True,
                    "retryable": False,
                    **identity,
                },
            ) from exc

    def request(self, db: Session, request_id: int) -> ApprovalRequest | None:
        from app.infrastructure.tenant_scope import current_tenant_id

        query = db.query(ApprovalRequest).filter(
            ApprovalRequest.id == request_id, self.business_scope(ApprovalRequest)
        )
        tenant_id = current_tenant_id()
        if tenant_id is not None:
            query = query.filter(ApprovalRequest.tenant_id == tenant_id)
        return cast(ApprovalRequest | None, query.first())

    def business_scope(self, model):
        kind = model.business_type
        if self.office:
            return kind.in_(OA_TYPES)
        return general_approval_scope(model)

    def flow(
        self, db: Session, flow_id: int, *, include_deleted: bool = False
    ) -> ApprovalFlow | None:
        query = db.query(ApprovalFlow).filter(
            ApprovalFlow.id == flow_id, self.business_scope(ApprovalFlow)
        )
        if self.office:
            from app.infrastructure.tenant_scope import current_tenant_id

            query = query.filter(ApprovalFlow.flow_key.startswith(f"oa:{current_tenant_id()}:"))
        if not include_deleted:
            query = query.filter(ApprovalFlow.is_deleted == False)
        return cast(ApprovalFlow | None, query.first())


def ordered_nodes(db: Session, flow_id: int) -> list[ApprovalFlowNode]:
    return cast(
        list[ApprovalFlowNode],
        db.query(ApprovalFlowNode)
        .filter(ApprovalFlowNode.flow_id == flow_id, ApprovalFlowNode.is_active == True)
        .order_by(ApprovalFlowNode.node_order.asc())
        .all(),
    )


def workflow_audit_node(db: Session, req: ApprovalRequest) -> ApprovalFlowNode | None:
    return cast(
        ApprovalFlowNode | None,
        db.query(ApprovalFlowNode)
        .filter(ApprovalFlowNode.flow_id == req.flow_id, ApprovalFlowNode.is_active == True)
        .order_by(ApprovalFlowNode.node_order.asc())
        .first(),
    )


def office_reviewer_id(node: ApprovalFlowNode) -> int | None:
    try:
        ids = json.loads(node.approver_ids or "[]")
    except (ValueError, TypeError):
        return None
    if isinstance(ids, list) and len(ids) == 1 and type(ids[0]) is int and ids[0] > 0:
        return ids[0]
    return None


def general_approval_scope(model):
    """Licensed OA records are accessible through their own party-scoped workspace."""
    return model.business_type.is_(None) | model.business_type.not_in(OA_TYPES)
