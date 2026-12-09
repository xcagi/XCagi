"""Real-estate record limits through the existing installed industry routes."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

from app.infrastructure.auth import dependencies
from app.mod_sdk import construction_business, owner_workspace
from tests.test_construction_industry_closeouts import new_record
from tests.test_construction_industry_closeouts import workspace as workspace


def test_real_estate_unit_and_filing_identity(workspace):
    client, base, sections = workspace("房地产")

    def create(section, code, **data):
        return client.post(f"{base}/{section}", json=new_record(sections[section], code, **data))

    assert create("units", "U1", development="P1", building="1-101").status_code == 201
    assert create("units", "U1", development="P1", building="1-101").status_code == 201
    assert create("units", "DUP", development=" P1 ", building="1-101").status_code == 409
    assert create("units", "U2", development="P2", building="1-101").status_code == 201
    for n in (1, 2):
        assert create("sales", f"S{n}", unit=f"U{n}").status_code == 201
        assert create("contracts", f"C{n}", sale=f"S{n}").status_code == 201
    assert create("filings", "F1", contract="C1", evidence_ref="DOC1").status_code == 201
    assert create("filings", "F1", contract="C1", evidence_ref="DOC1").status_code == 201
    assert create("filings", "DUP", contract="C1", evidence_ref=" DOC1 ").status_code == 409
    assert create("filings", "F2", contract="C2", evidence_ref="DOC1").status_code == 201
    assert create("filings", "F3", contract="C1", evidence_ref="DOC2").status_code == 201
    reopened, _, _ = workspace("房地产")
    assert {r["code"] for r in reopened.get(base + "/units").json()["records"]} == {"U1", "U2"}
    assert {r["code"] for r in reopened.get(base + "/filings").json()["records"]} == {
        "F1",
        "F2",
        "F3",
    }


def test_real_estate_collection_budget_and_draft_cancellation(workspace):
    client, base, sections = workspace("房地产")

    def create(section, code, **data):
        return client.post(f"{base}/{section}", json=new_record(sections[section], code, **data))

    def plan(code, amount, contract="C1"):
        return create("collections", code, contract=contract, amount=amount, erp_ref=code)

    def transition(code, action, revision=1):
        return client.patch(f"{base}/collections/{code}/{action}", json={"revision": revision})

    assert create("units", "U1").status_code == 201
    assert create("sales", "S1", unit="U1").status_code == 201
    for code in ("C1", "C2"):
        assert create("contracts", code, sale="S1", amount="100.00").status_code == 201
    assert plan("BAD", "1", "MISSING").status_code == 422
    assert plan("P1", "60.10").status_code == 201
    assert plan("P1", "60.10").status_code == 201
    assert plan("P1", "60.11").status_code == 409
    assert plan("P2", "39.90").status_code == 201
    assert plan("OVER", "0.01").status_code == 409
    assert transition("P1", "advance").status_code == 200
    assert transition("P1", "cancel", 2).status_code == 409
    assert transition("P2", "cancel", 2).status_code == 409
    assert transition("P2", "cancel").json()["stage"] == -1
    assert transition("P2", "cancel").json()["stage"] == -1
    assert plan("P2", "39.90").json()["stage"] == -1
    assert plan("P3", "39.90").status_code == 201
    assert plan("OVER", "0.01").status_code == 409
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda code: plan(code, "60.00", "C2").status_code, ("A", "B")))
    assert sorted(statuses) == [201, 409]
    reopened, _, _ = workspace("房地产")
    rows = reopened.get(
        base + "/collections", params={"ref_field": "contract", "ref_code": "C1"}
    ).json()["records"]
    assert {r["code"]: r["stage"] for r in rows} == {"P1": 1, "P2": -1, "P3": 0}


def test_real_estate_collection_identity_and_budget_are_owner_scoped(workspace, monkeypatch):
    client, base, sections = workspace("房地产")

    def create(section, code, **data):
        return client.post(f"{base}/{section}", json=new_record(sections[section], code, **data))

    def prerequisites():
        assert create("units", "U1", development="P1", building="1-101").status_code == 201
        assert create("sales", "S1", unit="U1").status_code == 201
        assert create("contracts", "C1", sale="S1", amount="100.00").status_code == 201

    prerequisites()
    original = create("collections", "P1", contract="C1", amount="100.00")
    assert original.status_code == 201
    monkeypatch.setattr(
        construction_business, "enterprise_intelligence_scope", lambda actor: ("tenant:18", True)
    )
    assert client.get(base + "/units").json()["records"] == []
    assert client.get(base + "/collections").json()["records"] == []
    assert create("collections", "P1", contract="C1", amount="100.00").status_code == 422
    for action in ("advance", "cancel"):
        assert (
            client.patch(f"{base}/collections/P1/{action}", json={"revision": 1}).status_code == 404
        )
    prerequisites()
    assert create("collections", "P1", contract="C1", amount="100.00").status_code == 201
    assert client.patch(base + "/collections/P1/cancel", json={"revision": 1}).json()["stage"] == -1
    assert create("collections", "P2", contract="C1", amount="100.00").status_code == 201
    monkeypatch.setattr(
        construction_business, "enterprise_intelligence_scope", lambda actor: ("tenant:17", True)
    )
    assert client.get(base + "/collections").json()["records"] == [original.json()]
    assert create("collections", "P2", contract="C1", amount="0.01").status_code == 409
    assert client.get(base + "/collections").json()["records"] == [original.json()]


def test_real_estate_collection_mutations_require_the_original_owner_authority(
    workspace, monkeypatch
):
    client, base, sections = workspace("房地产")
    for section, code, data in (
        ("units", "U1", {}),
        ("sales", "S1", {"unit": "U1"}),
        ("contracts", "C1", {"sale": "S1", "amount": "100.00"}),
        ("collections", "P1", {"contract": "C1", "amount": "40.00"}),
    ):
        assert (
            client.post(
                base + "/" + section, json=new_record(sections[section], code, **data)
            ).status_code
            == 201
        )
    path = owner_workspace.owner_workspace(
        "real-estate-development-industry", owner_id="tenant:17"
    ).file_path("business.db")
    original_bytes = path.read_bytes()
    next_plan = new_record(sections["collections"], "P2", contract="C1", amount="60.00")
    for scope in (("tenant:17", False), None):
        monkeypatch.setattr(
            construction_business,
            "enterprise_intelligence_scope",
            lambda actor, current=scope: current,
        )
        assert client.get(base + "/collections").status_code == 403
        assert client.post(base + "/collections", json=next_plan).status_code == 403
        for action in ("advance", "cancel"):
            assert (
                client.patch(f"{base}/collections/P1/{action}", json={"revision": 1}).status_code
                == 403
            )
        assert path.read_bytes() == original_bytes
    monkeypatch.setattr(dependencies, "resolve_session_user", lambda request: None)
    assert client.post(base + "/collections", json=next_plan).status_code == 401
    for action in ("advance", "cancel"):
        assert (
            client.patch(f"{base}/collections/P1/{action}", json={"revision": 1}).status_code == 401
        )
    assert path.read_bytes() == original_bytes


def test_real_estate_historical_duplicates_and_excess_plans_are_not_rewritten(workspace):
    client, base, sections = workspace("房地产")
    for section, code, data in (
        ("units", "U1", {"development": "P1", "building": "1-101"}),
        ("sales", "S1", {"unit": "U1"}),
        ("contracts", "C1", {"sale": "S1", "amount": "100.00"}),
    ):
        assert (
            client.post(
                base + "/" + section, json=new_record(sections[section], code, **data)
            ).status_code
            == 201
        )
    legacy = [
        ("units", new_record(sections["units"], "U2", development="P1", building="1-101")),
        ("filings", new_record(sections["filings"], "F1", contract="C1", evidence_ref="DOC1")),
        ("filings", new_record(sections["filings"], "F2", contract="C1", evidence_ref="DOC1")),
        ("collections", new_record(sections["collections"], "P1", contract="C1", amount="70.00")),
        ("collections", new_record(sections["collections"], "P2", contract="C1", amount="40.00")),
    ]
    path = owner_workspace.owner_workspace(
        "real-estate-development-industry", owner_id="tenant:17"
    ).file_path("business.db")
    # This persisted fixture represents records accepted before the 1.0.1 constraints.
    with closing(construction_business.connect(path)) as connection, connection:
        for section, payload in legacy:
            connection.execute(
                "INSERT INTO business_records(section,code,title,data) VALUES(?,?,?,?)",
                (
                    section,
                    payload["code"],
                    payload["title"],
                    json.dumps(payload["data"], ensure_ascii=False),
                ),
            )
    before = {
        section: client.get(base + "/" + section).json()["records"]
        for section in ("units", "filings", "collections")
    }
    for section, payload in legacy:
        response = client.post(base + "/" + section, json=payload)
        assert response.status_code == 201
        assert response.json() == next(
            row for row in before[section] if row["code"] == payload["code"]
        )
    for section, payload in (
        ("units", new_record(sections["units"], "DUP", development="P1", building="1-101")),
        ("filings", new_record(sections["filings"], "DUP", contract="C1", evidence_ref="DOC1")),
        ("collections", new_record(sections["collections"], "OVER", contract="C1", amount="0.01")),
    ):
        assert client.post(base + "/" + section, json=payload).status_code == 409
    reopened, _, _ = workspace("房地产")
    assert {
        section: reopened.get(base + "/" + section).json()["records"] for section in before
    } == before
