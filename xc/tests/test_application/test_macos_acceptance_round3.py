from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from reportlab.pdfgen import canvas

from app.application.agent_orchestrator import InMemoryAgentRunRepository
from app.application.dataset_rag_app_service import DatasetRagApplicationService
from app.application.order_webhook_registry import list_webhooks
from app.fastapi_routes import knowledge_v1
from app.infrastructure.auth import business_scope_gate
from app.services import reconciliation_scheduler
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def test_reconciliation_state_stays_in_user_data(monkeypatch, tmp_path: Path) -> None:
    data = str(tmp_path / "userdata")
    monkeypatch.setattr("app.utils.path_io.path_utils.get_data_dir", lambda: data)

    def snap(_start, end):
        row = {"period_start": "s", "orders": [], "totals": {}, "anomalies": []}
        row["period_end"] = end.isoformat()
        return row

    monkeypatch.setattr(reconciliation_scheduler, "compute_fhd_period_snapshot", snap)
    assert reconciliation_scheduler.run_reconciliation_full_cycle()["success"] is True
    state = tmp_path / "userdata" / "reconciliation_state.json"
    assert state.is_file() and "XCAGI.app" not in str(state)


def test_dataset_query_returns_only_the_signed_in_tenants_sources(
    monkeypatch, tmp_path, trusted_actor, local_tools
):
    service = DatasetRagApplicationService(
        storage_path=tmp_path / "datasets.json",
        rebuild_workers_enabled=False,
        vector_index_backend_name="none",
    )
    repo = InMemoryAgentRunRepository()
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository", lambda: repo
    )
    monkeypatch.setattr(
        "app.application.dataset_rag_app_service.get_dataset_rag_app_service", lambda: service
    )
    actors = [trusted_actor(tenant_id=i, permissions=["dataset.read"]) for i in (1, 2)]
    for actor in actors:
        assert service.ingest_document(
            dataset_id="docs",
            tenant_id=str(actor.tenant_id),
            text="shared handbook",
            source=f"tenant-{actor.tenant_id}",
        )["success"]
    app = FastAPI()
    app.include_router(knowledge_v1.router)
    with TestClient(app) as client:
        for actor in actors:
            response = client.post(
                "/api/knowledge/v1/datasets/docs/query",
                headers=actor.headers,
                json={"query": "handbook", "include_answer": False},
            )
            result = response.json()
            assert response.status_code == 200 and result["success"], result
            assert [row["source"] for row in result["chunks"]] == [f"tenant-{actor.tenant_id}"]


def test_order_webhooks_are_listed_for_one_tenant(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "app.application.order_webhook_registry.get_data_dir", lambda: str(tmp_path)
    )
    raw = (
        '{"tenants":{"1":[{"url":"https://one.example/h"}],"2":[{"url":"https://two.example/h"}]}}'
    )
    (tmp_path / "order_webhooks.json").write_text(raw, encoding="utf-8")
    assert list_webhooks(1) == [{"url": "https://one.example/h"}]
    assert list_webhooks(9) == []


def test_label_products_allow_enterprise_tenant(monkeypatch) -> None:
    from app.fastapi_routes.print_routes import router

    monkeypatch.setattr(business_scope_gate, "resolve_product_sku", lambda: "enterprise")
    user = SimpleNamespace(id=7, tenant_id=11, role="user", tier="enterprise")
    denied = SimpleNamespace(id=7, tenant_id=None, role="user", tier="enterprise")
    monkeypatch.setattr(
        "app.application.facades.session_facade.get_auth_service",
        lambda: SimpleNamespace(has_permission=lambda _u, code: code == "print.label"),
    )
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app, raise_server_exceptions=False)
    monkeypatch.setattr(business_scope_gate, "resolve_session_user", lambda _r: denied)
    blocked = client.get("/api/print/label-jobs/products")
    assert blocked.status_code == 403 and "租户" in blocked.text
    monkeypatch.setattr(business_scope_gate, "resolve_session_user", lambda _r: user)
    assert client.get("/api/print/label-jobs/products").status_code != 403


def test_shipment_create_submits_the_unit_without_claiming_a_record_id(monkeypatch) -> None:
    from unittest.mock import Mock

    from app.domain.shared_services.tools_workflow_shipments_docs import (
        _registered_router_business_event,
    )

    # This adapter test inspects the submitted message; the SQL issuance and
    # concurrent workbench readback are exercised by test_shipment_creation_receipt.
    monkeypatch.setattr(
        "app.infrastructure.persistence.shipment_creation_receipt.admit_shipment_creation",
        lambda *args: None,
    )
    publish = Mock(return_value=True)
    monkeypatch.setattr("app.neuro_bus.application_neuro_bridge.publish_neuro_event", publish)
    result = _registered_router_business_event(
        "shipment_create",
        {"unit_name": "MAC验收出货客户", "items": [{"product_name": "Paint", "quantity_kg": 2}]},
        {"task_id": "task-7"},
        "admin",
        "",
    )
    assert result["published"] is True and result["record_id"] is None
    assert result["delivery_status"] == "queued"
    assert publish.call_args.args[1]["unit_name"] == "MAC验收出货客户"
    assert publish.call_args.args[1]["task_id"] == "task-7"


def test_pdf_full_read_writes_requested_json(tmp_path: Path) -> None:
    pdf = tmp_path / "note.pdf"
    sheet = canvas.Canvas(str(pdf))
    sheet.drawString(72, 720, "SUNBIRD box 24")
    sheet.save()
    out = tmp_path / "outputs" / "pdf-read.json"
    rel = "mods/_employees/pdf-full-read-employee/backend/vendor/pdf_full_read/convert.py"
    path = Path(__file__).resolve().parents[2] / rel
    spec = importlib.util.spec_from_file_location("pdf_full_read_convert_round3", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    spec_json = {"default_output_relpath": "t.txt", "default_meta_relpath": "m.json"}
    asyncio.run(
        module.convert_file(pdf, out, template_path=None, payload={}, ctx={}, rule_spec=spec_json)
    )
    assert "SUNBIRD" in out.read_text(encoding="utf-8")
