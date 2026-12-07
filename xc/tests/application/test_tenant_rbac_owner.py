"""Tenant RBAC authority and market invitation behavior against the host database."""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application.rbac_app_service import RbacAppService
from app.application.tenant_rbac_app_service import (
    TenantIdentityError,
    accept_verified_tenant_invitation,
    bind_verified_market_identity,
    create_tenant_invitation,
)
from app.db.models.permission import Permission
from app.db.models.tenant import Tenant
from app.db.models.tenant_invitation import TenantInvitation
from app.db.models.user import Session, User
from app.db.session import get_host_db
from app.errors import AppError
from app.fastapi_routes.rbac import router
from app.utils.time import utc_now_naive


def _market_id() -> int:
    return 1_000_000_000 + (uuid4().int % 1_000_000_000)


def _workspace(*, owned: bool = True) -> tuple[int, int, str, str]:
    username = f"owner-{uuid4().hex[:12]}"
    now = utc_now_naive()
    market_id = _market_id()
    sid = uuid4().hex
    with get_host_db() as db:
        owner = User(
            username=username,
            password="unused",
            role="user",
            tier="enterprise",
            market_user_id=market_id if owned else None,
            created_at=now,
        )
        db.add(owner)
        db.flush()
        tenant = Tenant(
            code=username,
            name="Customer",
            is_active=True,
            created_at=now,
            owner_user_id=owner.id if owned else None,
        )
        db.add(tenant)
        db.flush()
        owner.tenant_id = tenant.id
        db.add(
            Session(
                session_id=sid,
                user_id=owner.id,
                tenant_id=tenant.id,
                market_user_id=market_id if owned else None,
                market_is_enterprise=owned,
                account_kind="enterprise",
                expires_at=now + timedelta(days=1),
            )
        )
        return owner.id, tenant.id, username, sid


def _client(sid: str) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app, raise_server_exceptions=False)
    client.cookies.set("session_id", sid)
    return client


def test_legacy_owner_requires_live_market_identity_and_single_founder() -> None:
    owner_id, tenant_id, username, _sid = _workspace(owned=False)
    with get_host_db() as db:
        db.get(Tenant, tenant_id).created_at = db.get(User, owner_id).created_at + timedelta(
            seconds=1
        )
    bind_verified_market_identity(
        user_id=owner_id,
        market_user_id=_market_id(),
        market_username=username,
        market_is_enterprise=False,
        market_is_admin=False,
    )
    with get_host_db() as db:
        assert db.get(Tenant, tenant_id).owner_user_id is None
    market_id = _market_id()
    bind_verified_market_identity(
        user_id=owner_id,
        market_user_id=market_id,
        market_username=username,
        market_is_enterprise=True,
        market_is_admin=False,
    )
    with get_host_db() as db:
        assert db.get(Tenant, tenant_id).owner_user_id == owner_id
        assert db.get(User, owner_id).market_user_id == market_id

    another_id, another_tenant, another_name, _ = _workspace(owned=False)
    with get_host_db() as db:
        db.add(User(username=f"extra-{uuid4().hex}", password="unused", tenant_id=another_tenant))
    bind_verified_market_identity(
        user_id=another_id,
        market_user_id=_market_id(),
        market_username=another_name,
        market_is_enterprise=True,
        market_is_admin=False,
    )
    with get_host_db() as db:
        assert db.get(Tenant, another_tenant).owner_user_id is None


def test_owner_can_manage_tenant_roles_without_platform_privilege_or_cross_tenant_access() -> None:
    owner_id, tenant_id, _username, sid = _workspace()
    other_id, other_tenant, _other_name, _other_sid = _workspace()
    RbacAppService().seed_missing_permissions()
    client = _client(sid)
    assert client.get("/api/rbac/roles").status_code == 200
    assert client.get("/api/rbac/permissions").status_code == 200
    listed_codes = {item["code"] for item in client.get("/api/rbac/permissions").json()["data"]}
    assert "admin.manage_users" not in listed_codes
    assert "tenant.manage_roles" in listed_codes

    with get_host_db() as db:
        if db.query(Permission.id).filter(Permission.code == "elt.read").first() is None:
            db.add(Permission(code="elt.read", name="Read ETL", module="elt"))
    created = client.post(
        "/api/rbac/roles",
        json={
            "name": "Auditor",
            "description": "",
            "permissions": ["elt.read"],
        },
    )
    assert created.status_code == 201
    role_key = created.json()["data"]["key"]
    assert role_key.startswith(f"tenant:{tenant_id}:")
    assert (
        client.post(
            "/api/rbac/roles",
            json={
                "name": "Escalated",
                "permissions": ["admin.manage_users"],
            },
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/rbac/permissions",
            json={
                "code": f"test.{uuid4().hex}",
                "name": "Platform",
            },
        ).status_code
        == 403
    )
    assert client.get(f"/api/rbac/users/{other_id}/permissions").status_code == 404
    assert (
        client.put(f"/api/rbac/users/{other_id}/role", json={"role": role_key}).status_code == 404
    )
    assert [row["id"] for row in client.get("/api/rbac/users").json()["data"]] == [owner_id]

    svc = RbacAppService()
    with pytest.raises(AppError):
        svc.assign_user_role(owner_id, "admin", tenant_id=tenant_id)
    with pytest.raises(AppError):
        svc.assign_user_role(owner_id, f"tenant:{other_tenant}:Auditor", tenant_id=tenant_id)


def test_invitation_binds_only_target_market_identity_once_and_never_moves_other_workspace(
    tmp_path, monkeypatch
) -> None:
    from app.domain.app_pure.audit_log_reader import read_audit_receipt

    audit_path = tmp_path / "tenant-audit.jsonl"
    monkeypatch.setenv("AUDIT_LOG_PATH", str(audit_path))
    owner_id, tenant_id, _owner_name, _sid = _workspace()
    target = f"member-{uuid4().hex[:12]}"
    invite = create_tenant_invitation(
        inviter_user_id=owner_id, tenant_id=tenant_id, target_username=target
    )
    with get_host_db() as db:
        assert (
            db.query(TenantInvitation)
            .filter(TenantInvitation.token_sha256 == invite["code"])
            .first()
            is None
        )
        member = User(username=target, password="unused", role="user", tier="enterprise")
        db.add(member)
        db.flush()
        member_id = member.id
        sid = uuid4().hex
        db.add(
            Session(
                session_id=sid, user_id=member_id, expires_at=utc_now_naive() + timedelta(days=1)
            )
        )
    with pytest.raises(TenantIdentityError):
        accept_verified_tenant_invitation(
            user_id=member_id,
            market_user_id=_market_id(),
            market_username="wrong-account",
            code=invite["code"],
            session_id=sid,
        )
    market_id = _market_id()
    accepted = accept_verified_tenant_invitation(
        user_id=member_id,
        market_user_id=market_id,
        market_username=target,
        code=invite["code"],
        session_id=sid,
    )
    assert accepted["tenant_id"] == tenant_id
    assert _client(_sid).delete(f"/api/rbac/invitations/{invite['invitation_id']}").status_code == 409
    for response, action in ((invite, "tenant_invite_created"), (accepted, "tenant_invite_accepted")):
        assert response["audit_persisted"] is True
        assert read_audit_receipt(int(response["audit_id"]))["action"] == action
    assert invite["code"] not in audit_path.read_text(encoding="utf-8")
    with get_host_db() as db:
        member = db.get(User, member_id)
        assert (member.tenant_id, member.market_user_id, member.role) == (
            tenant_id,
            market_id,
            f"tenant:{tenant_id}:member",
        )
        assert db.query(Session).filter(Session.session_id == sid).first().tenant_id == tenant_id
    assert _client(sid).get("/api/rbac/roles").status_code == 403
    with pytest.raises(TenantIdentityError):
        accept_verified_tenant_invitation(
            user_id=member_id,
            market_user_id=market_id,
            market_username=target,
            code=invite["code"],
            session_id=sid,
        )

    outsider_id, outsider_tenant, outsider_name, outsider_sid = _workspace()
    second = create_tenant_invitation(
        inviter_user_id=owner_id, tenant_id=tenant_id, target_username=outsider_name
    )
    with pytest.raises(TenantIdentityError):
        accept_verified_tenant_invitation(
            user_id=outsider_id,
            market_user_id=_market_id(),
            market_username=outsider_name,
            code=second["code"],
            session_id=outsider_sid,
        )
    with get_host_db() as db:
        assert db.get(User, outsider_id).tenant_id == outsider_tenant
        assert db.get(Tenant, outsider_tenant).owner_user_id == outsider_id


def test_existing_owner_session_loses_budget_authority_when_tenant_is_suspended(tmp_path, monkeypatch):
    from app.fastapi_routes.model_payment import router as payment_router
    from app.infrastructure.billing.tenant_budget import read_budget

    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    owner, tenant, _name, sid = _workspace()
    app = FastAPI()
    app.include_router(payment_router)
    path = "/api/model-payment/usage/budget"
    with TestClient(app) as client:
        client.cookies.set("session_id", sid)
        report_path = "/api/model-payment/usage?scope=tenant&tenant_id=other"
        report = client.get(report_path)
        assert report.status_code == 200, report.text
        assert report.json()["data"]["tenant_id"] == str(tenant)
        approved = client.put(path, json={"expected_revision": 0, "limit_units": 4})
        assert approved.status_code == 200, approved.text
        assert approved.json()["data"]["authorized_by"] == str(owner)
        with get_host_db() as db:
            db.get(Tenant, tenant).is_active = False
        assert client.get(path).status_code == 403
        assert client.get(report_path).status_code == 403
        assert client.put(path, json={"expected_revision": 1, "limit_units": 10}).status_code == 403
        assert read_budget(str(tenant))["limit_units"] == 4


def test_owner_revocation_is_private_idempotent_and_blocks_redemption(tmp_path, monkeypatch):
    from app.domain.app_pure.audit_log_reader import read_audit_receipt

    audit_path = tmp_path / "revoked.jsonl"
    monkeypatch.setenv("AUDIT_LOG_PATH", str(audit_path))
    owner_id, tenant_id, _, owner_sid = _workspace()
    _, _, _, other_sid = _workspace()
    target = "member-" + uuid4().hex
    member_sid = uuid4().hex
    with get_host_db() as db:
        member = User(username=target, password="unused", role="user", tier="enterprise")
        db.add(member)
        db.flush()
        member_id = member.id
        db.add(
            Session(
                session_id=member_sid,
                user_id=member_id,
                expires_at=utc_now_naive() + timedelta(days=1),
            )
        )

    RbacAppService().seed_missing_permissions()
    owner = _client(owner_sid)
    issued = owner.post("/api/rbac/invitations", json={"target_username": target})
    assert issued.status_code == 201, issued.text
    assert issued.headers["cache-control"] == "no-store"
    record = issued.json()["data"]
    invite_id, code = record["invitation_id"], record["code"]
    url = f"/api/rbac/invitations/{invite_id}"
    other = _client(other_sid)
    assert other.delete(url).status_code == 404
    assert other.delete("/api/rbac/invitations/2147483647").status_code == 404
    assert _client(member_sid).delete(url).status_code == 403
    assert _client("no-session").delete(url).status_code in (401, 403)
    with get_host_db() as db:
        assert db.get(TenantInvitation, invite_id).revoked_at is None

    response = owner.delete(url)
    assert response.status_code == 200, response.text
    revoked = response.json()["data"]
    assert code not in response.text and target not in response.text
    assert revoked["invitation_id"] == invite_id and revoked["audit_persisted"]
    assert read_audit_receipt(int(revoked["audit_id"]))["action"] == "tenant_invite_revoked"
    repeated = owner.delete(url)
    assert repeated.status_code == 200
    assert repeated.json()["data"]["revoked_at"] == revoked["revoked_at"]
    audit = audit_path.read_text(encoding="utf-8")
    assert audit.count("tenant_invite_revoked") == 1 and code not in audit and target not in audit
    with pytest.raises(TenantIdentityError):
        accept_verified_tenant_invitation(
            user_id=member_id,
            market_user_id=_market_id(),
            market_username=target,
            code=code,
            session_id=member_sid,
        )
    with get_host_db() as db:
        row = db.get(TenantInvitation, invite_id)
        assert row.revoked_at is not None and row.expires_at == row.revoked_at
        assert row.accepted_at is None and db.get(User, member_id).tenant_id is None
        assert db.get(Tenant, tenant_id).owner_user_id == owner_id

    fresh = owner.post("/api/rbac/invitations", json={"target_username": target}).json()["data"]
    with get_host_db() as db:
        db.get(TenantInvitation, fresh["invitation_id"]).expires_at = utc_now_naive() - timedelta(
            seconds=1
        )
    assert owner.delete(f"/api/rbac/invitations/{fresh['invitation_id']}").status_code == 409
    with pytest.raises(TenantIdentityError):
        accept_verified_tenant_invitation(
            user_id=member_id,
            market_user_id=_market_id(),
            market_username=target,
            code=fresh["code"],
            session_id=member_sid,
        )


def test_revocation_schema_upgrades_existing_invitations_without_expiring_them(tmp_path):
    from pathlib import Path

    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory

    scripts = ScriptDirectory(str(Path(__file__).resolve().parents[2] / "alembic"))
    migration = scripts.get_revision("2026_12_07_invitation_revoke").module
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'old-host.db'}")
    with engine.begin() as db:
        db.exec_driver_sql(
            "CREATE TABLE tenant_invitations (id INTEGER PRIMARY KEY, token_sha256 VARCHAR(64), expires_at TIMESTAMP)"
        )
        db.exec_driver_sql("INSERT INTO tenant_invitations VALUES (1, 'retained', '2040-01-01')")
        with Operations.context(MigrationContext.configure(db)):
            migration.upgrade()
            migration.upgrade()
        row = db.exec_driver_sql(
            "SELECT id, token_sha256, expires_at, revoked_at FROM tenant_invitations"
        ).one()
        assert row == (1, "retained", "2040-01-01", None)
    with engine.begin() as db:
        db.exec_driver_sql("DROP TABLE tenant_invitations")
        with Operations.context(MigrationContext.configure(db)):
            migration.upgrade()
        assert {"revoked_at", "token_sha256", "tenant_id"} <= {
            c["name"] for c in sa.inspect(db).get_columns("tenant_invitations")
        }
    engine.dispose()


def test_concurrent_redemption_and_owner_revocation_have_one_winner(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.application.tenant_rbac_app_service import revoke_tenant_invitation

    monkeypatch.setenv("AUDIT_LOG_PATH", str(tmp_path / "race.jsonl"))
    owner_id, tenant_id, _, _ = _workspace()
    target = "pending-" + uuid4().hex
    sid = uuid4().hex
    with get_host_db() as db:
        member = User(username=target, password="unused", role="user", tier="enterprise")
        db.add(member)
        db.flush()
        member_id = member.id
        db.add(
            Session(
                session_id=sid, user_id=member_id, expires_at=utc_now_naive() + timedelta(days=1)
            )
        )
    invite = create_tenant_invitation(
        inviter_user_id=owner_id, tenant_id=tenant_id, target_username=target
    )
    market_id = _market_id()
    ready = Barrier(2)

    def run(action):
        ready.wait(timeout=10)
        try:
            if action == "redeem":
                accept_verified_tenant_invitation(
                    user_id=member_id,
                    market_user_id=market_id,
                    market_username=target,
                    code=invite["code"],
                    session_id=sid,
                )
            else:
                revoke_tenant_invitation(
                    inviter_user_id=owner_id,
                    tenant_id=tenant_id,
                    invitation_id=invite["invitation_id"],
                )
            return action
        except TenantIdentityError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        winners = [result for result in pool.map(run, ["redeem", "revoke"]) if result]
    assert len(winners) == 1
    with get_host_db() as db:
        row = db.get(TenantInvitation, invite["invitation_id"])
        was_redeemed = winners == ["redeem"]
        assert (row.accepted_at is not None) == was_redeemed
        assert (row.revoked_at is not None) != was_redeemed
        assert db.get(User, member_id).tenant_id == (tenant_id if was_redeemed else None)
