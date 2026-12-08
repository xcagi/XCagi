"""Construction-family configuration and real persisted record tests."""
from pathlib import Path
import json
import sqlite3
from contextlib import closing

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.mod_sdk import construction_business as business
from app.infrastructure.contracts.industry_package_validator import validate_industry_manifest
from app.mod_sdk.industry_seed import industry_mod_id_for, open_industry_seed_mod_ids

ROOT = Path(__file__).resolve().parents[1]
PACKS = [["建筑工程","construction-engineering-industry"],["工程安装","installation-maintenance-industry"],["房地产","real-estate-development-industry"],["物业","property-management-industry"],["装修设计","interior-design-renovation-industry"],["建材","building-materials-distribution-industry"]]


@pytest.mark.parametrize("industry,mod_id", PACKS)
def test_industry_manifest_and_record_lifecycle(tmp_path, monkeypatch, industry, mod_id):
    path = ROOT / "mods" / "industry" / mod_id / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert not validate_industry_manifest(path)
    assert industry_mod_id_for(industry) == mod_id
    assert mod_id in open_industry_seed_mod_ids()
    from types import SimpleNamespace
    monkeypatch.setattr(business, "get_mod_context", lambda request: SimpleNamespace(mod_id=mod_id))
    monkeypatch.setattr(business, "get_logged_in_user", lambda request: object())
    tenant = ["tenant:1"]
    monkeypatch.setattr(business, "enterprise_intelligence_scope", lambda user: (tenant[0], True))
    monkeypatch.setattr(business, "owner_workspace", lambda mid, owner_id: SimpleNamespace(file_path=lambda name: tmp_path / owner_id.replace(":", "-") / mid / name))
    app = FastAPI()
    business.register_workspace_routes(app, mod_id, path)
    client = TestClient(app)
    prefix = f"/api/mod/{mod_id}/workspace"
    assert client.get(prefix).status_code == 200
    first = manifest["construction_business"]["sections"][0]
    values = {f["key"]: {"date": "2026-12-08", "positive": "1", "money": "10", "percent": "20"}.get(f["type"], "value") for f in first["fields"]}
    endpoint = prefix + "/" + first["id"]
    payload = {"code": "A01", "title": "真实登记测试", "data": values}
    assert client.post(endpoint, json=payload).status_code == 201
    assert client.post(endpoint, json=payload).status_code == 201
    assert len(client.get(endpoint).json()["records"]) == 1
    assert client.patch(endpoint + "/A01/advance", json={"revision": 1}).json()["stage"] == 1
    assert client.patch(endpoint + "/A01/advance", json={"revision": 1}).status_code == 409
    with closing(sqlite3.connect(tmp_path / "tenant-1" / mod_id / "business.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM business_records").fetchone()[0] == 1
    tenant[0] = "tenant:2"
    assert client.get(endpoint).json()["records"] == []
    monkeypatch.setattr(business, "enterprise_intelligence_scope", lambda user: None)
    assert client.get(endpoint).status_code == 403


def test_bad_money_and_cross_record_reference(tmp_path):
    section = {"fields": [{"key": "amount", "label": "金额", "type": "money"}]}
    for value in ("NaN", "Infinity", "-1", "1.001"):
        with pytest.raises(HTTPException):
            business.validate_fields(section, {"amount": value})
    section = {"fields": [{"key": "project", "label": "项目", "type": "text", "ref": "projects"}]}
    with closing(business.connect(tmp_path / "test.db")) as conn:
        with pytest.raises(HTTPException):
            business.check_links(conn, section, {"project": "absent"})


@pytest.mark.parametrize("kind", ["money", "positive", "percent"])
@pytest.mark.parametrize("value", [
    "1e1000000", "-1e1000000", "1e-1000000", "NaN", "sNaN", "Infinity",
    "1000000000000", "-1", "1.0000001",
])
def test_shared_decimal_invalid_values_return_field_error(kind, value):
    section = {"fields": [{"key": "amount", "label": "金额", "type": kind}]}
    with pytest.raises(HTTPException) as error:
        business.validate_fields(section, {"amount": value})
    assert error.value.status_code == 422
    assert error.value.detail == "金额格式或范围不合法"


@pytest.mark.parametrize("kind,value,expected", [
    ("money", "999999999999", "999999999999"), ("money", "1.23", "1.23"),
    ("money", "0", "0"), ("positive", "999999999999", "999999999999"),
    ("positive", "1e-6", "0.000001"), ("percent", "100", "100"),
    ("percent", "0", "0"), ("percent", "1e-6", "0.000001"),
])
def test_shared_decimal_legal_boundaries(kind, value, expected):
    section = {"fields": [{"key": "amount", "label": "金额", "type": kind}]}
    assert business.validate_fields(section, {"amount": value}) == {"amount": expected}


@pytest.mark.parametrize("kind,value", [("money", "1.001"), ("positive", "0"), ("percent", "100.01")])
def test_shared_decimal_original_type_limits(kind, value):
    section = {"fields": [{"key": "amount", "label": "金额", "type": kind}]}
    with pytest.raises(HTTPException) as error:
        business.validate_fields(section, {"amount": value})
    assert error.value.status_code == 422


@pytest.mark.parametrize("section_id,field,valid,data", [
    ("costs", "amount", "12.34", {"project": "P1", "category": "材料", "erp_ref": "PO1"}),
    ("progress", "percent", "25", {"project": "P1", "milestone": "节点", "due": "2026-12-08"}),
])
def test_shared_decimal_http_rejects_overflow_before_writing(
    tmp_path, monkeypatch, section_id, field, valid, data
):
    from types import SimpleNamespace

    mod_id = "construction-engineering-industry"
    path = ROOT / "mods" / "industry" / mod_id / "manifest.json"
    monkeypatch.setattr(business, "get_mod_context", lambda request: SimpleNamespace(mod_id=mod_id))
    monkeypatch.setattr(business, "get_logged_in_user", lambda request: object())
    tenant = ["tenant:1"]
    monkeypatch.setattr(business, "enterprise_intelligence_scope", lambda user: (tenant[0], True))
    monkeypatch.setattr(
        business, "owner_workspace",
        lambda mid, owner_id: SimpleNamespace(
            file_path=lambda name: tmp_path / owner_id.replace(":", "-") / mid / name
        ),
    )
    app = FastAPI()
    business.register_workspace_routes(app, mod_id, path)
    client = TestClient(app)
    prefix = f"/api/mod/{mod_id}/workspace"
    project = {"code": "P1", "title": "测试项目", "data": {
        "site": "工地", "customer_ref": "C1", "start": "2026-12-08", "finish": "2026-12-09",
    }}
    assert client.post(prefix + "/projects", json=project).status_code == 201
    endpoint = prefix + "/" + section_id
    for value in ("1e1000000", "-1e1000000"):
        response = client.post(endpoint, json={
            "code": "A1", "title": "测试登记", "data": {**data, field: value},
        })
        assert response.status_code == 422
        assert "格式或范围不合法" in response.json()["detail"]
    assert client.get(endpoint).json()["records"] == []
    with closing(sqlite3.connect(tmp_path / "tenant-1" / mod_id / "business.db")) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM business_records WHERE section=?", (section_id,),
        ).fetchone()[0] == 0
    payload = {"code": "A1", "title": "测试登记", "data": {**data, field: valid}}
    assert client.post(endpoint, json=payload).status_code == 201
    assert len(client.get(endpoint).json()["records"]) == 1
    tenant[0] = "tenant:2"
    assert client.get(endpoint).json()["records"] == []
