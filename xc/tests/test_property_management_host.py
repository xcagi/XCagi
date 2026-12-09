"""Property identities through the original host session, routes and SQLite ledger."""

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

MID = "property-management-industry"
BASE = f"/api/mod/{MID}/workspace"


@pytest.fixture
def actors(trusted_actor, monkeypatch, tmp_path):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    # Import the original package; only process-global installed availability is supplied.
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
                    code=f"property-{actor.tenant_id}",
                    owner_user_id=actor.user_id,
                )
            )
    return SimpleNamespace(owner=owner, other=other, member=member, unbound=unbound)


def ledger():
    return owner_workspace(MID, owner_id="tenant:70").file_path("business.db")


def stored_rows():
    with closing(sqlite3.connect(f"file:{ledger()}?mode=ro", uri=True)) as db:
        return db.execute("SELECT * FROM business_records ORDER BY section, code").fetchall()


def sections_for(client, owner):
    response = client.get(BASE, headers=owner.headers)
    assert response.status_code == 200, response.text
    return {section["id"]: section for section in response.json()["sections"]}


def seed(client, actor, sections, section, code, **data):
    result = client.post(
        f"{BASE}/{section}", headers=actor.headers, json=new_record(sections[section], code, **data)
    )
    assert result.status_code == 201, result.text
    return result.json()


@pytest.mark.parametrize(
    ("section", "values", "distinct"),
    [
        ("properties", {"community": "C1", "building": "1-101"}, {"community": "C2"}),
        (
            "owners",
            {"property": "P1", "customer_ref": "C1", "start": "2026-12-01"},
            {"start": "2026-12-02"},
        ),
        ("fees", {"owner": "O1", "period": "2026-12"}, {"period": "2027-01"}),
        ("repair_receipts", {"repair": "R1", "evidence_ref": "ACK-1"}, {"evidence_ref": "ACK-2"}),
    ],
)
def test_original_write_transaction_serializes_each_property_identity(
    actors, section, values, distinct
):
    owner = actors.owner
    with client_for(MID) as client:
        sections = sections_for(client, owner)
        if section != "properties":
            seed(client, owner, sections, "properties", "P1")
        if section == "fees":
            seed(client, owner, sections, "owners", "O1", property="P1")
        if section == "repair_receipts":
            seed(client, owner, sections, "repairs", "R1", property="P1")
        ready = Barrier(2)

        def create(code):
            ready.wait(timeout=5)
            return client.post(
                f"{BASE}/{section}",
                headers=owner.headers,
                json=new_record(sections[section], code, **values),
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(create, ("ONE", "TWO")))
        assert sorted(response.status_code for response in responses) == [201, 409]
        winner = next(response.json() for response in responses if response.status_code == 201)
        replay = new_record(sections[section], winner["code"], **values)
        assert client.post(f"{BASE}/{section}", headers=owner.headers, json=replay).json() == winner
        before = stored_rows()
        assert (
            client.post(
                f"{BASE}/{section}", headers=owner.headers, json={**replay, "title": "different"}
            ).status_code
            == 409
        )
        assert stored_rows() == before
        seed(client, owner, sections, section, "DISTINCT", **{**values, **distinct})
        persisted = [row for row in stored_rows() if row[0] == section]
        assert {row[1] for row in persisted} == {winner["code"], "DISTINCT"}


def test_original_property_owner_authority_and_tenant_isolation(actors):
    owner = actors.owner
    with client_for(MID) as client:
        sections = sections_for(client, owner)
        body = new_record(sections["properties"], "P1")
        seed(client, owner, sections, "properties", "P1")
        seed(client, owner, sections, "owners", "O1", property="P1")
        seed(client, owner, sections, "fees", "F1", owner="O1")
        before = stored_rows()
        for headers in (
            {},
            {"X-User-ID": str(owner.user_id)},
            actors.member.headers,
            actors.unbound.headers,
        ):
            assert client.post(
                f"{BASE}/properties", headers=headers, json={**body, "code": "DENIED"}
            ).status_code in {401, 403}
            assert client.patch(
                f"{BASE}/fees/F1/cancel", headers=headers, json={"revision": 1}
            ).status_code in {401, 403}
        assert (
            client.get(f"{BASE}/properties", headers=actors.other.headers).json()["records"] == []
        )
        assert (
            client.post(f"{BASE}/properties", headers=actors.other.headers, json=body).status_code
            == 201
        )
        assert (
            client.post(
                f"{BASE}/fees",
                headers=actors.other.headers,
                json=new_record(sections["fees"], "CROSS", owner="O1"),
            ).status_code
            == 422
        )
        assert (
            client.patch(
                f"{BASE}/fees/F1/cancel", headers=actors.other.headers, json={"revision": 1}
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"{BASE}/properties", headers=owner.headers, json={**body, "tenant_id": 71}
            ).status_code
            == 422
        )
        assert (
            client.get(
                BASE,
                headers={
                    **owner.headers,
                    "X-XCAGI-Active-Mod-Id": "construction-engineering-industry",
                },
            ).status_code
            == 403
        )
        assert stored_rows() == before
        with owner.factory.begin() as db:
            db.delete(db.get(UserSession, owner.session_row_id))
        assert client.patch(
            f"{BASE}/fees/F1/cancel", headers=owner.headers, json={"revision": 1}
        ).status_code in {401, 403}
        assert stored_rows() == before


def test_fee_cancellation_preserves_original_and_reopens_in_an_independent_reader(actors):
    owner = actors.owner
    with client_for(MID) as client:
        sections = sections_for(client, owner)
        seed(client, owner, sections, "properties", "P1")
        seed(client, owner, sections, "owners", "O1", property="P1")
        original = seed(client, owner, sections, "fees", "F1", owner="O1", period="2026-12")
        before = stored_rows()
        target = f"{BASE}/fees/F1/cancel"
        assert client.patch(target, headers=owner.headers, json={"revision": 2}).status_code == 409
        assert stored_rows() == before
        cancelled = client.patch(target, headers=owner.headers, json={"revision": 1})
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json() == {**original, "stage": -1, "revision": 2}
        for revision in (1, 2):
            assert (
                client.patch(target, headers=owner.headers, json={"revision": revision}).json()
                == cancelled.json()
            )
        assert (
            seed(client, owner, sections, "fees", "F1", owner="O1", period="2026-12")
            == cancelled.json()
        )
        seed(client, owner, sections, "fees", "F2", owner="O1", period="2026-12", amount="101.00")
        assert (
            client.patch(
                f"{BASE}/fees/F2/advance", headers=owner.headers, json={"revision": 1}
            ).status_code
            == 200
        )
        before = stored_rows()
        assert (
            client.patch(
                f"{BASE}/fees/F2/cancel", headers=owner.headers, json={"revision": 2}
            ).status_code
            == 409
        )
        assert stored_rows() == before
    with client_for(MID) as restarted:
        rows = restarted.get(f"{BASE}/fees", headers=owner.headers).json()["records"]
        assert next(row for row in rows if row["code"] == "F1") == cancelled.json()
    script = (
        "import json,sqlite3,sys; c=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True); "
        "print(json.dumps(c.execute('SELECT * FROM business_records ORDER BY section,code').fetchall())); c.close()"
    )
    persisted = json.loads(subprocess.check_output([sys.executable, "-c", script, str(ledger())]))
    assert persisted == [list(row) for row in stored_rows()]
    assert [(row[1], row[4], row[5]) for row in persisted if row[0] == "fees"] == [
        ("F1", -1, 2),
        ("F2", 1, 2),
    ]


def test_historical_property_duplicates_are_preserved_and_block_new_duplicates(actors):
    owner = actors.owner
    with client_for(MID) as client:
        sections = sections_for(client, owner)
        seed(client, owner, sections, "properties", "OLD-1")
    # A pre-upgrade synthetic duplicate is an input fixture, never a cleanup authorization.
    with closing(sqlite3.connect(ledger())) as db, db:
        db.execute(
            "INSERT INTO business_records SELECT section, 'OLD-2', title, data, stage, revision "
            "FROM business_records WHERE section='properties' AND code='OLD-1'"
        )
    before = stored_rows()
    with client_for(MID) as restarted:
        rows = restarted.get(f"{BASE}/properties", headers=owner.headers).json()["records"]
        assert {row["code"] for row in rows} == {"OLD-1", "OLD-2"}
        body = new_record(sections["properties"], "NEW")
        assert (
            restarted.post(f"{BASE}/properties", headers=owner.headers, json=body).status_code
            == 409
        )
    assert stored_rows() == before
