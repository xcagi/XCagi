"""Persist a service bridge reply and capture its receipt inside the caller's transaction."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def service_request_page(
    db: Session,
    *,
    status: str | None,
    source_instance_id: str | None,
    request_type: str | None,
    page: int,
    per_page: int,
) -> tuple[list[dict[str, Any]], int]:
    from app.db.models.service_request import ServiceRequest

    query = db.query(ServiceRequest)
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
    source_instance_id: str | None = None,
) -> dict[str, Any] | None:
    from app.db.models.service_request import ServiceRequest

    conditions = [ServiceRequest.id == request_id]
    if source_instance_id is not None:
        conditions.append(ServiceRequest.source_instance_id == source_instance_id)
    request = db.query(ServiceRequest).filter(*conditions).first()
    if request is None:
        return None
    request.response = response
    request.responded_by = responded_by
    request.responded_at = responded_at
    request.status = status
    db.flush()
    return request.to_dict()
