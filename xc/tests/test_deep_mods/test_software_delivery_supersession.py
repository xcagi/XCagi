"""Owner-visible original delivery receipts and explicit replacement by a later signed delivery."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_deep_mods.test_technology_workspace import (
    client_for,
    values_for,
)
from tests.test_deep_mods.test_technology_workspace import (
    enterprise as enterprise,
)

MOD = "software-information-industry"
BASE = f"/api/mod/{MOD}/workspace"


class Ledger:
    def __init__(self, client, headers):
        self.client = client
        self.headers = headers
        self.entities = {e["id"]: e for e in client.get(BASE, headers=headers).json()["entities"]}

    def create(self, kind, code, **fields):
        data = {**values_for(self.entities[kind]), **fields}
        response = self.client.post(
            f"{BASE}/{kind}", headers=self.headers, json={"code": code, "data": data}
        )
        assert response.status_code == 201, response.text
        return response.json()

    def advance(self, kind, code, revision, expected=200):
        response = self.client.patch(
            f"{BASE}/{kind}/{code}/advance", headers=self.headers, json={"revision": revision}
        )
        assert response.status_code == expected, response.text
        return response.json()

    def project(self, tag):
        self.create("projects", tag)
        self.advance("projects", tag, 1)
        self.create("requirements", "r-" + tag, project_id=tag)
        self.advance("requirements", "r-" + tag, 1)
        self.advance("requirements", "r-" + tag, 2)
        self.change("d-" + tag, tag)

    def change(self, development, tag):
        self.create("development", development, requirement_id="r-" + tag)
        self.advance("development", development, 1)
        self.advance("development", development, 2)

    def test_record(self, code, outcome, development="d-p", case="C"):
        self.create("tests", code, development_id=development, case_id=case, outcome=outcome)
        self.advance("tests", code, 1)
        if outcome == "pass":
            self.advance("tests", code, 2)

    def accepted(self, code, test):
        self.create(
            "deliveries",
            code,
            test_id=test,
            artifact_ref="artifact-" + code,
            acceptance_ref="sign-" + code,
        )
        self.advance("deliveries", code, 1)
        return self.advance("deliveries", code, 2)

    def supersede(
        self, original, replacement, *, headers=None, revision=1, reason="复测交付已签收"
    ):
        return self.client.patch(
            f"{BASE}/deliveries/{original}/supersede",
            headers=headers or self.headers,
            json={"revision": revision, "replacement_code": replacement, "reason": reason},
        )


@pytest.mark.parametrize("draft_before_execution", [True, False])
def test_retest_supersedes_only_by_original_owner_and_preserves_both_deliveries(
    enterprise, tmp_path, draft_before_execution
):
    owner, other, member = enterprise
    with client_for(MOD) as client:
        ledger = Ledger(client, owner.headers)
        ledger.project("p")
        ledger.create("tests", "failed", development_id="d-p", case_id="C", outcome="fail")
        if not draft_before_execution:
            ledger.advance("tests", "failed", 1)
        original = ledger.create("deliveries", "original", test_id="failed")
        if draft_before_execution:
            ledger.advance("tests", "failed", 1)
        ledger.advance("tests", "failed", 2, 422)
        ledger.advance("deliveries", "original", 1, 422)
        ledger.test_record("retake", "pass")
        accepted = ledger.accepted("signed", "retake")
        ledger.advance("projects", "p", 2, 409)
        assert ledger.supersede("original", "signed", headers=member.headers).status_code == 403
        assert ledger.supersede("original", "signed", headers=other.headers).status_code == 404
        assert ledger.supersede("original", "signed", revision=7).status_code == 409
        assert ledger.supersede("original", "original").status_code == 409
        assert ledger.supersede("signed", "signed", revision=3).status_code == 409
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: ledger.supersede("original", "signed"), range(2)))
        assert [r.status_code for r in results] == [200, 200]
        linked = results[0].json()
        assert linked == results[1].json()
        assert (
            linked["status"] == "prepared"
            and linked["revision"] == 2
            and linked["data"] == original["data"]
        )
        receipt = linked["supersession"]
        assert receipt["failed_test"] == "failed" and receipt["verified_retest"] == "retake"
        assert receipt["actor_id"] == owner.user_id and receipt["recorded_at"]
        assert receipt["draft_revision"] == 1 and receipt["replacement_revision"] == 3
        assert ledger.supersede("original", "signed", reason="其他决定").status_code == 409
        ledger.advance("deliveries", "original", 2, 409)

    with client_for(MOD) as restarted:
        ledger = Ledger(restarted, owner.headers)
        ledger.advance("projects", "p", 2)
        assert ledger.supersede("original", "signed").json() == linked
        rows = {
            r["code"]: r
            for r in restarted.get(BASE + "/deliveries", headers=owner.headers).json()["records"]
        }
        assert rows == {"original": linked, "signed": accepted}
        tests = {
            r["code"]: r
            for r in restarted.get(BASE + "/tests", headers=owner.headers).json()["records"]
        }
        assert (
            tests["failed"]["status"] == "executed" and tests["failed"]["data"]["outcome"] == "fail"
        )
        assert tests["retake"]["status"] == "verified"


def test_wrong_or_unconfirmed_replacement_cannot_clear_the_original_draft(enterprise, tmp_path):
    owner, other, _ = enterprise
    with client_for(MOD) as client:
        ledger = Ledger(client, owner.headers)
        ledger.project("p")
        ledger.project("q")
        ledger.change("same-project-other-change", "p")
        ledger.test_record("before", "pass")
        ledger.accepted("before-delivery", "before")
        ledger.test_record("failed", "fail")
        ledger.create("deliveries", "old", test_id="failed")
        ledger.test_record("wrong-case", "pass", case="X")
        ledger.test_record("wrong-project", "pass", development="d-q")
        ledger.test_record("wrong-change", "pass", development="same-project-other-change")
        ledger.test_record("correct", "pass")
        for candidate in ("wrong-case", "wrong-project", "wrong-change"):
            ledger.accepted(candidate, candidate)
        ledger.create("deliveries", "pending", test_id="correct")
        ledger.advance("deliveries", "pending", 1)
        for candidate in (
            "before-delivery",
            "wrong-case",
            "wrong-project",
            "wrong-change",
            "pending",
        ):
            assert ledger.supersede("old", candidate).status_code == 409
        tenant = Ledger(client, other.headers)
        tenant.project("p")
        tenant.test_record("foreign", "pass")
        tenant.accepted("cross-tenant", "foreign")
        assert ledger.supersede("old", "cross-tenant").status_code == 404
        ledger.advance("projects", "p", 2, 409)
        ledger.advance("deliveries", "pending", 2)
        # Legacy metadata carries no trusted execution order.
        (db_path,) = [
            p
            for p in (tmp_path / "workspace").rglob("business.db")
            if "cross-tenant" not in _codes(p)
        ]
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute(
                "UPDATE business_records SET executed_seq=NULL WHERE section='tests' AND code='failed'"
            )
        assert ledger.supersede("old", "pending").status_code == 409
        ledger.advance("projects", "p", 2, 409)


def _codes(path):
    with closing(sqlite3.connect(path)) as conn:
        return {
            row[0]
            for row in conn.execute("SELECT code FROM business_records WHERE section='deliveries'")
        }


def test_conflicting_signed_replacements_serialize_on_the_original_revision(enterprise):
    owner, _, _ = enterprise
    with client_for(MOD) as client:
        ledger = Ledger(client, owner.headers)
        ledger.project("p")
        ledger.test_record("failed", "fail")
        ledger.create("deliveries", "old", test_id="failed")
        ledger.test_record("retake", "pass")
        for name in ("signed-a", "signed-b"):
            ledger.accepted(name, "retake")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(
                pool.map(lambda name: ledger.supersede("old", name), ("signed-a", "signed-b"))
            )
        assert sorted(r.status_code for r in results) == [200, 409]
        receipt = next(r.json()["supersession"] for r in results if r.status_code == 200)
        assert ledger.supersede("old", receipt["replacement_code"]).json()["revision"] == 2
        ledger.advance("projects", "p", 2)
