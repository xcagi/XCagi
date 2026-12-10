"""Record-level acceptance and archival through the six construction Mod entry points."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.infrastructure.auth import dependencies
from app.infrastructure.mods.mod_auth import ModContext
from app.mod_sdk import construction_business, owner_workspace
from app.mod_sdk.industry_seed import industry_mod_id_for
from tests.fixtures.industry_entry import installed_entry

ROOT = Path(__file__).resolve().parents[1]
# Ancestors use their existing IDs. The final two nodes are the business record and its evidence.
CASES = (
    ("建筑工程", ("projects", "construction", "construction_receipts")),
    ("工程安装", ("equipment", "install", "install_receipts")),
    ("房地产", ("units", "sales", "contracts", "filings")),
    ("物业", ("properties", "repairs", "repair_receipts")),
    ("装修设计", ("designs", "construction", "renovation_receipts")),
    ("建材", ("projects", "delivery", "delivery_receipts")),
)


def new_record(section, code=None, **overrides):
    defaults = {"date": "2027-05-02", "positive": "12", "percent": "75", "money": "76.31"}
    data = {f["key"]: f.get("ref") or defaults.get(f["type"], "REF-01") for f in section["fields"]}
    return {"code": code or section["id"], "title": section["label"], "data": {**data, **overrides}}


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    user = SimpleNamespace(id=17, is_active=True)
    monkeypatch.setattr(dependencies, "resolve_session_user", lambda request: user)
    monkeypatch.setattr(
        construction_business, "enterprise_intelligence_scope", lambda actor: ("tenant:17", True)
    )
    monkeypatch.setattr(owner_workspace, "workspace_root", lambda: tmp_path)

    def open_industry(industry):
        mid = industry_mod_id_for(industry)
        root = ROOT / "mods/industry" / mid
        module = installed_entry(root, mid)
        app = FastAPI()

        @app.middleware("http")
        async def attach_context(request, call_next):
            request.state.mod_context = ModContext(mod_id=mid)
            return await call_next(request)

        module.register_fastapi_routes(app, mid)
        client = TestClient(app)
        base = f"/api/mod/{mid}/workspace"
        sections = {s["id"]: s for s in client.get(base).json()["sections"]}
        return client, base, sections

    return open_industry


@pytest.mark.parametrize("industry,chain", CASES)
def test_work_cannot_close_without_its_own_verified_receipt(workspace, industry, chain):
    client, base, sections = workspace(industry)
    current, receipts = chain[-2:]
    link = next(f["key"] for f in sections[receipts]["fields"] if f.get("ref") == current)
    for key in chain[:-1]:
        assert client.post(base + "/" + key, json=new_record(sections[key])).status_code == 201
    work_url = f"{base}/{current}"
    receipt_url = f"{base}/{receipts}"

    def advance(section, code, revision):
        return client.patch(f"{base}/{section}/{code}/advance", json={"revision": revision})

    # A second job and its successfully verified evidence cannot satisfy the first.
    assert client.post(work_url, json=new_record(sections[current], "OTHER")).status_code == 201
    assert (
        client.post(
            receipt_url, json=new_record(sections[receipts], "R-OTHER", **{link: "OTHER"})
        ).status_code
        == 201
    )
    if industry in ("建筑工程", "装修设计", "建材"):
        assert advance(receipts, "R-OTHER", 1).status_code == 409
        assert advance(current, "OTHER", 1).status_code == 200
    assert advance(receipts, "R-OTHER", 1).status_code == 200
    assert advance(current, current, 1).status_code == 200
    assert advance(current, current, 2).status_code == 409

    receipt = new_record(sections[receipts])
    assert client.post(receipt_url, json=receipt).status_code == 201
    params = {"ref_field": link, "ref_code": current}
    assert [r["code"] for r in client.get(receipt_url, params=params).json()["records"]] == [
        receipts
    ]
    assert client.get(receipt_url, params={**params, "after": receipts}).json()["records"] == []
    assert advance(current, current, 2).status_code == 409
    assert advance(receipts, receipts, 1).status_code == 200
    assert advance(current, current, 2).status_code == 200
    assert advance(current, current, 2).status_code == 409
    assert client.post(receipt_url, json=receipt).status_code == 201
    assert client.post(receipt_url, json={**receipt, "code": "LATE"}).status_code == 409

    if industry == "装修设计":
        # Confirming a design leaves it available as a reference for future work.
        assert advance("designs", "designs", 1).status_code == 200
        assert advance("designs", "designs", 2).status_code == 200
        assert client.post(work_url, json=new_record(sections[current], "NEXT")).status_code == 201
    else:
        parent = chain[-3]
        assert advance(parent, parent, 1).status_code == 200
        assert advance(parent, parent, 2).status_code == 409  # OTHER is still outstanding.
        if industry not in ("建筑工程", "建材"):
            assert advance(current, "OTHER", 1).status_code == 200
        assert advance(current, "OTHER", 2).status_code == 200
        assert advance(parent, parent, 2).status_code == 200
        assert client.post(work_url, json=new_record(sections[current], "LATE")).status_code == 409
    if industry == "房地产":
        # Follow-up on a registered contract can include a later collection plan.
        assert (
            client.post(base + "/collections", json=new_record(sections["collections"])).status_code
            == 201
        )
    reopened, _, _ = workspace(industry)
    rows = reopened.get(work_url).json()["records"]
    assert next(r for r in rows if r["code"] == current)["stage"] == 2


def test_project_dates_allow_one_day_and_reject_inverted_period(workspace):
    client, base, sections = workspace("建筑工程")
    url = base + "/projects"
    assert (
        client.post(url, json=new_record(sections["projects"], finish="2027-05-01")).status_code
        == 422
    )
    assert client.post(url, json=new_record(sections["projects"])).status_code == 201
    # An empty collection of linked work is insufficient to accept a project.
    end = url + "/projects/advance"
    assert client.patch(end, json={"revision": 1}).status_code == 200
    assert client.patch(end, json={"revision": 2}).status_code == 409


def test_construction_evidence_dedup_and_verification_gate(workspace):
    client, base, sections = workspace("建筑工程")
    assert client.post(base + "/projects", json=new_record(sections["projects"])).status_code == 201
    work_url, receipt_url = base + "/construction", base + "/construction_receipts"
    for code in ("W1", "W2"):
        assert (
            client.post(work_url, json=new_record(sections["construction"], code)).status_code
            == 201
        )
    receipt = new_record(
        sections["construction_receipts"], "R1", work_order="W1", evidence_ref="E1"
    )
    original = client.post(receipt_url, json=receipt)
    assert original.status_code == 201
    assert client.post(receipt_url, json=receipt).json() == original.json()
    assert client.post(receipt_url, json={**receipt, "code": "DUP"}).status_code == 409
    assert client.patch(receipt_url + "/R1/advance", json={"revision": 1}).status_code == 409
    assert client.get(receipt_url).json()["records"][0]["revision"] == 1
    assert (
        client.post(
            receipt_url,
            json=new_record(
                sections["construction_receipts"], "R2", work_order="W1", evidence_ref="E2"
            ),
        ).status_code
        == 201
    )
    assert (
        client.post(
            receipt_url,
            json=new_record(
                sections["construction_receipts"], "R3", work_order="W2", evidence_ref="E1"
            ),
        ).status_code
        == 201
    )
    assert client.patch(work_url + "/W1/advance", json={"revision": 1}).status_code == 200
    assert client.patch(receipt_url + "/R1/advance", json={"revision": 1}).status_code == 200
    assert client.patch(work_url + "/W1/advance", json={"revision": 2}).status_code == 409
    assert client.patch(receipt_url + "/R2/advance", json={"revision": 1}).status_code == 200
    assert client.patch(work_url + "/W1/advance", json={"revision": 2}).status_code == 200
    assert client.post(receipt_url, json=receipt).json()["stage"] == 1
    reopened, _, _ = workspace("建筑工程")
    assert len(reopened.get(receipt_url).json()["records"]) == 3


def test_renovation_revision_and_receipt_constraints(workspace):
    client, base, sections = workspace("装修设计")
    designs, work, receipts = (
        base + "/" + key for key in ("designs", "construction", "renovation_receipts")
    )
    design = new_record(sections["designs"], "D1", customer_ref="C1", site="S1", revision="V1")
    assert client.post(designs, json=design).status_code == 201
    assert client.post(designs, json={**design, "code": "DUP"}).status_code == 409
    assert client.post(designs, json=design).status_code == 201
    assert (
        client.post(
            designs,
            json=new_record(sections["designs"], "D2", customer_ref="C1", site="S1", revision="V2"),
        ).status_code
        == 201
    )
    for code in ("W1", "W2"):
        assert (
            client.post(
                work, json=new_record(sections["construction"], code, design="D1")
            ).status_code
            == 201
        )

    def receipt(code, work_order, evidence_ref):
        return new_record(
            sections["renovation_receipts"],
            code,
            work_order=work_order,
            evidence_ref=evidence_ref,
        )

    def advance(url, code, revision):
        return client.patch(f"{url}/{code}/advance", json={"revision": revision})

    first = receipt("R1", "W1", "E1")
    original = client.post(receipts, json=first)
    assert original.status_code == 201
    assert client.post(receipts, json=first).json() == original.json()
    assert client.post(receipts, json=receipt("DUP", "W1", "E1")).status_code == 409
    assert client.post(receipts, json=receipt("R2", "W1", "E2")).status_code == 201
    assert client.post(receipts, json=receipt("R3", "W2", "E1")).status_code == 201
    assert advance(receipts, "R1", 1).status_code == 409
    assert advance(work, "W1", 1).status_code == 200
    assert advance(receipts, "R1", 1).status_code == 200
    assert advance(work, "W1", 2).status_code == 409
    assert advance(receipts, "R2", 1).status_code == 200
    assert advance(work, "W1", 2).status_code == 200
    assert advance(receipts, "R3", 1).status_code == 409
    reopened, _, _ = workspace("装修设计")
    assert len(reopened.get(designs).json()["records"]) == 2
    assert len(reopened.get(receipts).json()["records"]) == 3
    assert (
        next(row for row in reopened.get(work).json()["records"] if row["code"] == "W1")["stage"]
        == 2
    )


def test_building_delivery_receipts_verified_and_replaceable(workspace):
    from concurrent.futures import ThreadPoolExecutor

    client, base, sections = workspace("建材")

    def create(section, code, **data):
        return client.post(f"{base}/{section}", json=new_record(sections[section], code, **data))

    def transition(section, code, revision=1, action="advance"):
        return client.patch(f"{base}/{section}/{code}/{action}", json={"revision": revision})

    assert create("projects", "P1").status_code == 201
    for code in ("D1", "D2"):
        assert create("delivery", code, project="P1", erp_ref=code).status_code == 201

    def receipt(code, delivery="D1", evidence="E1"):
        return create("delivery_receipts", code, delivery=delivery, evidence_ref=evidence)

    first = receipt("R1")
    assert first.status_code == 201
    assert receipt("R1").json() == first.json()
    assert receipt("DUP", evidence=" E1 ").status_code == 409
    assert transition("delivery_receipts", "R1").status_code == 409
    assert transition("delivery_receipts", "R1", 2, "cancel").status_code == 409
    cancelled = transition("delivery_receipts", "R1", action="cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["stage"] == -1
    assert transition("delivery_receipts", "R1", action="cancel").json() == cancelled.json()
    assert receipt("R1").json() == cancelled.json()
    assert transition("delivery", "D1").status_code == 200
    assert transition("delivery", "D1", 2).status_code == 409  # cancelled is not evidence
    assert receipt("R2").status_code == 201
    assert receipt("R3", delivery="D2").status_code == 201
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda code: receipt(code, evidence="E2"), ("A", "B")))
    assert sorted(response.status_code for response in responses) == [201, 409]
    winner = next(response.json()["code"] for response in responses if response.status_code == 201)
    assert transition("delivery_receipts", "R2").status_code == 200
    assert transition("delivery_receipts", "R2", 2, "cancel").status_code == 409
    assert transition("delivery", "D1", 2).status_code == 409
    assert transition("delivery_receipts", winner).status_code == 200
    assert transition("delivery", "D1", 2).status_code == 200
    assert transition("delivery_receipts", "R3").status_code == 409
    assert transition("projects", "P1").status_code == 200
    assert transition("projects", "P1", 2).status_code == 409
    assert transition("delivery", "D2").status_code == 200
    assert transition("delivery_receipts", "R3").status_code == 200
    assert transition("delivery", "D2", 2).status_code == 200
    assert transition("projects", "P1", 2).status_code == 200
    reopened, _, _ = workspace("建材")
    records = reopened.get(base + "/delivery_receipts").json()["records"]
    assert {r["code"]: r["stage"] for r in records} == {"R1": -1, "R2": 1, "R3": 1, winner: 1}
    assert reopened.get(base + "/projects").json()["records"][0]["stage"] == 2


def test_legal_service_deadline_and_delivery_correction(workspace):
    from concurrent.futures import ThreadPoolExecutor

    client, base, sections = workspace("法律")

    def create(section, code, **data):
        return client.post(f"{base}/{section}", json=new_record(sections[section], code, **data))

    def transition(section, code, revision=1, action="advance"):
        return client.patch(f"{base}/{section}/{code}/{action}", json={"revision": revision})

    for code in ("M1", "M2"):
        assert create("matters", code).status_code == 201
    assert transition("matters", "M1").status_code == 200
    for section in ("deadlines", "deliveries"):
        data = {"matter": "M1"}
        original = create(section, "OLD", **data)
        assert original.status_code == 201
        assert create(section, "OLD", **data).json() == original.json()
        assert create(section, "DUP", **data).status_code == 409
        assert transition(section, "OLD", 2, "cancel").status_code == 409
        cancelled = transition(section, "OLD", action="cancel")
        assert cancelled.status_code == 200
        assert cancelled.json()["stage"] == -1
        assert transition(section, "OLD", action="cancel").json() == cancelled.json()
        assert create(section, "OLD", **data).json() == cancelled.json()
        assert transition("matters", "M1", 2).status_code == 409
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda code: create(section, code, **data), ("A", "B")))
        assert sorted(response.status_code for response in responses) == [201, 409]
        winner = next(r.json()["code"] for r in responses if r.status_code == 201)
        assert create(section, "OTHER", matter="M2").status_code == 201
        assert transition("matters", "M1", 2).status_code == 409
        assert transition(section, winner).status_code == 200
        assert transition(section, winner, 2, "cancel").status_code == 409
    assert transition("matters", "M1", 2).status_code == 200
    reopened, _, _ = workspace("法律")
    for section in ("deadlines", "deliveries"):
        records = reopened.get(f"{base}/{section}").json()["records"]
        assert len(records) == 3
        assert next(r for r in records if r["code"] == "OLD")["stage"] == -1
        assert sorted(r["stage"] for r in records) == [-1, 0, 1]
    assert next(
        r for r in reopened.get(f"{base}/matters").json()["records"] if r["code"] == "M1"
    )["stage"] == 2


@pytest.mark.parametrize("section_id,evidence_key", [("handovers", "evidence_ref"), ("returns", "return_ref")])
def test_asset_rental_receipt_correction(workspace, section_id, evidence_key):
    from concurrent.futures import ThreadPoolExecutor

    client, base, sections = workspace("租赁")
    assert client.post(base + "/assets", json=new_record(sections["assets"])).status_code == 201
    booking = new_record(sections["reservations"], end="2027-05-04")
    assert client.post(base + "/reservations", json=booking).status_code == 201
    url = f"{base}/{section_id}"
    doc = new_record(sections[section_id], "A", **{evidence_key: "E-01"})
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda code: client.post(url, json={**doc, "code": code}), ["A", "B"]))
    assert sorted(r.status_code for r in responses) == [201, 409]
    winner = next(r.json()["code"] for r in responses if r.status_code == 201)
    assert client.post(url, json={**doc, "code": winner}).status_code == 201
    assert client.patch(f"{url}/{winner}/advance", json={"revision": 1}).status_code == 409
    assert client.patch(f"{url}/{winner}/cancel", json={"revision": 2}).status_code == 409
    for _ in range(2):
        assert client.patch(f"{url}/{winner}/cancel", json={"revision": 1}).json()["stage"] == -1
    assert client.post(url, json={**doc, "code": "NEW"}).status_code == 201
    assert client.patch(base + "/reservations/reservations/advance", json={"revision": 1}).status_code == 200
    assert client.patch(f"{url}/NEW/advance", json={"revision": 1}).status_code == 200
    assert client.patch(f"{url}/NEW/cancel", json={"revision": 2}).status_code == 409
    other = "returns" if section_id == "handovers" else "handovers"
    close = base + "/reservations/reservations/advance"
    assert client.patch(close, json={"revision": 2}).status_code == 409
    assert client.post(f"{base}/{other}", json=new_record(sections[other])).status_code == 201
    assert client.patch(f"{base}/{other}/{other}/advance", json={"revision": 1}).status_code == 200
    assert client.patch(close, json={"revision": 2}).status_code == 200
    reopened, _, _ = workspace("租赁")
    rows = reopened.get(url).json()["records"]
    assert sorted(row["stage"] for row in rows) == [-1, 1]


def test_eldercare_handover_after_admission_and_correction(workspace):
    from concurrent.futures import ThreadPoolExecutor

    client, base, sections = workspace("养老护理")

    def create(section, code, **data):
        return client.post(f"{base}/{section}", json=new_record(sections[section], code, **data))

    def transition(section, code, revision=1, action="advance"):
        return client.patch(f"{base}/{section}/{code}/{action}", json={"revision": revision})

    def stay(code):
        return create(
            "stays", code, bed="B1", resident="R1", admission_ref=code,
            start="2030-05-06T08:00:00+08:00", end="2030-05-07T08:00:00+08:00",
        )

    def handover(code, stay_code="S1"):
        return create("handovers", code, stay=stay_code)

    assert create("beds", "B1").status_code == 201
    assert stay("S1").status_code == 201
    assert stay("OVERLAP").status_code == 409
    first = handover("H1")
    assert first.status_code == 201
    assert handover("H1").json() == first.json()
    assert handover("DUP").status_code == 409
    assert transition("handovers", "H1").status_code == 409
    assert transition("stays", "S1", action="cancel").status_code == 409
    assert transition("handovers", "H1", 2, "cancel").status_code == 409
    cancelled = transition("handovers", "H1", action="cancel")
    assert cancelled.status_code == 200 and cancelled.json()["stage"] == -1
    assert transition("handovers", "H1", action="cancel").json() == cancelled.json()
    assert handover("H1").json() == cancelled.json()
    assert transition("stays", "S1").status_code == 200
    assert transition("stays", "S1", 2).status_code == 409
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(pool.map(handover, ("H2", "H3")))
    assert sorted(reply.status_code for reply in replies) == [201, 409]
    winner = next(reply.json()["code"] for reply in replies if reply.status_code == 201)
    assert transition("stays", "S1", 2).status_code == 409
    assert transition("handovers", winner).status_code == 200
    assert transition("handovers", winner, 2, "cancel").status_code == 409
    assert transition("stays", "S1", 2).status_code == 200
    reopened, _, _ = workspace("养老护理")
    rows = reopened.get(base + "/handovers").json()["records"]
    assert {row["code"]: row["stage"] for row in rows} == {"H1": -1, winner: 1}

    assert create(
        "stays", "S2", bed="B1", resident="R1", admission_ref="S2",
        start="2030-05-08T08:00:00+08:00", end="2030-05-09T08:00:00+08:00",
    ).status_code == 201
    assert handover("ERR", "S2").status_code == 201
    assert transition("stays", "S2", action="cancel").status_code == 409
    assert transition("handovers", "ERR", action="cancel").status_code == 200
    assert transition("stays", "S2", action="cancel").status_code == 200
    assert create(
        "stays", "S3", bed="B1", resident="R1", admission_ref="S3",
        start="2030-05-08T08:00:00+08:00", end="2030-05-09T08:00:00+08:00",
    ).status_code == 201
