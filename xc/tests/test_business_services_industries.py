"""Exercise the eight service-industry Mods through their packaged FastAPI entry points."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fixtures.industry_entry import installed_entry

from app.infrastructure.auth import dependencies
from app.infrastructure.contracts.industry_package_validator import validate_industry_manifest
from app.infrastructure.mods.mod_auth import ModContext
from app.mod_sdk import construction_business, owner_workspace
from app.mod_sdk.industry_seed import industry_mod_id_for, open_industry_seed_mod_ids

ROOT = Path(__file__).resolve().parents[1]
INDUSTRIES = ("企业服务", "咨询", "财税", "法律", "人力资源", "金融", "租赁", "会展")


@pytest.fixture
def open_workspace(tmp_path, monkeypatch):
    # Session resolution and the enterprise-directory lookup are the host boundary.
    user = SimpleNamespace(id=10, is_active=True, tenant_id=1, is_owner=True)
    monkeypatch.setattr(dependencies, "resolve_session_user", lambda request: user)
    monkeypatch.setattr(construction_business, "enterprise_intelligence_scope",
                        lambda actor: (f"tenant:{actor.tenant_id}", actor.is_owner))
    monkeypatch.setattr(owner_workspace, "workspace_root", lambda: tmp_path)

    def open_mod(industry):
        mod_id = industry_mod_id_for(industry)
        assert mod_id in open_industry_seed_mod_ids()
        root = ROOT / "mods" / "industry" / mod_id
        assert not validate_industry_manifest(root / "manifest.json")
        blueprints = installed_entry(root, mod_id)
        app = FastAPI()

        @app.middleware("http")
        async def context(request, call_next):
            request.state.mod_context = ModContext(mod_id=mod_id)
            return await call_next(request)

        blueprints.register_fastapi_routes(app, mod_id)
        client = TestClient(app)
        base = f"/api/mod/{mod_id}/workspace"
        return client, base, user

    return open_mod


def payload(section):
    data = {}
    for field in section["fields"]:
        value = {"positive": "2", "date": "2027-01-10", "datetime": "2027-01-10T10:00:00+08:00"}.get(field["type"], "REF")
        if field.get("ref"):
            value = field["ref"]
        if field["key"] == section.get("period", {}).get("end"):
            value = "2027-01-10T16:00:00+08:00" if field["type"] == "datetime" else "2027-01-12"
        data[field["key"]] = value
    return {"code": section["id"], "title": section["label"], "data": data}


@pytest.mark.parametrize("industry", INDUSTRIES)
def test_industry_records_close_with_completed_evidence(open_workspace, industry):
    client, base, user = open_workspace(industry)
    sections = client.get(base).json()["sections"]
    for section in sections:
        endpoint = f"{base}/{section['id']}"
        doc = payload(section)
        if linked := next((f for f in section["fields"] if f.get("ref")), None):
            invalid = {**doc, "data": {**doc["data"], linked["key"]: "missing"}}
            assert client.post(endpoint, json=invalid).status_code == 422
        assert client.post(endpoint, json=doc).status_code == 201
        assert client.post(endpoint, json=doc).status_code == 201
        assert len(client.get(endpoint).json()["records"]) == 1
        if linked:
            params = {"ref_field": linked["key"], "ref_code": doc["data"][linked["key"]]}
            assert [r["code"] for r in client.get(endpoint, params=params).json()["records"]] == [doc["code"]]
            assert client.get(endpoint, params={**params, "ref_code": "missing"}).json()["records"] == []

    for section in sections:
        endpoint = f"{base}/{section['id']}/{section['id']}/advance"
        if section.get("complete_with"):
            # Move to the penultimate stage and try to close with outstanding evidence.
            for revision in range(1, len(section["states"]) - 1):
                assert client.patch(endpoint, json={"revision": revision}).status_code == 200
            assert client.patch(endpoint, json={"revision": len(section["states"]) - 1}).status_code == 409

    for section in reversed(sections):
        endpoint = f"{base}/{section['id']}"
        row = client.get(endpoint).json()["records"][0]
        for revision in range(row["revision"], len(section["states"])):
            res = client.patch(endpoint + "/" + row["code"] + "/advance", json={"revision": revision})
            assert res.status_code == 200, res.text
        assert client.patch(endpoint + "/" + row["code"] + "/advance", json={"revision": 1}).status_code == 409

    # The SQLite data survives building a new application instance. A duplicate retry
    # after its parent closes remains a success, while another new child is refused.
    reopened, base, _ = open_workspace(industry)
    for section in sections:
        endpoint = f"{base}/{section['id']}"
        assert reopened.get(endpoint).json()["records"][0]["stage"] == len(section["states"]) - 1
        assert reopened.post(endpoint, json=payload(section)).status_code == 201
        if any(f.get("requires_open") for f in section["fields"]):
            assert reopened.post(endpoint, json={**payload(section), "code": "late-child"}).status_code == 409
    user.tenant_id = 2
    assert reopened.get(base + "/" + sections[0]["id"]).json()["records"] == []
    user.is_owner = False
    assert reopened.get(base).status_code == 403


@pytest.mark.parametrize("industry", ["租赁", "会展"])
def test_exclusive_resource_period_under_concurrent_writes(open_workspace, industry):
    client, base, _ = open_workspace(industry)
    resource, booking = client.get(base).json()["sections"][:2]
    resources = f"{base}/{resource['id']}"
    endpoint = f"{base}/{booking['id']}"
    assert client.post(resources, json=payload(resource)).status_code == 201
    doc = payload(booking)
    bad_period = {**doc["data"], "end": doc["data"]["start"]}
    assert client.post(endpoint, json={**doc, "data": bad_period}).status_code == 422

    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda code: client.post(endpoint, json={**doc, "code": code}), ["A", "B"]))
    assert sorted(r.status_code for r in responses) == [201, 409]
    winner = next(r.json()["code"] for r in responses if r.status_code == 201)
    assert client.post(endpoint, json={**doc, "code": winner}).status_code == 201
    assert len(client.get(endpoint).json()["records"]) == 1
    end = "2027-01-10T19:00:00+08:00" if industry == "会展" else "2027-01-15"
    next_period = {**doc["data"], "start": doc["data"]["end"], "end": end}
    if industry == "会展":
        equivalent = {**doc["data"], "start": "2027-01-10T02:00:00Z", "end": "2027-01-10T08:00:00Z"}
        assert client.post(endpoint, json={**doc, "data": equivalent, "code": winner}).status_code == 201
        assert client.post(endpoint, json={**doc, "data": equivalent, "code": "DUP"}).status_code == 409
        naive = {**doc["data"], "start": "2027-01-10T10:00:00"}
        assert client.post(endpoint, json={**doc, "data": naive}).status_code == 422
    assert client.post(endpoint, json={**doc, "code": "NEXT", "data": next_period}).status_code == 201

    assert client.post(resources, json={**payload(resource), "code": "OTHER"}).status_code == 201
    other = {**doc["data"], booking["period"]["exclusive_resource"]: "OTHER"}
    assert client.post(endpoint, json={**doc, "code": "OTHER", "data": other}).status_code == 201

    cancel = f"{endpoint}/{winner}/cancel"
    for _ in range(2):
        response = client.patch(cancel, json={"revision": 1})
        assert response.status_code == 200
        assert response.json()["stage"] == -1
    assert client.patch(f"{endpoint}/{winner}/advance", json={"revision": 2}).status_code == 409
    assert client.post(endpoint, json={**doc, "code": "REBOOK"}).status_code == 201

    child = client.get(base).json()["sections"][2]
    child_doc = payload(child)
    key = next(f["key"] for f in child["fields"] if f.get("ref") == booking["id"])
    child_endpoint = f"{base}/{child['id']}"
    child_doc["data"][key] = winner
    assert client.post(child_endpoint, json=child_doc).status_code == 409
    child_doc["data"][key] = "REBOOK"
    assert client.post(child_endpoint, json=child_doc).status_code == 201
    assert client.patch(f"{endpoint}/REBOOK/cancel", json={"revision": 1}).status_code == 409


def test_hr_application_and_outcome_correction(open_workspace):
    client, base, user = open_workspace("人力资源")
    req, application, outcome = client.get(base).json()["sections"]
    req_url, app_url, outcome_url = (f"{base}/{s['id']}" for s in (req, application, outcome))

    def advance(url, code, revision):
        return client.patch(f"{url}/{code}/advance", json={"revision": revision}).status_code

    def cancel(url, code, revision):
        return client.patch(f"{url}/{code}/cancel", json={"revision": revision}).status_code

    assert client.post(req_url, json=payload(req)).status_code == 201
    assert client.post(req_url, json={**payload(req), "code": "OTHER"}).status_code == 201
    doc = payload(application)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(
            lambda code: client.post(app_url, json={**doc, "code": code}), ["A", "B"]
        ))
    assert sorted(r.status_code for r in responses) == [201, 409]
    winner = next(r.json()["code"] for r in responses if r.status_code == 201)
    assert client.post(app_url, json={**doc, "code": winner}).status_code == 201
    other = {**doc, "code": "OTHER-APP", "data": {**doc["data"], "requisition": "OTHER"}}
    assert client.post(app_url, json=other).status_code == 201

    evidence = payload(outcome)
    evidence["data"]["application"] = winner
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(
            lambda code: client.post(outcome_url, json={**evidence, "code": code}), ["X", "Y"]
        ))
    assert sorted(r.status_code for r in responses) == [201, 409]
    receipt = next(r.json()["code"] for r in responses if r.status_code == 201)
    assert cancel(app_url, winner, 1) == 409
    assert cancel(outcome_url, receipt, 2) == 409
    assert cancel(outcome_url, receipt, 1) == 200
    assert cancel(outcome_url, receipt, 1) == 200
    assert advance(outcome_url, receipt, 2) == 409
    assert cancel(app_url, winner, 1) == 200
    assert client.post(outcome_url, json={**evidence, "code": "ORPHAN"}).status_code == 409

    assert client.post(app_url, json={**doc, "code": "REBUILD"}).status_code == 201
    assert advance(app_url, "REBUILD", 1) == 200
    assert cancel(app_url, "REBUILD", 2) == 409
    assert advance(app_url, "REBUILD", 2) == 409
    evidence["data"]["application"] = "REBUILD"
    assert client.post(outcome_url, json={**evidence, "code": "FINAL"}).status_code == 201
    assert advance(outcome_url, "FINAL", 1) == 200
    assert cancel(outcome_url, "FINAL", 2) == 409
    assert advance(app_url, "REBUILD", 2) == 200
    assert advance(req_url, req["id"], 1) == 200
    assert advance(req_url, req["id"], 2) == 200

    reopened, _, _ = open_workspace("人力资源")
    rows = reopened.get(app_url).json()["records"]
    assert {r["code"]: r["stage"] for r in rows} == {winner: -1, "OTHER-APP": 0, "REBUILD": 2}
    assert {r["code"]: r["stage"] for r in reopened.get(outcome_url).json()["records"]} == {
        receipt: -1, "FINAL": 1,
    }
    user.tenant_id = 2
    assert reopened.get(app_url).json()["records"] == []
    user.is_owner = False
    assert reopened.get(base).status_code == 403


def test_financial_insurance_evidence_correction(open_workspace):
    client, base, user = open_workspace("金融")
    case, material, receipt = client.get(base).json()["sections"]
    case_url = f"{base}/{case['id']}"
    assert client.post(case_url, json=payload(case)).status_code == 201
    assert client.post(case_url, json={**payload(case), "code": "OTHER"}).status_code == 201
    assert client.patch(f"{case_url}/cases/advance", json={"revision": 1}).status_code == 200
    assert client.patch(f"{case_url}/cases/advance", json={"revision": 2}).status_code == 409

    for section, scope_key in ((material, "category"), (receipt, "institution")):
        url = f"{base}/{section['id']}"
        doc = payload(section)
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(
                lambda code: client.post(url, json={**doc, "code": code}), ["A", "B"]
            ))
        assert sorted(r.status_code for r in responses) == [201, 409]
        winner = next(r.json()["code"] for r in responses if r.status_code == 201)
        assert client.post(url, json={**doc, "code": winner}).status_code == 201
        other = {**doc, "code": "OTHER-CASE", "data": {**doc["data"], "case": "OTHER"}}
        assert client.post(url, json=other).status_code == 201
        scoped = {**doc, "code": "OTHER-SCOPE",
                  "data": {**doc["data"], scope_key: "DISTINCT"}}
        assert client.post(url, json=scoped).status_code == 201
        assert client.patch(f"{url}/OTHER-SCOPE/cancel", json={"revision": 1}).status_code == 200

        cancel = f"{url}/{winner}/cancel"
        assert client.patch(cancel, json={"revision": 2}).status_code == 409
        for _ in range(2):
            response = client.patch(cancel, json={"revision": 1})
            assert response.status_code == 200
            assert response.json()["stage"] == -1
        assert client.patch(f"{url}/{winner}/advance", json={"revision": 2}).status_code == 409
        assert client.patch(f"{case_url}/cases/advance", json={"revision": 2}).status_code == 409
        assert client.post(url, json={**doc, "code": "FINAL"}).status_code == 201
        assert client.patch(f"{url}/FINAL/advance", json={"revision": 1}).status_code == 200
        assert client.patch(f"{url}/FINAL/cancel", json={"revision": 2}).status_code == 409

    assert client.patch(f"{case_url}/cases/advance", json={"revision": 2}).status_code == 200
    reopened, _, _ = open_workspace("金融")
    for section in (material, receipt):
        url = f"{base}/{section['id']}"
        rows = reopened.get(url).json()["records"]
        stages = {row["code"]: row["stage"] for row in rows}
        assert stages["FINAL"] == 1 and stages["OTHER-SCOPE"] == -1
        assert stages["OTHER-CASE"] == 0
        assert sum(row["stage"] == -1 for row in rows) == 2
        assert reopened.post(url, json={**payload(section), "code": "LATE"}).status_code == 409
        assert reopened.post(url, json={**payload(section), "code": "FINAL"}).status_code == 201
    user.tenant_id = 2
    assert reopened.get(case_url).json()["records"] == []
    assert reopened.get(f"{base}/{receipt['id']}").json()["records"] == []
    user.is_owner = False
    assert reopened.get(base).status_code == 403
