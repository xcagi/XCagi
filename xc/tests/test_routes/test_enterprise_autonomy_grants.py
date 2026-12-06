"""End-to-end enterprise owner decisions across the host API and runtime."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.application import tenant_workspace_prefs as prefs
from app.db.models import Tenant, UserPreference, UserSession
from app.fastapi_routes.domains.agent.route_support import request_runtime_context
from app.fastapi_routes.workspace_prefs_routes import router
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def test_legacy_selection_owner_grant_downgrade_and_revocation(trusted_actor, monkeypatch):
    owner = trusted_actor(tenant_id=37)
    member = trusted_actor(tenant_id=37)
    with owner.factory.begin() as db:
        db.add(Tenant(id=37, code="grant-history", owner_user_id=owner.user_id,
                      plan_id="saas-permanent-standard"))
    scope = "tenant:37"
    prefs.patch_workspace_prefs(scope, {prefs.ENTERPRISE_LEVEL_KEY: 6})
    app = FastAPI()
    app.include_router(router)
    endpoint = "/api/workspace/intelligence"
    with TestClient(app) as client:
        def save(level, revision, actor=owner):
            return client.put(endpoint, headers=actor.headers, json={
                "level": level, "expected_owner_id": scope, "expected_revision": revision,
            })

        # The ordinary preference and intelligence endpoints never accept claimed authority.
        spoofed = {
            "authorized_autonomy_level": 6, "effective_autonomy_level": 6,
            "verified_autonomy_level": 6, "actor_id": owner.user_id,
        }
        response = client.patch("/api/workspace/prefs", headers=member.headers, json=spoofed)
        assert response.status_code == 200
        assert not spoofed.keys() & response.json()["data"].keys()
        legacy = client.get(endpoint, headers=owner.headers).json()
        assert legacy["level"] == 6 and legacy["effective_autonomy_level"] is None
        assert legacy["autonomy_block_reason"] == "enterprise_authorization_required"
        assert save(6, legacy["revision"], member).status_code == 403
        with pytest.raises(ValueError, match="enterprise_authorization_required"):
            prefs.enforce_autonomy_for_actor(member.user_id)

        first = save(6, legacy["revision"])
        assert first.status_code == 200, first.text
        assert first.json()["authorized_autonomy_level"] == first.json()["effective_autonomy_level"] == 6
        assert first.json()["verified_autonomy_level"] is None
        # Bind the member request after the shared company and its session exist.
        member_context = request_runtime_context(member.request)
        assert prefs.workspace_execution_level(member_context) == 6
        prefs.enforce_autonomy_for_actor(member.user_id, required_level=6)
        assert save(2, legacy["revision"]).status_code == 409

        # Evidence can describe a higher independent rating, but cannot expand an owner grant.
        monkeypatch.setattr(prefs, "_host_verified_autonomy_level", lambda _identity: 6)
        lower = save(2, first.json()["revision"])
        assert lower.status_code == 200, lower.text
        assert lower.json()["verified_autonomy_level"] == 6
        assert lower.json()["effective_autonomy_level"] == 2
        assert prefs.workspace_execution_level(member_context) == 2
        with pytest.raises(ValueError, match="autonomy_level_not_enabled"):
            prefs.enforce_autonomy_for_actor(member.user_id)
        revoked = save(None, lower.json()["revision"])
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["effective_autonomy_level"] is None
        assert revoked.json()["level"] is None
        assert client.put(endpoint, headers=owner.headers, json={
            "expected_owner_id": scope, "expected_revision": revoked.json()["revision"],
        }).status_code == 422

        # Even an old internal preferences writer cannot resurrect a revoked grant.
        prefs.patch_workspace_prefs(scope, {prefs.ENTERPRISE_LEVEL_KEY: 6})
        again = client.get(endpoint, headers=member.headers).json()
        assert again["effective_autonomy_level"] is None
        assert again["authorized_autonomy_level"] is None
        assert prefs.workspace_execution_level(member_context) == 1
        with pytest.raises(ValueError, match="enterprise_authorization_required"):
            prefs.enforce_autonomy_for_actor(member.user_id)
    with owner.factory() as db:
        audit = [json.loads(value) for value in db.scalars(
            select(UserPreference.preference_value)
            .where(UserPreference.user_id == "identity:autonomy:tenant:37")
            .order_by(UserPreference.id)
        )]
    assert [(row["previous_level"], row["level"]) for row in audit] == [(None, 6), (6, 2), (2, None)]
    assert all(row["actor_id"] == owner.user_id and row["tenant_id"] == 37
               and row["life_id"] == legacy["life_identity"]["life_id"]
               and row["granted_at"] for row in audit)


@pytest.mark.parametrize("change", ["impersonation", "expired_license"])
def test_grant_rechecks_session_and_license_inside_the_write(trusted_actor, monkeypatch, change):
    from app.fastapi_routes import workspace_prefs_routes as routes

    owner = trusted_actor(tenant_id=48)
    with owner.factory.begin() as db:
        db.add(Tenant(id=48, code="grant-race", owner_user_id=owner.user_id,
                      plan_id="saas-permanent-standard"))
    app = FastAPI()
    app.include_router(router)
    original_patch = routes.patch_workspace_prefs
    endpoint = "/api/workspace/intelligence"
    with TestClient(app) as client:
        snapshot = client.get(endpoint, headers=owner.headers).json()

        def change_before_commit(*args, **kwargs):
            with owner.factory.begin() as db:
                if change == "impersonation":
                    db.get(UserSession, owner.session_row_id).impersonating_market_user_id = 999
                else:
                    db.get(Tenant, 48).plan_id = None
            return original_patch(*args, **kwargs)

        monkeypatch.setattr(routes, "patch_workspace_prefs", change_before_commit)
        failed = client.put(endpoint, headers=owner.headers, json={
            "level": 6, "expected_owner_id": "tenant:48", "expected_revision": snapshot["revision"],
        })
        assert failed.status_code == 403
        after = client.get(endpoint, headers=owner.headers)
        assert after.status_code == 200, after.text
        assert after.json()["revision"] == snapshot["revision"]
        assert after.json()["authorized_autonomy_level"] is None
        if change == "impersonation":
            assert after.json()["editable"] is False
