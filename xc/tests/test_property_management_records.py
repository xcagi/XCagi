"""Property record identity through the existing installed industry workspace."""

from concurrent.futures import ThreadPoolExecutor

from tests.test_construction_industry_closeouts import new_record
from tests.test_construction_industry_closeouts import workspace as workspace


def test_property_owner_and_receipt_identity(workspace):
    client, base, sections = workspace("物业")

    def create(section, code, **data):
        return client.post(f"{base}/{section}", json=new_record(sections[section], code, **data))

    def advance(section, code, revision):
        return client.patch(f"{base}/{section}/{code}/advance", json={"revision": revision})

    assert create("properties", "P1", community="A", building="1-101").status_code == 201
    assert create("properties", "DUP", community=" A ", building="1-101").status_code == 409
    assert create("properties", "P2", community="B", building="1-101").status_code == 201
    for code, prop in (("O1", "P1"), ("O2", "P2")):
        assert create("owners", code, property=prop, customer_ref="C1").status_code == 201
    assert create("owners", "O1", property="P1", customer_ref="C1").status_code == 201
    assert create("owners", "DUP", property="P1", customer_ref=" C1 ").status_code == 409
    assert create("owners", "O3", property="P1", customer_ref="C2").status_code == 201
    for code in ("R1", "R2"):
        assert create("repairs", code, property="P1").status_code == 201
        assert advance("repairs", code, 1).status_code == 200
    assert create("repair_receipts", "V1", repair="R1", evidence_ref="E1").status_code == 201
    assert create("repair_receipts", "V1", repair="R1", evidence_ref="E1").status_code == 201
    assert create("repair_receipts", "DUP", repair="R1", evidence_ref=" E1 ").status_code == 409
    assert create("repair_receipts", "V2", repair="R2", evidence_ref="E1").status_code == 201
    assert advance("repair_receipts", "V2", 1).status_code == 200
    assert advance("repairs", "R1", 2).status_code == 409
    assert advance("repair_receipts", "V1", 1).status_code == 200
    assert advance("repairs", "R1", 2).status_code == 200
    reopened, _, _ = workspace("物业")
    assert {r["code"] for r in reopened.get(base + "/properties").json()["records"]} == {"P1", "P2"}
    assert {r["code"] for r in reopened.get(base + "/repair_receipts").json()["records"]} == {
        "V1",
        "V2",
    }


def test_property_fee_draft_replacement_and_concurrent_identity(workspace):
    client, base, sections = workspace("物业")
    assert (
        client.post(base + "/properties", json=new_record(sections["properties"], "P1")).status_code
        == 201
    )
    for owner, customer in (("O1", "C1"), ("O2", "C2")):
        data = new_record(sections["owners"], owner, property="P1", customer_ref=customer)
        assert client.post(base + "/owners", json=data).status_code == 201

    def plan(code, owner="O1", period="2026-12", amount="100.00"):
        data = new_record(sections["fees"], code, owner=owner, period=period, amount=amount)
        return client.post(base + "/fees", json=data)

    def transition(code, action, revision=1):
        return client.patch(f"{base}/fees/{code}/{action}", json={"revision": revision})

    assert plan("F1").status_code == 201
    assert plan("F1").status_code == 201
    assert plan("F1", amount="101.00").status_code == 409
    assert plan("DUP", period=" 2026-12 ", amount="101.00").status_code == 409
    assert plan("OTHER", owner="O2").status_code == 201
    assert transition("F1", "cancel", 2).status_code == 409
    cancelled = transition("F1", "cancel").json()
    assert cancelled["stage"] == -1
    assert transition("F1", "cancel").json() == cancelled
    assert plan("F1").json() == cancelled
    assert plan("F2", amount="101.00").status_code == 201
    assert transition("F2", "advance").status_code == 200
    assert transition("F2", "cancel", 2).status_code == 409
    assert plan("DUP").status_code == 409
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda code: plan(code, period="2027-01").status_code, ("A", "B")))
    assert sorted(statuses) == [201, 409]
    reopened, _, _ = workspace("物业")
    rows = reopened.get(base + "/fees", params={"ref_field": "owner", "ref_code": "O1"}).json()[
        "records"
    ]
    assert len(rows) == 3
    stages = {row["code"]: row["stage"] for row in rows}
    assert stages["F1"] == -1
    assert stages["F2"] == 1
    assert len({"A", "B"} & stages.keys()) == 1
