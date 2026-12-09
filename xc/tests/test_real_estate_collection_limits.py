"""Real-estate record limits through the existing installed industry routes."""
from concurrent.futures import ThreadPoolExecutor

from tests.test_construction_industry_closeouts import new_record, workspace  # noqa: F401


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
    assert {r["code"] for r in reopened.get(base + "/filings").json()["records"]} == {"F1", "F2", "F3"}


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
    rows = reopened.get(base + "/collections", params={"ref_field": "contract", "ref_code": "C1"}).json()["records"]
    assert {r["code"]: r["stage"] for r in rows} == {"P1": 1, "P2": -1, "P3": 0}
