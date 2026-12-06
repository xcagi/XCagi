from __future__ import annotations

import json
import logging
import os
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Optional, cast

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.application.customer_service.service_request_response import (
    owner_fields,
    record_service_request_response,
    service_request_page,
    ticket_owner,
    visible_ticket,
)
from app.db.session import get_db
from app.infrastructure.auth.dependencies import (
    get_logged_in_user,
    resolve_session_user,
    session_id_from_request,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS
from app.utils.path_io.path_utils import get_data_dir

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/service-bridge", tags=["service-bridge"])


@dataclass(frozen=True)
class _TicketReader:
    username: str
    owner: tuple[int, int | None] | None


def _reader(request: Request, actor: Annotated[Any, Depends(get_logged_in_user)]) -> _TicketReader:
    from app.infrastructure.auth.mobile_session import ADMIN_ROLES, current_mobile_admin

    owner = ticket_owner(actor)
    if owner is None:
        raise HTTPException(status_code=403, detail="工单需要具名账号")
    username = str(getattr(actor, "username", "") or f"user:{owner[0]}")
    if (
        str(getattr(actor, "role", "")).lower() in ADMIN_ROLES
        and current_mobile_admin(owner[0], session_id_from_request(request)) is not None
    ):
        return _TicketReader(username, None)
    return _TicketReader(username, owner)


def _optional_reader(
    request: Request, actor: Annotated[Any, Depends(resolve_session_user)]
) -> _TicketReader | None:
    return _reader(request, actor) if actor is not None else None


WebReader = Annotated[_TicketReader | None, Depends(_reader)]


def _get_or_create_instance_id() -> str:
    try:
        instance_id_file = os.path.join(get_data_dir(), ".service_bridge_instance_id")
        os.makedirs(os.path.dirname(instance_id_file), exist_ok=True)
        if os.path.exists(instance_id_file):
            with open(instance_id_file, encoding="utf-8") as f:
                cached = f.read().strip()
                if cached:
                    return cached
        instance_id = f"xcagi-host-{uuid.uuid4().hex[:8]}"
        with open(instance_id_file, "w", encoding="utf-8") as f:
            f.write(instance_id)
        return instance_id
    except RECOVERABLE_ERRORS:
        return f"xcagi-host-{uuid.uuid4().hex[:8]}"


def _get_instance_name() -> str:
    return os.environ.get("SERVICE_BRIDGE_INSTANCE_NAME", "XCAGI 宿主")


def _get_config_value(key: str, default: str = "") -> str:
    with get_db() as db:
        from app.db.models.service_request import ServiceBridgeConfig

        cfg = db.query(ServiceBridgeConfig).filter(ServiceBridgeConfig.config_key == key).first()
        if cfg:
            return cast("str", cfg.config_value)
    env_key = f"SERVICE_BRIDGE_{key.upper()}"
    return os.environ.get(env_key, default)


def _set_config_value(key: str, value: str, description: str = "") -> None:
    with get_db() as db:
        from app.db.models.service_request import ServiceBridgeConfig

        cfg = db.query(ServiceBridgeConfig).filter(ServiceBridgeConfig.config_key == key).first()
        if cfg:
            cfg.config_value = value
            if description:
                cfg.description = description
        else:
            cfg = ServiceBridgeConfig(config_key=key, config_value=value, description=description)
            db.add(cfg)


class ServiceRequestCreate(BaseModel):
    source_instance_id: str = Field(..., max_length=128)
    source_instance_name: str = Field(..., max_length=128)
    request_type: str = Field(default="general", max_length=64)
    title: str = Field(..., max_length=256)
    description: Optional[str] = None
    priority: str = Field(default="normal", max_length=16)
    extra_data: Optional[str] = None


class ServiceRequestRespond(BaseModel):
    response: str
    responded_by: Optional[str] = None
    status: str = Field(default="resolved", max_length=32)


class InstanceRegister(BaseModel):
    instance_id: str = Field(..., max_length=128)
    instance_name: str = Field(..., max_length=128)
    instance_url: Optional[str] = None
    description: Optional[str] = None


class OutboxCreate(BaseModel):
    request_type: str = Field(default="general", max_length=64)
    title: str = Field(..., max_length=256)
    description: Optional[str] = None
    priority: str = Field(default="normal", max_length=16)
    extra_data: Optional[str] = None


class BridgeConfigUpdate(BaseModel):
    main_server_url: Optional[str] = None
    instance_name: Optional[str] = None


@router.get("/config")
async def get_config():
    instance_id = _get_or_create_instance_id()
    instance_name = _get_instance_name()
    main_server_url = _get_config_value("main_server_url", "")
    return {
        "success": True,
        "data": {
            "instance_id": instance_id,
            "instance_name": instance_name,
            "main_server_url": main_server_url,
        },
    }


@router.put("/config")
async def update_config(body: BridgeConfigUpdate):
    if body.main_server_url is not None:
        _set_config_value("main_server_url", body.main_server_url, "主软件服务器地址")
    if body.instance_name is not None:
        _set_config_value("instance_name", body.instance_name, "本实例名称")
    return {"success": True, "message": "配置已更新"}


@router.post("/requests")
async def receive_request(
    body: ServiceRequestCreate, actor: Annotated[Any, Depends(resolve_session_user)] = None
):
    with get_db() as db:
        from app.db.models.service_request import (
            ServiceRequest,
            ServiceRequestPriority,
            ServiceRequestStatus,
        )

        valid_priorities = [p.value for p in ServiceRequestPriority]
        if body.priority not in valid_priorities:
            raise HTTPException(
                status_code=400, detail=f"Invalid priority. Must be one of: {valid_priorities}"
            )

        ownership = owner_fields(actor)
        if body.source_instance_id.startswith("mobile:") and (
            not ownership or body.source_instance_id != f"mobile:{ownership['owner_user_id']}"
        ):
            raise HTTPException(status_code=403, detail="移动来源须与当前账号一致")
        req = ServiceRequest(
            **ownership,
            source_instance_id=body.source_instance_id,
            source_instance_name=body.source_instance_name,
            request_type=body.request_type,
            title=body.title,
            description=body.description,
            priority=body.priority,
            status=ServiceRequestStatus.PENDING.value,
            extra_data=body.extra_data,
        )
        db.add(req)
        db.flush()
        result = req.to_dict()
    logger.info("Received service request from %s: %s", body.source_instance_name, body.title)
    return {"success": True, "data": result}


@router.get("/requests")
async def list_requests(
    status: Optional[str] = None,
    source_instance_id: Optional[str] = None,
    request_type: Optional[str] = None,
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, ge=1, le=100),
    reader: WebReader = None,
):
    with get_db() as db:
        items, total = service_request_page(
            db,
            status=status,
            source_instance_id=source_instance_id,
            request_type=request_type,
            page=page,
            per_page=per_page,
            owner=reader.owner if reader else None,
        )
        return {
            "success": True,
            "data": items,
            "total": total,
            "page": page,
            "per_page": per_page,
        }


@router.get("/requests/{request_id}")
async def get_request(
    request_id: int, reader: Annotated[_TicketReader | None, Depends(_optional_reader)] = None
):
    with get_db() as db:
        from app.db.models.service_request import ServiceRequest

        conditions = [ServiceRequest.id == request_id]
        if reader is None:
            # Other bridge instances poll their forwarded, unowned records.
            # Account-owned rows and historical mobile sources require a session.
            conditions.extend(
                (
                    ServiceRequest.owner_user_id.is_(None),
                    ~ServiceRequest.source_instance_id.startswith("mobile:"),
                )
            )
        elif reader.owner is not None:
            conditions.append(visible_ticket(reader.owner))
        req = db.query(ServiceRequest).filter(*conditions).first()
        if not req:
            raise HTTPException(status_code=404, detail="Request not found")
        return {"success": True, "data": req.to_dict()}


@router.put("/requests/{request_id}/respond")
async def respond_request(request_id: int, body: ServiceRequestRespond, reader: WebReader = None):
    from app.db.models.service_request import ServiceRequestStatus

    valid_statuses = [
        ServiceRequestStatus.PROCESSING.value,
        ServiceRequestStatus.RESOLVED.value,
        ServiceRequestStatus.CLOSED.value,
    ]
    if body.status not in valid_statuses:
        raise HTTPException(
            status_code=400, detail=f"Invalid status. Must be one of: {valid_statuses}"
        )

    with get_db() as db:
        result = record_service_request_response(
            db,
            request_id,
            response=body.response,
            responded_by=reader.username if reader else body.responded_by,
            owner=reader.owner if reader else None,
            responded_at=datetime.now(UTC),
            status=body.status,
        )
        if result is None:
            raise HTTPException(status_code=404, detail="Request not found")
    logger.info(
        "Responded to service request %d from %s", request_id, result["source_instance_name"]
    )
    return {"success": True, "data": result}


@router.get("/instances")
async def list_instances(reader: WebReader = None):
    with get_db() as db:
        from sqlalchemy import func

        from app.db.models.service_request import ServiceRequest, ServiceRequestStatus

        query = db.query(
            ServiceRequest.source_instance_id,
            ServiceRequest.source_instance_name,
            func.count(ServiceRequest.id).label("total_requests"),
            func.count()
            .filter(ServiceRequest.status == ServiceRequestStatus.PENDING.value)
            .label("pending_count"),
        )
        if reader and reader.owner is not None:
            query = query.filter(visible_ticket(reader.owner))
        rows = query.group_by(
            ServiceRequest.source_instance_id, ServiceRequest.source_instance_name
        ).all()
        return {
            "success": True,
            "data": [
                {
                    "instance_id": r.source_instance_id,
                    "instance_name": r.source_instance_name,
                    "total_requests": r.total_requests,
                    "pending_count": int(r.pending_count or 0),
                }
                for r in rows
            ],
        }


@router.get("/stats")
async def get_stats(reader: WebReader = None):
    with get_db() as db:
        from sqlalchemy import func

        from app.db.models.service_request import ServiceRequest

        counts = db.query(func.count(ServiceRequest.id))
        if reader and reader.owner is not None:
            counts = counts.filter(visible_ticket(reader.owner))
        total = counts.scalar() or 0
        pending = counts.filter(ServiceRequest.status == "pending").scalar() or 0
        processing = counts.filter(ServiceRequest.status == "processing").scalar() or 0
        resolved = counts.filter(ServiceRequest.status == "resolved").scalar() or 0
        return {
            "success": True,
            "data": {
                "total": total,
                "pending": pending,
                "processing": processing,
                "resolved": resolved,
            },
        }


@router.post("/outbox")
async def send_outbox(
    body: OutboxCreate, actor: Annotated[Any, Depends(resolve_session_user)] = None
):
    """子实例/离线端：本地落库并转发到 main_server_url（默认同机则直写当前库）。"""
    instance_id = _get_or_create_instance_id()
    instance_name = _get_config_value("instance_name", _get_instance_name())
    main_server_url = (_get_config_value("main_server_url", "") or "").strip().rstrip("/")

    from app.db.models.service_request import ServiceRequest, ServiceRequestPriority

    valid_priorities = [p.value for p in ServiceRequestPriority]
    if body.priority not in valid_priorities:
        raise HTTPException(
            status_code=400, detail=f"Invalid priority. Must be one of: {valid_priorities}"
        )

    payload = {
        "source_instance_id": instance_id,
        "source_instance_name": instance_name,
        "request_type": body.request_type,
        "title": body.title,
        "description": body.description,
        "priority": body.priority,
        "extra_data": body.extra_data,
    }

    # Ownership is local to this host; never forward local account IDs to another host.
    ownership = owner_fields(actor)
    if not main_server_url:
        with get_db() as db:
            req = ServiceRequest(**payload, **ownership, status="pending")
            db.add(req)
            db.flush()
            result = req.to_dict()
        return {"success": True, "data": result}

    local_req = ServiceRequest(**payload, **ownership, status="pending")
    with get_db() as db:
        db.add(local_req)
        db.flush()
        local_id = local_req.id

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(f"{main_server_url}/api/service-bridge/requests", json=payload)
            resp.raise_for_status()
            remote_data = resp.json().get("data", {})

        with get_db() as db:
            req = db.query(ServiceRequest).filter(ServiceRequest.id == local_id).first()
            if req:
                req.extra_data = json.dumps({"remote_id": remote_data.get("id"), "synced": True})
                db.flush()
                result = req.to_dict()
        return {"success": True, "data": result, "remote_id": remote_data.get("id")}
    except httpx.ConnectError:
        with get_db() as db:
            req = db.query(ServiceRequest).filter(ServiceRequest.id == local_id).first()
            if req:
                req.extra_data = json.dumps({"synced": False, "error": "connection_failed"})
                db.flush()
                result = req.to_dict()
        return {"success": False, "data": result, "error": "无法连接到主服务器"}
    except RECOVERABLE_ERRORS as exc:
        logger.exception("outbox forward failed")
        raise HTTPException(status_code=502, detail="转发到主服务器失败，请稍后重试") from exc


@router.get("/outbox")
async def list_outbox(reader: WebReader = None):
    instance_id = _get_or_create_instance_id()
    with get_db() as db:
        from app.db.models.service_request import ServiceRequest

        query = db.query(ServiceRequest).filter(ServiceRequest.source_instance_id == instance_id)
        if reader and reader.owner is not None:
            query = query.filter(visible_ticket(reader.owner))
        items = query.order_by(ServiceRequest.created_at.desc()).all()
        return {"success": True, "data": [item.to_dict() for item in items]}


@router.post("/outbox/sync")
async def sync_outbox(reader: WebReader = None):
    instance_id = _get_or_create_instance_id()
    main_server_url = (_get_config_value("main_server_url", "") or "").strip().rstrip("/")
    if not main_server_url:
        return {"success": True, "synced_count": 0}

    synced_count = 0
    with get_db() as db:
        from app.db.models.service_request import ServiceRequest

        query = db.query(ServiceRequest).filter(ServiceRequest.source_instance_id == instance_id)
        if reader and reader.owner is not None:
            query = query.filter(visible_ticket(reader.owner))
        for req in query.all():
            extra = {}
            try:
                extra = json.loads(req.extra_data) if req.extra_data else {}
            except RECOVERABLE_ERRORS:
                pass
            remote_id = extra.get("remote_id")
            if not remote_id:
                continue
            try:
                async with httpx.AsyncClient(timeout=10.0) as client:
                    resp = await client.get(
                        f"{main_server_url}/api/service-bridge/requests/{remote_id}"
                    )
                    if resp.status_code == 200:
                        remote_data = resp.json().get("data", {})
                        if remote_data.get("response"):
                            req.response = remote_data["response"]
                            req.responded_by = remote_data.get("responded_by")
                            req.status = remote_data.get("status", req.status)
                            synced_count += 1
            except RECOVERABLE_ERRORS:
                pass
        db.flush()
    return {"success": True, "synced_count": synced_count}


@router.get("/ping-main")
async def ping_main_server():
    main_server_url = (_get_config_value("main_server_url", "") or "").strip().rstrip("/")
    if not main_server_url:
        return {"success": True, "connected": True, "main_server": "(本机直写)"}
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{main_server_url}/api/ping")
            resp.raise_for_status()
            return {"success": True, "connected": True, "main_server": main_server_url}
    except RECOVERABLE_ERRORS:
        logger.exception("main server connectivity check failed")
        return {
            "success": False,
            "connected": False,
            "main_server": main_server_url,
            "error": "unavailable",
        }
