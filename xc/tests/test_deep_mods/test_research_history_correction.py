"""Owner-approved correction of real legacy rows through installed research routes."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import pytest

from app.db.models.tenant import Tenant
from app.db.models.user import Session, User
from app.mod_sdk import technology_workspace
from app.mod_sdk.construction_business import connect
from app.mod_sdk.owner_workspace import owner_workspace
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_deep_mods.test_technology_workspace import (
    client_for,
    values_for,
)
from tests.test_deep_mods.test_technology_workspace import (
    enterprise as enterprise,
)

MOD = "research-technology-industry"
BASE = f"/api/mod/{MOD}/workspace"
COMMAND = {"revision": 3, "reason": "核对历史原件后批准纠正提前结题", "confirmed": True}


def database(actor):
    return owner_workspace(MOD, owner_id=f"tenant:{actor.tenant_id}").file_path("business.db")


def stored(actor):
    with closing(connect(database(actor))) as conn:
        return {
            (row["section"], row["code"]): dict(row)
            for row in conn.execute("SELECT * FROM business_records ORDER BY section,code")
        }


def legacy_subject(client, actor, stages=(0, 1), code="S1"):
    """Seed the old invalid state only in a test-owned ledger; current routes reject it."""
    entities = {
        item["id"]: item for item in client.get(BASE, headers=actor.headers).json()["entities"]
    }
    assert client.post(
        BASE + "/subjects", headers=actor.headers,
        json={"code": code, "data": values_for(entities["subjects"])},
    ).status_code == 201
    assert client.patch(
        f"{BASE}/subjects/{code}/advance", headers=actor.headers, json={"revision": 1},
    ).status_code == 200
    for index, stage in enumerate(stages):
        experiment = f"{code}-E{index}"
        assert client.post(
            BASE + "/experiments", headers=actor.headers,
            json={"code": experiment, "data": {
                **values_for(entities["experiments"]), "subject_id": code,
            }},
        ).status_code == 201
        for revision in range(1, stage + 1):
            assert client.patch(
                f"{BASE}/experiments/{experiment}/advance", headers=actor.headers,
                json={"revision": revision},
            ).status_code == 200
    with closing(connect(database(actor))) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            "UPDATE business_records SET stage=2,revision=3,data=? WHERE section='subjects' AND code=?",
            (json.dumps(values_for(entities["subjects"]), ensure_ascii=False, indent=3), code),
        )
    return stored(actor)


def correct(client, actor, command=None, code="S1"):
    return client.patch(
        f"{BASE}/subjects/{code}/correct-closure", headers=actor.headers,
        json=COMMAND if command is None else command,
    )


def test_owner_correction_preserves_full_originals_and_requires_normal_experiment_verification(enterprise):
    owner, _, _ = enterprise
    with client_for(MOD) as client:
        before = legacy_subject(client, owner)
        old = client.get(BASE + "/subjects", headers=owner.headers).json()["records"][0]
        assert old["status"] == "closed" and old["can_correct_closure"] is True
        assert client.patch(
            BASE + "/experiments/S1-E1/advance", headers=owner.headers, json={"revision": 2},
        ).status_code == 422
        response = correct(client, owner)
        assert response.status_code == 200, response.text
        row = response.json()
        receipt = row["closure_correction"]
        assert (row["status"], row["revision"], row["can_correct_closure"]) == ("approved", 4, False)
        assert receipt["original_record"] == before[("subjects", "S1")]
        assert receipt["unfinished_experiments"] == [
            before[("experiments", "S1-E0")], before[("experiments", "S1-E1")],
        ]
        assert receipt["owner_id"] == f"tenant:{owner.tenant_id}"
        assert receipt["approved_by"] == owner.user_id and receipt["approved_at"]
        assert receipt["command"] == COMMAND
        assert receipt["restored_status"] == "approved" and receipt["restored_revision"] == 4
        # No close timestamp or old approval is fabricated for a legacy row.
        assert set(receipt["original_record"]) == set(before[("subjects", "S1")])
        after = stored(owner)
        assert set(after) == set(before)
        for key in before:
            if key[0] == "experiments":
                assert {name: after[key][name] for name in before[key]} == before[key]
        assert after[("subjects", "S1")]["data"] == before[("subjects", "S1")]["data"]
        assert correct(client, owner).json() == row
        assert correct(client, owner, {**COMMAND, "reason": "不得替换原批准理由"}).status_code == 409
        assert correct(client, owner, {**COMMAND, "revision": 4}).status_code == 409
        assert client.patch(
            BASE + "/subjects/S1/advance", headers=owner.headers, json={"revision": 4},
        ).status_code == 409

    with client_for(MOD) as restarted:
        reopened = restarted.get(BASE + "/subjects", headers=owner.headers).json()["records"][0]
        assert reopened == row
        for code, revisions in (("S1-E0", (1, 2)), ("S1-E1", (2,))):
            for revision in revisions:
                assert restarted.patch(
                    f"{BASE}/experiments/{code}/advance", headers=owner.headers,
                    json={"revision": revision},
                ).status_code == 200
        final = restarted.patch(
            BASE + "/subjects/S1/advance", headers=owner.headers, json={"revision": 4},
        )
        assert final.status_code == 200 and final.json()["status"] == "closed"
        assert final.json()["closure_correction"] == receipt
        # A late retry reads the original decision without reopening a newly completed subject.
        assert correct(restarted, owner).json() == final.json()
        assert stored(owner)[("subjects", "S1")]["revision"] == 5


@pytest.mark.parametrize("change", [
    {"confirmed": False}, {"confirmed": "true"}, {"reason": "短"},
    {"revision": "3"}, {"approved_by": 999}, {"owner_id": "tenant:18"},
])
def test_correction_requires_an_explicit_bounded_original_command(enterprise, change):
    owner, _, _ = enterprise
    with client_for(MOD) as client:
        before = legacy_subject(client, owner)
        assert correct(client, owner, {**COMMAND, **change}).status_code == 422
        assert stored(owner) == before


@pytest.mark.parametrize("stage", [0, 1])
def test_stale_revision_and_nonclosed_subject_cannot_be_corrected(enterprise, stage):
    owner, _, _ = enterprise
    with client_for(MOD) as client:
        before = legacy_subject(client, owner)
        assert correct(client, owner, {**COMMAND, "revision": 2}).status_code == 409
        assert stored(owner) == before
        with closing(connect(database(owner))) as conn, conn:
            conn.execute("UPDATE business_records SET stage=? WHERE section='subjects'", (stage,))
        before = stored(owner)
        assert correct(client, owner).status_code == 409
        assert stored(owner) == before


@pytest.mark.parametrize("stages", [(), (2,)])
def test_normal_closed_subjects_have_no_correction_bypass(enterprise, stages):
    owner, _, _ = enterprise
    with client_for(MOD) as client:
        before = legacy_subject(client, owner, stages=stages)
        row = client.get(BASE + "/subjects", headers=owner.headers).json()["records"][0]
        assert row["can_correct_closure"] is False
        assert correct(client, owner).status_code == 409
        assert stored(owner) == before


def test_correction_rechecks_tenant_and_current_owner_without_claiming_old_authority(enterprise):
    owner, other, member = enterprise
    with client_for(MOD) as client:
        before = legacy_subject(client, owner)
        assert correct(client, member).status_code == 403
        assert correct(client, other).status_code == 404
        other_before = legacy_subject(client, other)
        assert correct(client, other).status_code == 200
        assert stored(owner) == before
        other_after = stored(other)
        assert other_after[("subjects", "S1")]["revision"] == 4
        assert json.loads(other_after[("subjects", "S1")]["closure_correction"])["original_record"] == (
            other_before[("subjects", "S1")]
        )
        with owner.factory.begin() as db:
            db.get(Tenant, owner.tenant_id).owner_user_id = member.user_id
        assert correct(client, owner).status_code == 403
        assert stored(owner) == before
        # The new owner must approve explicitly; ownership transfer itself changes no business row.
        result = correct(client, member)
        assert result.status_code == 200
        assert result.json()["closure_correction"]["approved_by"] == member.user_id
        assert correct(client, owner).status_code == 403


@pytest.mark.parametrize("same_command", [False, True])
def test_concurrent_corrections_commit_one_owner_decision(enterprise, same_command):
    owner, _, _ = enterprise
    with client_for(MOD) as client:
        before = legacy_subject(client, owner)
        second = COMMAND if same_command else {**COMMAND, "reason": "另一项纠正请求不能覆盖原决定"}
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(correct, client, owner)
            b = pool.submit(correct, client, owner, second)
            responses = [a.result(), b.result()]
        assert sorted(row.status_code for row in responses) == ([200, 200] if same_command else [200, 409])
        row = stored(owner)[("subjects", "S1")]
        assert (row["stage"], row["revision"]) == (1, 4)
        receipt = json.loads(row["closure_correction"])
        assert receipt["original_record"] == before[("subjects", "S1")]
        assert all(response.json()["closure_correction"] == receipt for response in responses if response.status_code == 200)


def test_research_correction_is_not_registered_for_other_industry_contracts(enterprise):
    owner, _, _ = enterprise
    with client_for("software-information-industry") as client:
        response = client.patch(
            "/api/mod/software-information-industry/workspace/subjects/S1/correct-closure",
            headers=owner.headers, json=COMMAND,
        )
        assert response.status_code == 404


@pytest.mark.parametrize("revocation", ["owner", "session", "disabled", "tenant"])
def test_waiting_correction_rechecks_original_authority(enterprise, monkeypatch, revocation):
    owner, _, member = enterprise
    with client_for(MOD) as client:
        before = legacy_subject(client, owner)
        entered = Event()
        original = technology_workspace.connect

        def observed(path):
            conn = original(path)
            entered.set()
            return conn

        with closing(connect(database(owner))) as locked:
            locked.execute("BEGIN IMMEDIATE")
            monkeypatch.setattr(technology_workspace, "connect", observed)
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(correct, client, owner)
                try:
                    assert entered.wait(5), "request did not reach the transaction boundary"
                    with owner.factory.begin() as db:
                        if revocation == "owner":
                            db.get(Tenant, owner.tenant_id).owner_user_id = member.user_id
                        elif revocation == "session":
                            db.delete(db.get(Session, owner.session_row_id))
                        elif revocation == "disabled":
                            db.get(User, owner.user_id).is_active = False
                        else:
                            db.get(Tenant, owner.tenant_id).is_active = False
                finally:
                    locked.rollback()
                response = future.result(timeout=10)
        assert response.status_code in (401, 403), response.text
        assert stored(owner) == before


def test_ineligible_historical_experiment_is_preserved_without_correction(enterprise):
    owner, _, _ = enterprise
    with client_for(MOD) as client:
        legacy_subject(client, owner)
        with closing(connect(database(owner))) as conn, conn:
            conn.execute("UPDATE business_records SET stage=8 WHERE section='experiments' AND code='S1-E1'")
        before = stored(owner)
        response = correct(client, owner)
        assert response.status_code == 409, response.text
        assert stored(owner) == before
        subjects = client.get(BASE + "/subjects", headers=owner.headers)
        assert subjects.status_code == 200
        assert subjects.json()["records"][0]["status"] == "closed"
