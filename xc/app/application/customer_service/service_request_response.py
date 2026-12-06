"""Persist a service bridge reply and capture its receipt inside the caller's transaction."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def ticket_owner(actor: object) -> tuple[int, int | None] | None:
    uid = getattr(actor, "id", None)
    tenant = getattr(actor, "tenant_id", None)
    if type(uid) is not int or uid <= 0 or getattr(actor, "is_active", True) is False:
        return None
    if tenant is not None and (type(tenant) is not int or tenant <= 0):
        return None
    return uid, tenant


def owner_fields(actor: object) -> dict[str, int | None]:
    owner = ticket_owner(actor)
    return {"owner_user_id": owner[0], "owner_tenant_id": owner[1]} if owner else {}


def visible_ticket(owner: tuple[int, int | None]):
    from sqlalchemy import and_, or_

    from app.db.models.service_request import ServiceRequest

    uid, tenant = owner
    return or_(
        and_(ServiceRequest.owner_user_id == uid, ServiceRequest.owner_tenant_id == tenant),
        # Old mobile tickets already carry the server's account-specific source.
        # An unassigned historical desktop instance ID cannot identify a member.
        and_(
            ServiceRequest.owner_user_id.is_(None),
            ServiceRequest.source_instance_id == f"mobile:{uid}",
        ),
    )


def service_request_page(
    db: Session,
    *,
    status: str | None,
    source_instance_id: str | None,
    request_type: str | None,
    page: int,
    per_page: int,
    owner: tuple[int, int | None] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    from app.db.models.service_request import ServiceRequest

    query = db.query(ServiceRequest)
    if owner is not None:
        query = query.filter(visible_ticket(owner))
    if status:
        query = query.filter(ServiceRequest.status == status)
    if source_instance_id:
        query = query.filter(ServiceRequest.source_instance_id == source_instance_id)
    if request_type:
        query = query.filter(ServiceRequest.request_type == request_type)
    total = query.count()
    rows = (
        query.order_by(ServiceRequest.created_at.desc(), ServiceRequest.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
        .all()
    )
    return [row.to_dict() for row in rows], total


def record_service_request_response(
    db: Session,
    request_id: int,
    *,
    response: str,
    responded_by: str | None,
    responded_at: datetime,
    status: str,
    owner: tuple[int, int | None] | None = None,
) -> dict[str, Any] | None:
    from app.db.models.service_request import ServiceRequest

    conditions = [ServiceRequest.id == request_id]
    if owner is not None:
        conditions.append(visible_ticket(owner))
    request = db.query(ServiceRequest).filter(*conditions).first()
    if request is None:
        return None
    request.response = response
    request.responded_by = responded_by
    request.responded_at = responded_at
    request.status = status
    db.flush()
    return request.to_dict()
