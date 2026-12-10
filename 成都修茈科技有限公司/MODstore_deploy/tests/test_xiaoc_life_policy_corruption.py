"""Invalid persisted policy remains readable, blocked and explicitly repairable."""

import json

import pytest

from modstore_server import xiaoc_life_store as store
from modstore_server.db.xiaoc_life import XiaoCLifeState
from modstore_server.xiaoc_life_policy import IDENTITY_ID, LifeUpdate
from tests.test_xiaoc_life_state import configure
from tests.test_xiaoc_life_state import database as database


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
