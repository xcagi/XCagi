"""Desktop and mobile use the same locally authenticated owner and persisted ticket."""

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import session
from app.db.models.service_request import ServiceRequest
from app.fastapi_routes import mobile_api, mobile_api_extensions, service_bridge
from app.infrastructure.auth.dependencies import get_logged_in_user, resolve_session_user


@pytest.mark.asyncio
async def test_desktop_outbox_and_mobile_share_owner_and_paginated_receipt(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'tickets.db'}")
    ServiceRequest.__table__.create(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(session, "SessionLocal", factory)
    monkeypatch.setattr(service_bridge, "_get_or_create_instance_id", lambda: "xcagi-host-test")
    monkeypatch.setattr(service_bridge, "_get_config_value", lambda key, default="": default)
    app = FastAPI()
    app.include_router(service_bridge.router)
    app.include_router(mobile_api_extensions.extension_router, prefix="/api/mobile/v1")
    actor = SimpleNamespace(id=71, tenant_id=5, username="owner", is_active=True, role="user")
    for dependency in (get_logged_in_user, resolve_session_user, mobile_api.get_mobile_user):
        app.dependency_overrides[dependency] = lambda: actor
    mobile = "/api/mobile/v1/service-bridge/requests"
    desktop = "/api/service-bridge"
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            result = await client.post(f"{desktop}/outbox", json={"title": "Customer delivery"})
            assert result.status_code == 200
            row = result.json()["data"]
            assert row["source_instance_id"] == "xcagi-host-test"
            ticket_id = row["id"]
            actor.id = 72
            await client.post(f"{desktop}/outbox", json={"title": "Separate work order"})
            actor.id = 71
            listing = (await client.get(mobile)).json()["data"]
            assert [item["id"] for item in listing["items"]] == [ticket_id]
            assert listing["pagination"]["total"] == 1
            reply = await client.put(
                f"{mobile}/{ticket_id}/respond",
                json={"response": "Confirmed", "status": "resolved"},
            )
            assert reply.status_code == 200 and reply.json()["data"]["responded_by"] == "owner"
            for path in ("requests", "outbox"):
                rows = (await client.get(f"{desktop}/{path}")).json()["data"]
                assert [item["id"] for item in rows] == [ticket_id]
            assert (await client.get(f"{desktop}/requests/{ticket_id}")).json()["data"][
                "response"
            ] == "Confirmed"
            assert (await client.get(f"{desktop}/stats")).json()["data"]["total"] == 1
            actor.tenant_id = 9
            assert (await client.get(mobile)).json()["data"]["pagination"]["total"] == 0
    finally:
        engine.dispose()
