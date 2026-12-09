"""Installation and maintenance acceptance on the existing persisted workspace."""

import pytest

from app.infrastructure.auth import dependencies
from app.mod_sdk import construction_business, owner_workspace
from tests.test_construction_industry_closeouts import new_record
from tests.test_construction_industry_closeouts import workspace as workspace


def test_installation_maintenance_receipts(workspace):
    client, base, sections = workspace("工程安装")

    def create(section, code, **overrides):
        return client.post(
            f"{base}/{section}", json=new_record(sections[section], code, **overrides)
        )

    def advance(section, code, revision):
        return client.patch(f"{base}/{section}/{code}/advance", json={"revision": revision})

    assert create("equipment", "E1", serial="SN-01").status_code == 201
    assert create("equipment", "E1", serial="SN-01").status_code == 201
    assert create("equipment", "E2", serial=" SN-01 ").status_code == 409
    assert create("equipment", "E2", serial="SN-02").status_code == 201
    assert create("install", "I1", equipment="E1").status_code == 201
    assert (
        create("install_receipts", "IR1", install_order="I1", evidence_ref="DOC-1").status_code
        == 201
    )
    assert (
        create("install_receipts", "IR2", install_order="I1", evidence_ref="DOC-1").status_code
        == 409
    )

    for code in ("R1", "R2"):
        assert create("repairs", code, equipment="E1").status_code == 201
        assert advance("repairs", code, 1).status_code == 200
    assert advance("repairs", "R1", 2).status_code == 409
    assert create("repair_receipts", "V0", repair_order="MISSING").status_code == 422
    assert (
        create("repair_receipts", "V2", repair_order="R2", evidence_ref="DOC-2").status_code == 201
    )
    assert advance("repair_receipts", "V2", 1).status_code == 200
    assert advance("repairs", "R1", 2).status_code == 409

    assert (
        create("repair_receipts", "V1", repair_order="R1", evidence_ref="DOC-2").status_code == 201
    )
    assert (
        create("repair_receipts", "V1", repair_order="R1", evidence_ref="DOC-2").status_code == 201
    )
    assert (
        create("repair_receipts", "DUP", repair_order="R1", evidence_ref="DOC-2").status_code == 409
    )
    assert (
        create("repair_receipts", "V3", repair_order="R1", evidence_ref="DOC-3").status_code == 201
    )
    assert advance("repair_receipts", "V1", 1).status_code == 200
    assert advance("repairs", "R1", 2).status_code == 409
    assert advance("repair_receipts", "V3", 1).status_code == 200
    assert advance("repairs", "R1", 2).json()["stage"] == 2
    assert advance("repairs", "R1", 2).status_code == 409
    assert create("repair_receipts", "LATE", repair_order="R1").status_code == 409
    assert (
        create("repair_receipts", "V1", repair_order="R1", evidence_ref="DOC-2").json()["stage"]
        == 1
    )

    reopened, _, _ = workspace("工程安装")
    rows = reopened.get(
        base + "/repair_receipts", params={"ref_field": "repair_order", "ref_code": "R1"}
    ).json()["records"]
    assert {row["code"] for row in rows} == {"V1", "V3"}
    assert all(row["stage"] == 1 for row in rows)
    assert (
        next(
            row for row in reopened.get(base + "/repairs").json()["records"] if row["code"] == "R1"
        )["stage"]
        == 2
    )


def test_archived_equipment_keeps_its_serial_and_original_record(workspace):
    client, base, sections = workspace("工程安装")
    url = base + "/equipment"
    original = new_record(sections["equipment"], "E1", serial=" SN-01 ")
    assert client.post(url, json=original).status_code == 201
    assert client.patch(url + "/E1/advance", json={"revision": 1}).status_code == 200
    archived = client.patch(url + "/E1/advance", json={"revision": 2})
    assert archived.status_code == 200
    assert archived.json()["stage"] == 2
    assert client.post(url, json=original).json() == archived.json()
    assert (
        client.post(url, json=new_record(sections["equipment"], "E2", serial="SN-01")).status_code
        == 409
    )
    assert (
        client.post(url, json=new_record(sections["equipment"], "E1", serial="SN-02")).status_code
        == 409
    )
    reopened, _, _ = workspace("工程安装")
    assert reopened.get(url).json()["records"] == [archived.json()]


@pytest.mark.parametrize(
    "work_section,receipt_section,link",
    [
        ("install", "install_receipts", "install_order"),
        ("repairs", "repair_receipts", "repair_order"),
    ],
)
def test_receipt_dedup_preserves_content_and_is_scoped_to_its_work_order(
    workspace, work_section, receipt_section, link
):
    client, base, sections = workspace("工程安装")
    assert (
        client.post(base + "/equipment", json=new_record(sections["equipment"], "E1")).status_code
        == 201
    )
    for code in ("W1", "W2"):
        assert (
            client.post(
                base + "/" + work_section,
                json=new_record(sections[work_section], code, equipment="E1"),
            ).status_code
            == 201
        )
    url = base + "/" + receipt_section
    original = new_record(sections[receipt_section], "V1", **{link: "W1", "evidence_ref": "DOC-1"})
    created = client.post(url, json=original)
    assert created.status_code == 201
    altered = {**original, "data": {**original["data"], "reviewer": "OTHER-REVIEWER"}}
    assert client.post(url, json=altered).status_code == 409
    duplicate = new_record(
        sections[receipt_section], "DUP", **{link: "W1", "evidence_ref": " DOC-1 "}
    )
    assert client.post(url, json=duplicate).status_code == 409
    assert client.post(url, json=original).json() == created.json()
    assert client.get(url).json()["records"] == [created.json()]
    other = new_record(sections[receipt_section], "V2", **{link: "W2", "evidence_ref": "DOC-1"})
    assert client.post(url, json=other).status_code == 201
    assert {row["code"] for row in client.get(url).json()["records"]} == {"V1", "V2"}


def test_repair_receipt_references_and_dedup_stay_inside_the_owner_workspace(
    workspace, monkeypatch
):
    client, base, sections = workspace("工程安装")
    equipment = new_record(sections["equipment"], "E1", serial="SN-01")
    repair = new_record(sections["repairs"], "R1", equipment="E1")
    receipt = new_record(sections["repair_receipts"], "V1", repair_order="R1", evidence_ref="DOC-1")
    assert client.post(base + "/equipment", json=equipment).status_code == 201
    assert client.post(base + "/repairs", json=repair).status_code == 201
    original = client.post(base + "/repair_receipts", json=receipt)
    assert original.status_code == 201
    monkeypatch.setattr(
        construction_business, "enterprise_intelligence_scope", lambda actor: ("tenant:18", True)
    )
    assert client.get(base + "/repair_receipts").json()["records"] == []
    assert client.post(base + "/repair_receipts", json=receipt).status_code == 422
    assert client.patch(base + "/repairs/R1/advance", json={"revision": 1}).status_code == 404
    assert client.post(base + "/equipment", json=equipment).status_code == 201
    assert client.post(base + "/repairs", json=repair).status_code == 201
    assert client.post(base + "/repair_receipts", json=receipt).status_code == 201
    assert (
        client.patch(base + "/repair_receipts/V1/advance", json={"revision": 1}).status_code == 200
    )
    monkeypatch.setattr(
        construction_business, "enterprise_intelligence_scope", lambda actor: ("tenant:17", True)
    )
    assert client.get(base + "/repair_receipts").json()["records"] == [original.json()]
    assert client.patch(base + "/repairs/R1/advance", json={"revision": 1}).status_code == 200
    assert client.patch(base + "/repairs/R1/advance", json={"revision": 2}).status_code == 409
    assert client.get(base + "/repair_receipts").json()["records"] == [original.json()]


def test_installation_workspace_denies_unauthorized_mutations_without_changing_storage(
    workspace, monkeypatch
):
    client, base, sections = workspace("工程安装")
    equipment = new_record(sections["equipment"], "E1", serial="SN-01")
    assert client.post(base + "/equipment", json=equipment).status_code == 201
    path = owner_workspace.owner_workspace(
        "installation-maintenance-industry", owner_id="tenant:17"
    ).file_path("business.db")
    original_bytes = path.read_bytes()
    new_equipment = new_record(sections["equipment"], "E2", serial="SN-02")
    for scope in (("tenant:17", False), None):
        monkeypatch.setattr(
            construction_business,
            "enterprise_intelligence_scope",
            lambda actor, current=scope: current,
        )
        assert client.get(base).status_code == 403
        assert client.get(base + "/equipment").status_code == 403
        assert client.post(base + "/equipment", json=new_equipment).status_code == 403
        assert client.patch(base + "/equipment/E1/advance", json={"revision": 1}).status_code == 403
        assert path.read_bytes() == original_bytes
    monkeypatch.setattr(dependencies, "resolve_session_user", lambda request: None)
    assert client.post(base + "/equipment", json=new_equipment).status_code == 401
    assert client.patch(base + "/equipment/E1/advance", json={"revision": 1}).status_code == 401
    assert path.read_bytes() == original_bytes
