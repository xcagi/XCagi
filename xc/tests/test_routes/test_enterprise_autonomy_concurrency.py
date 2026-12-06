from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application.tenant_workspace_prefs import enforce_autonomy_for_actor
from app.db.models.tenant import Tenant
from app.fastapi_routes.workspace_prefs_routes import router
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def test_competing_owner_devices_can_commit_only_one_grant(trusted_actor):
    owner = trusted_actor(tenant_id=97)
    with owner.factory.begin() as db:
        db.add(Tenant(
            id=97, code="owner-grant-race", owner_user_id=owner.user_id,
            plan_id="saas-permanent-standard",
        ))
    app = FastAPI()
    app.include_router(router)
    endpoint = "/api/workspace/intelligence"
    ready = Barrier(2)

    def submit(level):
        with TestClient(app) as client:
            snapshot = client.get(endpoint, headers=owner.headers).json()
            ready.wait(timeout=15)
            return client.put(endpoint, headers=owner.headers, json={
                "expected_owner_id": snapshot["owner_id"],
                "expected_revision": snapshot["revision"],
                "level": level,
            })

    with ThreadPoolExecutor(max_workers=2) as devices:
        responses = list(devices.map(submit, (2, 6)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    winner = next(r.json() for r in responses if r.status_code == 200)
    with TestClient(app) as client:
        saved = client.get(endpoint, headers=owner.headers).json()
    assert saved["revision"] == 1
    assert saved["authorized_autonomy_level"] == saved["effective_autonomy_level"] == winner["level"]
    assert saved["verified_autonomy_level"] is None
    if winner["level"] == 6:
        enforce_autonomy_for_actor(owner.user_id, required_level=6)
    else:
        with pytest.raises(ValueError, match="autonomy_level_not_enabled"):
            enforce_autonomy_for_actor(owner.user_id)
