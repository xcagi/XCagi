"""Verify six industry route contracts and reject forged tenant/industry inputs."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.mod_sdk import manufacturing_industry as sdk


@pytest.mark.parametrize(
    ("mod_id", "operations"),
    [
        ("chemical-materials-industry", {"batch-evidence", "evidence-gaps", "material-plan"}),
        ("food-beverage-industry", {"batch-evidence", "evidence-gaps", "material-plan", "expiry-candidates"}),
        ("textile-apparel-industry", {"variant-plan", "material-plan"}),
        ("pharma-medical-industry", {"batch-evidence", "evidence-gaps", "expiry-candidates"}),
        ("packaging-printing-industry", {"production-estimate", "delivery-cost-review"}),
        ("home-furniture-industry", {"material-estimate"}),
    ],
)
def test_distinct_routes(mod_id, operations):
    app = FastAPI()
    sdk.register_industry_manufacturing_routes(app, mod_id)
    prefix = f"/api/mod/{mod_id}/"
    paths = app.openapi()["paths"]
    assert {path.removeprefix(prefix) for path in paths if path.startswith(prefix)} == operations


def test_route_requires_permission_and_tenant():
    app = FastAPI()
    sdk.register_industry_manufacturing_routes(app, "textile-apparel-industry")
    client = TestClient(app)
    path = "/api/mod/textile-apparel-industry/variant-plan"
    body = {"style": "S1", "variants": [{"color": "RED", "size": "L", "quantity": 2}]}

    def deny():
        raise HTTPException(403)

    app.dependency_overrides[sdk._require_business_read] = deny
    assert client.post(path, json=body).status_code == 403
    app.dependency_overrides[sdk._require_business_read] = lambda: SimpleNamespace(tenant_id=None)
    assert client.post(path, json=body).status_code == 403
    app.dependency_overrides[sdk._require_business_read] = lambda: SimpleNamespace(tenant_id=7)
    response = client.post(path, json=body)
    assert response.status_code == 200
    assert response.json()["committed"] is False
    assert response.json()["data"][0]["sku"] == "S1-RED-L"


def test_batch_read_uses_authenticated_tenant(monkeypatch):
    seen = []

    def read_batch_evidence(*, tenant_id, product_id, batch_no):
        seen.append((tenant_id, product_id, batch_no))
        return {"movements": []}

    monkeypatch.setattr(sdk, "read_batch_evidence", read_batch_evidence)
    app = FastAPI()
    sdk.register_industry_manufacturing_routes(app, "food-beverage-industry")
    app.dependency_overrides[sdk._require_business_read] = lambda: SimpleNamespace(tenant_id=7)
    client = TestClient(app)
    base = "/api/mod/food-beverage-industry"
    response = client.get(base + "/batch-evidence", params={"product_id": 1, "batch_no": "B1", "tenant_id": 999})
    assert response.status_code == 200
    assert seen == [(7, 1, "B1")]
    assert client.post(base + "/evidence-gaps", json={"industry": "medical", "as_of": "2026-12-08", "evidence": {}}).status_code == 422
    assert client.post(base + "/expiry-candidates", json={"tenant_id": 999, "as_of": "2099-12-08"}).status_code == 422



def test_print_review_reads_owner_delivery_without_writing(monkeypatch, tmp_path):
    from app.mod_sdk.industry_handover import transaction

    path = tmp_path / "handovers.db"
    app = FastAPI()
    sdk.register_industry_manufacturing_routes(app, "packaging-printing-industry")
    app.dependency_overrides[sdk._require_business_read] = lambda: SimpleNamespace(tenant_id=7)
    monkeypatch.setattr(sdk, "get_mod_context", lambda req: SimpleNamespace(mod_id="packaging-printing-industry"))
    monkeypatch.setattr(sdk, "enterprise_intelligence_scope", lambda user: ("owner-7", True))
    def workspace(mod_id, *, owner_id):
        assert (mod_id, owner_id) == ("packaging-printing-industry", "owner-7")
        return SimpleNamespace(file_path=lambda name: path)
    monkeypatch.setattr(sdk, "owner_workspace", workspace)
    client = TestClient(app)
    url = "/api/mod/packaging-printing-industry/delivery-cost-review"
    body = dict(handover_code="H1", source_ref="P1", planned_cost="100",
                actual_cost="110.25", cost_evidence_ref="C1")
    assert client.post(url, json=body).status_code == 404
    assert not path.exists()
    with transaction(path) as conn:
        conn.execute("INSERT INTO dispatch(code,subject,source_ref,receiver,expected,unit) VALUES(?,?,?,?,?,?)",
                     ("H1", "B1", "P1", "C1", 100000, "册"))
    assert client.post(url, json=body).status_code == 422
    with transaction(path) as conn:
        conn.execute("INSERT INTO receipt(dispatch,code,evidence,accepted,rejected,reason) VALUES(?,?,?,?,?,?)",
                     ("H1", "R1", "E1", 100000, 0, ""))
    before = path.read_bytes()
    response = client.post(url, json=body)
    assert response.status_code == 200
    assert response.json()["data"]["recorded_accepted"] == "100"
    assert response.json()["committed"] is False
    for changes in ({"source_ref": "wrong"}, {"revision": 1}, {"delivery": {}}):
        assert client.post(url, json={**body, **changes}).status_code == 422
    assert path.read_bytes() == before
    monkeypatch.setattr(sdk, "enterprise_intelligence_scope", lambda user: ("owner-7", False))
    assert client.post(url, json=body).status_code == 403
    monkeypatch.setattr(sdk, "enterprise_intelligence_scope", lambda user: ("owner-7", True))
    monkeypatch.setattr(sdk, "get_mod_context", lambda req: SimpleNamespace(mod_id="wrong"))
    assert client.post(url, json=body).status_code == 403
