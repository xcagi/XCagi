"""Exercise the real tenant row, owned original, Office parser and public HTTP response."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from docx import Document
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.fastapi_routes.sales_contract_api import router
from app.infrastructure.auth.dependencies import get_logged_in_user


@pytest.fixture
def contract_preview(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    principal = SimpleNamespace(tenant_id=7)
    engine = create_engine(f"sqlite:///{tmp_path / 'templates.db'}")
    path = tmp_path / "tenants" / "7" / "template_library" / "contract.docx"
    path.parent.mkdir(parents=True)
    document = Document()
    table = document.add_table(rows=2, cols=2)
    for row, values in zip(table.rows, (("SKU", "数量"), ("real-917", "13")), strict=True):
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value
    document.save(path)
    other_type = tmp_path / "tenants/9/template_library/prices.docx"
    other_type.parent.mkdir(parents=True)
    document.save(other_type)
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE templates(id INTEGER, tenant_id INTEGER, template_key TEXT, "
            "template_name TEXT, template_type TEXT, original_file_path TEXT, analyzed_data TEXT, "
            "editable_config TEXT, zone_config TEXT, merged_cells_config TEXT, style_config TEXT, "
            "business_rules TEXT, is_active INTEGER)"
        )
        conn.exec_driver_sql(
            "INSERT INTO templates(id,tenant_id,original_file_path,is_active,template_type,template_name) "
            "VALUES (?,?,?,?,?,?)",
            [
                (19, 7, str(path), 1, "sales_contract_docx", "合同模板"),
                (20, 7, str(path), 0, "sales_contract_docx", "停用模板"),
                (21, 8, str(path), 1, "sales_contract_docx", "错误归属"),
                (22, 7, str(path), 1, "price_list_docx", "价格表"),
                (23, 9, str(other_type), 1, "price_list_docx", "仅有价格表"),
            ],
        )

    @contextmanager
    def db():
        with Session(engine) as session:
            yield session

    monkeypatch.setattr("app.db.session.get_db", db)
    from app.application.template_app_service import TemplateApplicationService
    from app.infrastructure.templates.template_store_impl import FileSystemTemplateStore

    store = FileSystemTemplateStore(str(tmp_path))
    service = TemplateApplicationService(template_service=store)
    monkeypatch.setattr(
        "app.application.template_app_service.get_template_app_service", lambda: service
    )
    monkeypatch.setattr(
        "app.infrastructure.templates.tenant_scope.ensure_templates_tenant_column", lambda: None
    )
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        yield app, client, principal, path
    engine.dispose()


def test_preview_uses_selected_tenant_docx(contract_preview):
    app, client, user, path = contract_preview
    url = "/api/sales-contract/template-preview"
    assert client.get("/api/sales-contract/templates").status_code == 401
    assert client.get(url, params={"template_id": "db:19"}).status_code == 401
    app.dependency_overrides[get_logged_in_user] = lambda: user
    listed = client.get("/api/sales-contract/templates")
    assert listed.status_code == 200
    options = listed.json()["data"]
    assert [(row["id"], row["label"], row["is_default"]) for row in options] == [
        ("db:19", "合同模板", True)
    ]
    response = client.get(url, params={"template_id": options[0]["id"]})
    assert response.status_code == 200
    assert response.json()["data"] == {
        "success": True,
        "template_hint": "db:19",
        "headers": ["SKU", "数量"],
        "sample_rows": [{"SKU": "real-917", "数量": "13"}],
    }
    assert client.get(url, params={"slug": "db:19"}).json() == response.json()
    assert client.get(url).json() == response.json()
    assert client.get(url, params={"slug": "sales_contract_default"}).json() == response.json()
    for key in ("db:20", "db:22", "missing", "db:9223372036854775808"):
        assert client.get(url, params={"template_id": key}).status_code == 404
    assert client.get(url, params={"template_id": "db:19", "slug": "db:20"}).status_code == 422
    user.tenant_id = 8
    assert client.get("/api/sales-contract/templates").json()["data"] == []
    assert client.get(url).status_code == 409
    assert client.get(url, params={"template_id": "db:19"}).status_code == 404
    assert client.get(url, params={"template_id": "db:21"}).status_code == 422
    user.tenant_id = 9
    assert client.get("/api/sales-contract/templates").json()["data"] == []
    assert client.get(url, params={"template_id": "db:23"}).status_code == 404
    user.tenant_id = 7
    merged = Document()
    row = merged.add_table(rows=1, cols=2).rows[0]
    row.cells[0].merge(row.cells[1]).text = "合同标题"
    merged.save(path)
    assert client.get(url, params={"template_id": "db:19"}).status_code == 422
    path.write_bytes(b"unreadable file")
    assert client.get(url, params={"template_id": "db:19"}).status_code == 422
    path.unlink()
    assert client.get(url, params={"template_id": "db:19"}).status_code == 404
