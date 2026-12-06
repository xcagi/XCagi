"""Persist a service bridge reply and capture its receipt inside the caller's transaction."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def record_service_request_response(
    db: Session,
    request_id: int,
    *,
    response: str,
    responded_by: str | None,
    responded_at: datetime,
    status: str,
) -> dict[str, Any] | None:
    from app.db.models.service_request import ServiceRequest

    request = db.query(ServiceRequest).filter(ServiceRequest.id == request_id).first()
    if request is None:
        return None
    request.response = response
    request.responded_by = responded_by
    request.responded_at = responded_at
    request.status = status
    db.flush()
    return request.to_dict()
