"""Delivery receipts through real host identities, original HTTP and SQLite records."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from types import SimpleNamespace

import pytest

from app.db.models.tenant import Tenant
from app.db.models.user import Session as UserSession
from app.mod_sdk.owner_workspace import owner_workspace
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_construction_industry_closeouts import new_record
from tests.test_industry_quantity_handovers import client_for

MID = "building-materials-distribution-industry"
BASE = f"/api/mod/{MID}/workspace"


@pytest.fixture
def actors(trusted_actor, monkeypatch, tmp_path):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    # Import the actual package; only process-wide installed availability is supplied.
    monkeypatch.setattr(
        "app.infrastructure.mods.mod_manager.ensure_mod_api_ready", lambda *a, **kw: True
    )
    owner, other, member = [trusted_actor(tenant_id=tid) for tid in (70, 71, 70)]
    unbound = trusted_actor(tenant_id=None)
    with owner.factory.begin() as db:
        for actor in (owner, other):
            db.add(
                Tenant(
                    id=actor.tenant_id,
                    code=f"building-delivery-{actor.tenant_id}",
                    owner_user_id=actor.user_id,
                )
            )
    return SimpleNamespace(owner=owner, other=other, member=member, unbound=unbound)


def ledger():
    return owner_workspace(MID, owner_id="tenant:70").file_path("business.db")


def stored_rows():
    with closing(sqlite3.connect(f"file:{ledger()}?mode=ro", uri=True)) as db:
        return db.execute("SELECT * FROM business_records ORDER BY section,code").fetchall()


def sections_for(client, actor):
    result = client.get(BASE, headers=actor.headers)
    assert result.status_code == 200, result.text
    return {section["id"]: section for section in result.json()["sections"]}


def create(client, actor, sections, section, code, **data):
    return client.post(
        f"{BASE}/{section}", headers=actor.headers, json=new_record(sections[section], code, **data)
    )


def seed_deliveries(client, owner, sections):
    assert create(client, owner, sections, "projects", "P1").status_code == 201
    for code in ("D1", "D2"):
        assert create(client, owner, sections, "delivery", code, project="P1").status_code == 201


def transition(client, actor, section, code, revision=1, action="advance"):
    return client.patch(
        f"{BASE}/{section}/{code}/{action}", headers=actor.headers, json={"revision": revision}
    )


def test_original_write_transaction_deduplicates_each_delivery_receipt(actors):
    owner = actors.owner
    with client_for(MID) as client:
        sections = sections_for(client, owner)
        seed_deliveries(client, owner, sections)
        ready = Barrier(2)

        def competing_receipt(code):
            ready.wait(timeout=5)
            return create(
                client, owner, sections, "delivery_receipts", code, delivery="D1", evidence_ref="E1"
            )

        with ThreadPoolExecutor(max_workers=2) as callers:
            responses = list(callers.map(competing_receipt, ("ONE", "TWO")))
        assert sorted(result.status_code for result in responses) == [201, 409]
        winner = next(result.json() for result in responses if result.status_code == 201)
        for code, evidence, expected in ((winner["code"], "E1", 201), ("DUP", " E1 ", 409)):
            result = create(
                client,
                owner,
                sections,
                "delivery_receipts",
                code,
                delivery="D1",
                evidence_ref=evidence,
            )
            assert result.status_code == expected
            if expected == 201:
                assert result.json() == winner
        before = stored_rows()
        changed = new_record(
            sections["delivery_receipts"], winner["code"], delivery="D1", evidence_ref="E1"
        )
        changed["title"] = "a different receipt"
        assert (
            client.post(
                f"{BASE}/delivery_receipts", headers=owner.headers, json=changed
            ).status_code
            == 409
        )
        assert stored_rows() == before
        # The same original file may document a different delivery; scope remains per delivery.
        assert (
            create(
                client,
                owner,
                sections,
                "delivery_receipts",
                "OTHER",
                delivery="D2",
                evidence_ref="E1",
            ).status_code
            == 201
        )
        assert len([row for row in stored_rows() if row[0] == "delivery_receipts"]) == 2


def test_receipt_replacement_and_all_children_gate_delivery_and_project(actors):
    owner = actors.owner
    with client_for(MID) as client:
        sections = sections_for(client, owner)
        seed_deliveries(client, owner, sections)

        def receipt(code, delivery="D1", evidence="E1"):
            result = create(
                client,
                owner,
                sections,
                "delivery_receipts",
                code,
                delivery=delivery,
                evidence_ref=evidence,
            )
            assert result.status_code == 201, result.text
            return result.json()

        original = receipt("WRONG")
        before = stored_rows()
        assert transition(client, owner, "delivery_receipts", "WRONG").status_code == 409
        assert (
            transition(client, owner, "delivery_receipts", "WRONG", 2, "cancel").status_code == 409
        )
        assert stored_rows() == before
        cancelled = transition(client, owner, "delivery_receipts", "WRONG", action="cancel")
        assert cancelled.status_code == 200
        assert cancelled.json() == {**original, "stage": -1, "revision": 2}
        for revision in (1, 2):
            assert (
                transition(client, owner, "delivery_receipts", "WRONG", revision, "cancel").json()
                == cancelled.json()
            )
        assert receipt("WRONG") == cancelled.json()
        assert transition(client, owner, "delivery", "D1").status_code == 200
        assert transition(client, owner, "delivery", "D1", 2).status_code == 409
        receipt("R1")
        receipt("R2", evidence="E2")
        receipt("R3", delivery="D2")
        assert transition(client, owner, "delivery_receipts", "R1").status_code == 200
        before = stored_rows()
        assert transition(client, owner, "delivery_receipts", "R1", 2, "cancel").status_code == 409
        assert transition(client, owner, "delivery", "D1", 1).status_code == 409
        assert transition(client, owner, "delivery", "D1", 2).status_code == 409
        assert stored_rows() == before
        assert transition(client, owner, "delivery_receipts", "R2").status_code == 200
        assert transition(client, owner, "delivery", "D1", 2).status_code == 200
        assert transition(client, owner, "delivery_receipts", "R3").status_code == 409
        assert transition(client, owner, "projects", "P1").status_code == 200
        assert transition(client, owner, "projects", "P1", 2).status_code == 409
        assert transition(client, owner, "delivery", "D2").status_code == 200
        assert transition(client, owner, "delivery_receipts", "R3").status_code == 200
        assert transition(client, owner, "delivery", "D2", 2).status_code == 200
        assert transition(client, owner, "projects", "P1", 2).status_code == 200
        before = stored_rows()
        assert create(client, owner, sections, "delivery", "LATE", project="P1").status_code == 409
        assert stored_rows() == before
    with client_for(MID) as reopened:
        rows = reopened.get(f"{BASE}/delivery_receipts", headers=owner.headers).json()["records"]
        assert {row["code"]: row["stage"] for row in rows} == {
            "WRONG": -1,
            "R1": 1,
            "R2": 1,
            "R3": 1,
        }
        assert next(row for row in rows if row["code"] == "WRONG") == cancelled.json()
    script = (
        "import json,sqlite3,sys; c=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True); "
        "print(json.dumps(c.execute('SELECT * FROM business_records ORDER BY section,code').fetchall())); c.close()"
    )
    persisted = json.loads(subprocess.check_output([sys.executable, "-c", script, str(ledger())]))
    assert persisted == [list(row) for row in stored_rows()]
    assert [(row[1], row[4], row[5]) for row in persisted if row[0] == "delivery"] == [
        ("D1", 2, 3),
        ("D2", 2, 3),
    ]
    assert [(row[4], row[5]) for row in persisted if row[0] == "projects"] == [(2, 3)]


def test_original_owner_scope_and_current_sessions_guard_receipt_mutations(actors):
    owner = actors.owner
    with client_for(MID) as client:
        sections = sections_for(client, owner)
        seed_deliveries(client, owner, sections)
        body = new_record(sections["delivery_receipts"], "R1", delivery="D1", evidence_ref="E1")
        assert (
            client.post(f"{BASE}/delivery_receipts", headers=owner.headers, json=body).status_code
            == 201
        )
        before = stored_rows()
        assert (
            client.get(f"{BASE}/delivery_receipts", headers=actors.other.headers).json()["records"]
            == []
        )
        assert (
            transition(client, actors.other, "delivery_receipts", "R1", action="cancel").status_code
            == 404
        )
        for headers in (
            {},
            {"X-User-ID": str(owner.user_id)},
            actors.member.headers,
            actors.unbound.headers,
        ):
            assert client.post(
                f"{BASE}/delivery_receipts", headers=headers, json=body
            ).status_code in {401, 403}
            assert client.patch(
                f"{BASE}/delivery_receipts/R1/cancel", headers=headers, json={"revision": 1}
            ).status_code in {401, 403}
        assert (
            client.post(
                f"{BASE}/delivery_receipts", headers=owner.headers, json={**body, "tenant_id": 71}
            ).status_code
            == 422
        )
        assert (
            client.get(
                BASE,
                headers={**owner.headers, "X-XCAGI-Active-Mod-Id": "property-management-industry"},
            ).status_code
            == 403
        )
        assert stored_rows() == before
        seed_deliveries(client, actors.other, sections)
        assert (
            client.post(
                f"{BASE}/delivery_receipts", headers=actors.other.headers, json=body
            ).status_code
            == 201
        )
        assert stored_rows() == before
        # Changing the actual tenant owner revokes the former owner's next mutation.
        with owner.factory.begin() as db:
            db.get(Tenant, 70).owner_user_id = actors.member.user_id
        assert (
            transition(client, owner, "delivery_receipts", "R1", action="cancel").status_code == 403
        )
        assert stored_rows() == before
        assert (
            transition(
                client, actors.member, "delivery_receipts", "R1", action="cancel"
            ).status_code
            == 200
        )
        before = stored_rows()
        with owner.factory.begin() as db:
            db.delete(db.get(UserSession, actors.member.session_row_id))
        assert transition(client, actors.member, "delivery", "D1").status_code in {401, 403}
        assert stored_rows() == before


def test_preexisting_duplicate_receipts_remain_and_block_new_duplicates(actors):
    owner = actors.owner
    with client_for(MID) as client:
        sections = sections_for(client, owner)
        seed_deliveries(client, owner, sections)
        assert (
            create(
                client,
                owner,
                sections,
                "delivery_receipts",
                "OLD1",
                delivery="D1",
                evidence_ref="E1",
            ).status_code
            == 201
        )
    # A synthetic pre-upgrade duplicate is input evidence, never cleanup authorization.
    with closing(sqlite3.connect(ledger())) as db, db:
        db.execute(
            "INSERT INTO business_records SELECT section, 'OLD2', title, data, stage, revision "
            "FROM business_records WHERE section='delivery_receipts' AND code='OLD1'"
        )
    before = stored_rows()
    with client_for(MID) as reopened:
        rows = reopened.get(f"{BASE}/delivery_receipts", headers=owner.headers).json()["records"]
        assert {row["code"] for row in rows} == {"OLD1", "OLD2"}
        assert (
            create(
                reopened,
                owner,
                sections,
                "delivery_receipts",
                "NEW",
                delivery="D1",
                evidence_ref="E1",
            ).status_code
            == 409
        )
    assert stored_rows() == before
