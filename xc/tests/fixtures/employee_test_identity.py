"""Seed the real signed employee-test identity in an isolated database."""

from datetime import timedelta

import pytest
from sqlalchemy.orm import sessionmaker

from app.db.db_base import Base
from app.db.models.permission import Permission, Role
from app.db.models.user import Session as UserSession
from app.db.models.user import User
from app.utils.time import utc_now_naive


def seed_employee_identity(engine, *, session_id: str, username: str):
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory.begin() as db:
        role = Role(name="admin")
        role.permissions.append(Permission(code="customer.view", name="查看客户"))
        db.add_all(
            [
                role,
                User(
                    id=11,
                    username=username,
                    password="unused",
                    tenant_id=11,
                    role="admin",
                    tier="enterprise",
                ),
            ]
        )
        db.flush()
        db.add(
            UserSession(
                session_id=session_id, user_id=11, expires_at=utc_now_naive() + timedelta(hours=1)
            )
        )
    return factory


@pytest.fixture
def admin_employee_client(trusted_actor, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.fastapi_routes import im_routes

    actor = trusted_actor(user_id=1, tenant_id=7, role="admin", tier="admin")
    with actor.factory.begin() as db:
        session = db.get(UserSession, actor.session_row_id)
        session.account_kind = "admin"
        session.market_is_admin = True

    monkeypatch.setattr(im_routes, "HostSessionLocal", actor.factory)
    app = FastAPI()
    app.include_router(im_routes.router)
    with TestClient(app, headers=actor.headers, raise_server_exceptions=False) as client:
        yield client


def assert_admin_employee_call(service, message, **expected_context):
    service.invoke.assert_called_once()
    args, kwargs = service.invoke.call_args
    assert args == ()
    assert set(kwargs) == {"user_id", "message", "context"}
    assert kwargs["user_id"] == 1
    assert kwargs["message"] == message
    context = kwargs["context"]
    assert context["actor_id"] == context["user_id"] == "1"
    assert context["tenant_id"] == "7"
    assert context["_actor_authorization"]["user_id"] == "1"
    for key, value in expected_context.items():
        assert context[key] == value
