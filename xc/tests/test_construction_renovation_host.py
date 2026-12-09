"""Original renovation entry with real host identities and durable business records."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from types import SimpleNamespace

import pytest

from app.db.models.tenant import Tenant
from app.db.models.user import Session as UserSession
from app.mod_sdk.owner_workspace import owner_workspace
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_construction_industry_closeouts import new_record
from tests.test_industry_quantity_handovers import client_for

MID = "interior-design-renovation-industry"
BASE = f"/api/mod/{MID}/workspace"


@pytest.fixture
def actors(trusted_actor, monkeypatch, tmp_path):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    # The original package importer is real; only installed availability is supplied.
    monkeypatch.setattr(
        "app.infrastructure.mods.mod_manager.ensure_mod_api_ready", lambda *a, **kw: True
    )
    owner, other, employee = [trusted_actor(tenant_id=tid) for tid in (70, 71, 70)]
    unbound = trusted_actor(tenant_id=None)
    with owner.factory.begin() as db:
        for actor in (owner, other):
            db.add(
                Tenant(
                    id=actor.tenant_id,
                    code=f"renovation-{actor.tenant_id}",
                    owner_user_id=actor.user_id,
                )
            )
    return SimpleNamespace(owner=owner, other=other, employee=employee, unbound=unbound)


def ledger(tenant=70):
    return owner_workspace(MID, owner_id=f"tenant:{tenant}").file_path("business.db")


def stored_rows():
    with closing(sqlite3.connect(f"file:{ledger()}?mode=ro", uri=True)) as db:
        return db.execute("SELECT * FROM business_records ORDER BY section, code").fetchall()


def sections_for(client, actor):
    response = client.get(BASE, headers=actor.headers)
    assert response.status_code == 200, response.text
    return {item["id"]: item for item in response.json()["sections"]}


def test_original_owner_entry_dedup_stages_and_independent_reopen(actors):
    owner = actors.owner
    with client_for(MID) as client:
        sections = sections_for(client, owner)

        def create(section, code, **values):
            return client.post(
                f"{BASE}/{section}",
                headers=owner.headers,
                json=new_record(sections[section], code, **values),
            )

        def advance(section, code, revision):
            return client.patch(
                f"{BASE}/{section}/{code}/advance",
                headers=owner.headers,
                json={"revision": revision},
            )

        design = {"customer_ref": "C1", "site": "SITE1", "revision": "V1"}
        first = create("designs", "D1", **design)
        assert first.status_code == 201, first.text
        assert create("designs", "D1", **design).json() == first.json()
        assert create("designs", "DUP", **design).status_code == 409
        assert create("designs", "D2", **{**design, "revision": "V2"}).status_code == 201
        for code in ("W1", "W2"):
            assert create("construction", code, design="D1").status_code == 201
        receipt = {"work_order": "W1", "evidence_ref": "E1"}
        assert create("renovation_receipts", "R1", **receipt).status_code == 201
        assert create("renovation_receipts", "DUP", **receipt).status_code == 409
        assert (
            create("renovation_receipts", "R2", work_order="W1", evidence_ref="E2").status_code
            == 201
        )
        assert (
            create("renovation_receipts", "R3", work_order="W2", evidence_ref="E1").status_code
            == 201
        )
        before = stored_rows()
        assert advance("renovation_receipts", "R1", 1).status_code == 409
        assert stored_rows() == before
        assert advance("construction", "W1", 1).status_code == 200
        assert advance("construction", "W1", 1).status_code == 409
        assert advance("renovation_receipts", "R1", 1).status_code == 200
        assert advance("construction", "W1", 2).status_code == 409
        assert advance("renovation_receipts", "R2", 1).status_code == 200
        assert advance("construction", "W1", 2).status_code == 200
        before = stored_rows()
        assert advance("renovation_receipts", "R3", 1).status_code == 409
        assert stored_rows() == before

    with client_for(MID) as reopened:
        rows = reopened.get(f"{BASE}/construction", headers=owner.headers).json()["records"]
        assert next(row for row in rows if row["code"] == "W1")["stage"] == 2
    # A separate interpreter uses read-only SQLite, not the handler's in-memory result.
    script = (
        "import json,sqlite3,sys; c=sqlite3.connect('file:'+sys.argv[1]+'?mode=ro',uri=True); "
        "print(json.dumps(c.execute('SELECT section,code,stage,revision FROM business_records "
        "ORDER BY section,code').fetchall())); c.close()"
    )
    persisted = json.loads(subprocess.check_output([sys.executable, "-c", script, str(ledger())]))
    assert len(persisted) == 7
    assert ["construction", "W1", 2, 3] in persisted
    assert ["renovation_receipts", "R3", 0, 1] in persisted


def test_original_host_authority_and_tenant_isolation(actors):
    owner = actors.owner
    with client_for(MID) as client:
        sections = sections_for(client, owner)
        body = new_record(sections["designs"], "D1", customer_ref="C1", site="S1", revision="V1")
        target = f"{BASE}/designs"
        assert client.post(target, headers=owner.headers, json=body).status_code == 201
        before = stored_rows()
        assert client.get(target, headers=actors.other.headers).json()["records"] == []
        assert client.post(target, headers=actors.other.headers, json=body).status_code == 201
        for headers in (
            {},
            {"X-User-ID": str(owner.user_id)},
            actors.employee.headers,
            actors.unbound.headers,
        ):
            assert client.post(
                target, headers=headers, json={**body, "code": "DENIED"}
            ).status_code in {401, 403}
        assert (
            client.post(target, headers=owner.headers, json={**body, "tenant_id": 71}).status_code
            == 422
        )
        assert (
            client.get(
                target,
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
        assert client.get(target, headers=owner.headers).status_code in {401, 403}
        assert stored_rows() == before


def test_two_real_requests_share_original_uniqueness_transaction(actors):
    owner = actors.owner
    with client_for(MID) as client:
        sections = sections_for(client, owner)

        def create(code):
            return client.post(
                f"{BASE}/designs",
                headers=owner.headers,
                json=new_record(
                    sections["designs"], code, customer_ref="C1", site="S1", revision="V1"
                ),
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(create, ("D1", "D2"))) == [201, 409]
    rows = stored_rows()
    assert len(rows) == 1 and rows[0][0] == "designs"
