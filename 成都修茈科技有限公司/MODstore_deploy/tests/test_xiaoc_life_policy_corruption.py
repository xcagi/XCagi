"""Invalid persisted policy remains readable, blocked and explicitly repairable."""

import json
from datetime import timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from modstore_server import xiaoc_life_api as api
from modstore_server import xiaoc_life_store as store
from modstore_server.api.deps import get_current_user
from modstore_server.db.xiaoc_life import XiaoCLifeState
from modstore_server.xiaoc_life_policy import IDENTITY_ID, LifeUpdate

from tests.test_xiaoc_life_state import configure
from tests.test_xiaoc_life_state import database as database

UTC_OVERFLOW = ("0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00")


@pytest.mark.parametrize("expiry", UTC_OVERFLOW)
def test_expiry_outside_utc_years_is_rejected_and_repairable(database, expiry):
    before = configure()
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=7, is_admin=True)
    with TestClient(app) as client:
        body = {
            "expected_revision": before["revision"],
            "policy": {"authorization_expires_at": expiry},
        }
        assert client.put("/life", json=body).status_code == 422
        current = client.get("/life").json()
        for field in ("revision", "budget", "policy"):
            assert current[field] == before[field]
        with database() as session:
            row = session.get(XiaoCLifeState, IDENTITY_ID)
            data = json.loads(row.state_json)
            data["policy"].update(body["policy"])
            row.state_json = json.dumps(data)
            session.commit()
        blocked = client.get("/life").json()
        assert blocked["status"] == "blocked"
        assert blocked["policy"]["authorization_expires_at"] == expiry
        assert any("策略状态无效" in reason for reason in blocked["blockers"])
        assert store.claim_cycle(domain="enterprise", reserve_tokens=100) is None
        blocked = client.get("/life").json()
        assert blocked["budget"] == before["budget"]
        assert not blocked.get("active_cycle")
        valid = store.utcnow() + timedelta(days=1)
        body["expected_revision"] = blocked["revision"]
        body["policy"]["authorization_expires_at"] = valid.astimezone(
            timezone(timedelta(hours=8))
        ).isoformat()
        response = client.put("/life", json=body)
        assert response.status_code == 200
        repaired = response.json()
        assert repaired["revision"] == blocked["revision"] + 1
        assert repaired["policy"]["authorization_expires_at"] == valid.isoformat()
        assert repaired["budget"] == before["budget"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("daily_token_limit", "not-valid"),
        ("daily_token_limit", "1000"),
        ("daily_token_limit", True),
        ("daily_token_limit", None),
        ("daily_cycle_limit", []),
        ("exploration_percent", 101),
        ("authorization_expires_at", "bad"),
    ],
)
def test_persisted_policy_rejected_without_mutation_or_new_cycle(database, field, value):
    configure()
    with database() as session:
        row = session.get(XiaoCLifeState, IDENTITY_ID)
        original = json.loads(row.state_json)
        original["policy"][field] = value
        raw = json.dumps(original)
        row.state_json = raw
        session.commit()
    current = store.read_state()
    assert current["status"] == "blocked"
    assert any("策略状态无效" in x for x in current["blockers"])
    assert current["policy"][field] == value
    with database() as session:
        assert session.get(XiaoCLifeState, IDENTITY_ID).state_json == raw
    assert store.claim_cycle(domain="enterprise", reserve_tokens=100) is None
    with database() as session:
        saved = json.loads(session.get(XiaoCLifeState, IDENTITY_ID).state_json)
    assert saved["policy"] == original["policy"]
    assert saved["budget"] == original["budget"]
    assert not saved.get("active_cycle")


def test_explicit_authorized_policy_repair_still_uses_original_revision(database):
    configure()
    with database() as session:
        row = session.get(XiaoCLifeState, IDENTITY_ID)
        data = json.loads(row.state_json)
        data["policy"]["daily_token_limit"] = "not-valid"
        row.state_json = json.dumps(data)
        session.commit()
    current = store.read_state()
    repaired = store.update_settings(
        LifeUpdate(expected_revision=current["revision"], policy={"daily_token_limit": 1000}),
        actor_user_id=7,
    )
    assert repaired["revision"] == current["revision"] + 1
    assert repaired["policy"]["daily_token_limit"] == 1000
    assert not any("策略状态无效" in x for x in repaired["blockers"])
