"""Explicit administrator grants never turn absent budgets into implicit authority."""

import json
from datetime import timedelta

import pytest
from pydantic import ValidationError

from modstore_server import xiaoc_life_store as store
from modstore_server.db.xiaoc_life import XiaoCLifeState
from modstore_server.xiaoc_life_policy import (
    IDENTITY_ID,
    LifePolicy,
    LifePolicyError,
    LifeUpdate,
    authorized_deadline,
    parse_time,
)
from tests.test_xiaoc_life_state import configure
from tests.test_xiaoc_life_state import database as database
from tests.test_xiaoc_life_state import finish


def grant():
    return configure(
        daily_token_limit=0,
        daily_token_unlimited=True,
        authorization_expires_at=None,
        authorization_indefinite=True,
    )


def mutate(database, update):
    with database() as session:
        row = session.get(XiaoCLifeState, IDENTITY_ID)
        data = json.loads(row.state_json)
        update(data)
        row.state_json = json.dumps(data)
        session.commit()


def test_explicit_unlimited_grant_keeps_consumption_and_finite_execution_lease(database):
    state = grant()
    mutate(database, lambda d: d["budget"].update(used_tokens=2_000_000))
    now = store.utcnow()
    claim = store.claim_cycle(domain="enterprise", reserve_tokens=200)
    assert claim and claim["reserved_tokens"] == 200
    assert now < parse_time(claim["deadline"]) <= now + timedelta(seconds=301)
    finish(claim, actual_tokens=100)
    state = store.read_state()
    assert state["budget"]["used_tokens"] == 2_000_100
    assert state["budget"]["reserved_tokens"] == 0
    event = next(row for row in state["events"] if row["kind"] == "policy")
    assert event["details"]["budget_authorization"] == {
        "daily_token_limit": 0,
        "daily_token_unlimited": True,
        "authorization_expires_at": None,
        "authorization_indefinite": True,
    }


@pytest.mark.parametrize("barrier", ["paused", "stopped", "unknown_usage", "cycles"])
def test_unlimited_tokens_preserve_existing_stop_and_cycle_gates(database, barrier):
    grant()

    def block(data):
        if barrier == "cycles":
            data["budget"]["cycles"] = data["policy"]["daily_cycle_limit"]
        else:
            data[barrier] = True

    mutate(database, block)
    assert store.claim_cycle(domain="enterprise", reserve_tokens=100) is None
    assert not store.read_state().get("active_cycle")


def test_missing_modes_remain_unauthorized_and_explicit_grant_can_be_revoked(database):
    state = configure(daily_token_limit=0, authorization_expires_at=None)
    assert state["blockers"]
    assert store.claim_cycle(domain="enterprise", reserve_tokens=0) is None
    state = grant()
    revised = store.update_settings(
        LifeUpdate(
            expected_revision=state["revision"],
            policy={
                "daily_token_unlimited": False,
                "authorization_indefinite": False,
            },
        ),
        actor_user_id=7,
    )
    assert revised["blockers"]
    assert store.claim_cycle(domain="enterprise", reserve_tokens=100) is None


def test_unlimited_grant_still_requires_active_admin_and_original_revision(database):
    state = grant()
    body = LifeUpdate(expected_revision=state["revision"], policy={"daily_token_unlimited": True})
    with pytest.raises(LifePolicyError, match="管理员"):
        store.update_settings(body, actor_user_id=999)
    with pytest.raises(LifePolicyError, match="变动"):
        store.update_settings(
            LifeUpdate(
                expected_revision=state["revision"] - 1, policy={"daily_token_unlimited": True}
            ),
            actor_user_id=7,
        )
    assert store.read_state()["revision"] == state["revision"]


@pytest.mark.parametrize("field", ["daily_token_unlimited", "authorization_indefinite"])
def test_grant_flags_are_strict_booleans(field):
    with pytest.raises(ValidationError):
        LifePolicy.model_validate({field: "true"})


def test_indefinite_grant_never_extends_original_business_expiry(database):
    state = grant()
    original = store.utcnow() + timedelta(minutes=2)
    assert authorized_deadline(state["policy"], original) == original
    finite = LifePolicy(authorization_expires_at=original.isoformat()).model_dump()
    assert authorized_deadline(finite, original + timedelta(days=1)) == original
    with pytest.raises(ValidationError):
        LifePolicy(authorization_indefinite=True, authorization_expires_at=original.isoformat())
    with pytest.raises(LifePolicyError):
        store.claim_cycle(domain="enterprise", reserve_tokens=1_000_001)


def test_unlimited_grant_keeps_disabled_exploration_lane(database):
    configure(
        daily_token_limit=0,
        daily_token_unlimited=True,
        authorization_expires_at=None,
        authorization_indefinite=True,
        exploration_percent=0,
    )
    assert store.claim_cycle(domain="exploration", reserve_tokens=100) is None
    assert store.claim_cycle(domain="enterprise", reserve_tokens=100) is not None


def test_indefinite_remote_wait_keeps_original_remote_expiry(database, monkeypatch):
    from modstore_server import strategic_remote_life as remote

    state = grant()
    expiry = store.utcnow() + timedelta(minutes=2)
    monkeypatch.setattr(remote, "_registered", lambda data: {"expires_at": expiry.isoformat()})
    assert remote.waiting_deadline(state) == expiry
