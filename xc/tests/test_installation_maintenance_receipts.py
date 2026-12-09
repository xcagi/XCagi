"""Installation and maintenance acceptance on the existing persisted workspace."""
from tests.test_construction_industry_closeouts import new_record, workspace  # noqa: F401


def test_installation_maintenance_receipts(workspace):
    client, base, sections = workspace("工程安装")

    def create(section, code, **overrides):
        return client.post(f"{base}/{section}", json=new_record(sections[section], code, **overrides))

    def advance(section, code, revision):
        return client.patch(f"{base}/{section}/{code}/advance", json={"revision": revision})

    assert create("equipment", "E1", serial="SN-01").status_code == 201
    assert create("equipment", "E1", serial="SN-01").status_code == 201
    assert create("equipment", "E2", serial=" SN-01 ").status_code == 409
    assert create("equipment", "E2", serial="SN-02").status_code == 201
    assert create("install", "I1", equipment="E1").status_code == 201
    assert create("install_receipts", "IR1", install_order="I1", evidence_ref="DOC-1").status_code == 201
    assert create("install_receipts", "IR2", install_order="I1", evidence_ref="DOC-1").status_code == 409

    for code in ("R1", "R2"):
        assert create("repairs", code, equipment="E1").status_code == 201
        assert advance("repairs", code, 1).status_code == 200
    assert advance("repairs", "R1", 2).status_code == 409
    assert create("repair_receipts", "V0", repair_order="MISSING").status_code == 422
    assert create("repair_receipts", "V2", repair_order="R2", evidence_ref="DOC-2").status_code == 201
    assert advance("repair_receipts", "V2", 1).status_code == 200
    assert advance("repairs", "R1", 2).status_code == 409

    assert create("repair_receipts", "V1", repair_order="R1", evidence_ref="DOC-2").status_code == 201
    assert create("repair_receipts", "V1", repair_order="R1", evidence_ref="DOC-2").status_code == 201
    assert create("repair_receipts", "DUP", repair_order="R1", evidence_ref="DOC-2").status_code == 409
    assert create("repair_receipts", "V3", repair_order="R1", evidence_ref="DOC-3").status_code == 201
    assert advance("repair_receipts", "V1", 1).status_code == 200
    assert advance("repairs", "R1", 2).status_code == 409
    assert advance("repair_receipts", "V3", 1).status_code == 200
    assert advance("repairs", "R1", 2).json()["stage"] == 2
    assert advance("repairs", "R1", 2).status_code == 409
    assert create("repair_receipts", "LATE", repair_order="R1").status_code == 409
    assert create("repair_receipts", "V1", repair_order="R1", evidence_ref="DOC-2").json()["stage"] == 1

    reopened, _, _ = workspace("工程安装")
    rows = reopened.get(base + "/repair_receipts", params={"ref_field": "repair_order", "ref_code": "R1"}).json()["records"]
    assert {row["code"] for row in rows} == {"V1", "V3"}
    assert all(row["stage"] == 1 for row in rows)
    assert next(row for row in reopened.get(base + "/repairs").json()["records"] if row["code"] == "R1")["stage"] == 2
