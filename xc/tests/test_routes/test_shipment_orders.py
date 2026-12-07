"""shipment_orders 路由测试 — 覆盖出货单 CRUD、搜索、批量生成、打印等。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fastapi_routes import shipment_orders
from app.infrastructure.tenant_scope import tenant_scope
from app.utils.path_io.path_utils import get_shipment_output_dir
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture(autouse=True)
def _legacy_scope():
    with tenant_scope(None):
        yield


@pytest.fixture
def client(trusted_actor) -> TestClient:
    app = FastAPI()
    app.include_router(shipment_orders.router)
    actor = trusted_actor(tenant_id=None, role="admin", tier="admin")
    return TestClient(
        app,
        raise_server_exceptions=False,
        headers={**actor.headers, "Idempotency-Key": actor.session_id},
    )


def _assert_approval_scope_required(response):
    assert response.status_code == 403, response.text
    receipt = response.json()
    assert receipt["success"] is False
    assert receipt["error_code"] == "approval_scope_required"
    assert receipt["execution_status"] == "not_started"
    assert receipt["execution_accepted"] is False


@pytest.fixture(autouse=True)
def _mock_svc(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """默认 mock shipment application service。"""
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    Path(get_shipment_output_dir()).mkdir(parents=True, exist_ok=True)
    mock = MagicMock()
    with patch.object(shipment_orders, "_svc", return_value=mock):
        yield mock


# next_number


class TestOrdersNextNumber:
    @pytest.mark.parametrize(
        "path",
        ["/orders/next_number", "/api/orders/next_number", "/api/shipment/orders/next_number"],
    )
    def test_shared_reservation(self, client, path, _mock_svc):
        reserve = _mock_svc.reserve_order_number
        reserve.return_value = {"order_number": "26-10-00006B", "sequence": 6}
        response = client.get(path, params={"suffix": "B"})
        assert response.status_code == 200
        assert response.json()["data"] == reserve.return_value
        reserve.assert_called_once_with("B")

    def test_allocation_failure(self, client, _mock_svc):
        _mock_svc.reserve_order_number.side_effect = OSError("disk")
        response = client.get("/orders/next_number")
        assert response.status_code == 503
        assert "取号失败" in response.json()["detail"]


# shipment generate


class TestShipmentGenerate:
    def test_requires_approval_scope(self, client: TestClient, _mock_svc: MagicMock, local_tools):
        r = client.post(
            "/api/shipment/generate",
            json={"unit_name": "测试单位", "products": [{"name": "A", "qty": 1}]},
        )
        _assert_approval_scope_required(r)
        _mock_svc.generate_shipment_document.assert_not_called()

    def test_empty_unit_name(self, client: TestClient, _mock_svc: MagicMock):
        r = client.post("/api/shipment/generate", json={"unit_name": "", "products": []})
        assert r.status_code == 400

    def test_empty_products(self, client: TestClient, _mock_svc: MagicMock):
        r = client.post("/api/shipment/generate", json={"unit_name": "单位", "products": []})
        assert r.status_code == 400


class TestShipmentGenerateBatch:
    @pytest.mark.parametrize(
        "entry",
        [
            {"unit_name": "A", "products": [{"name": "X"}]},
            "not_a_dict",
            {"products": [{"name": "X"}]},
            {"unit_name": "A"},
        ],
    )
    def test_requires_approval_scope(self, client, _mock_svc, local_tools, entry):
        r = client.post("/api/shipment/generate-batch", json={"shipments": [entry]})
        _assert_approval_scope_required(r)
        _mock_svc.generate_shipment_document.assert_not_called()

    def test_empty_shipments(self, client: TestClient, _mock_svc: MagicMock):
        r = client.post("/api/shipment/generate-batch", json={"shipments": []})
        assert r.status_code == 400


class TestShipmentPrint:
    def test_empty_file_path(self, client: TestClient, _mock_svc: MagicMock):
        r = client.post("/api/shipment/print", json={})
        assert r.status_code == 400

    def test_file_not_found(self, client: TestClient, _mock_svc: MagicMock):
        r = client.post("/api/shipment/print", json={"file_path": "/nonexistent/file.xlsx"})
        assert r.status_code == 404

    @pytest.mark.parametrize("params", [{"order_id": 1}, {}])
    def test_requires_approval_scope(self, client, _mock_svc, local_tools, params):
        test_file = Path(get_shipment_output_dir()) / "test.xlsx"
        test_file.write_bytes(b"fake")
        r = client.post("/api/shipment/print", json={"file_path": str(test_file), **params})
        _assert_approval_scope_required(r)
        _mock_svc.mark_as_printed.assert_not_called()

    def test_invalid_order_id(self, client: TestClient, _mock_svc: MagicMock, tmp_path):
        test_file = Path(get_shipment_output_dir()) / "test.xlsx"
        test_file.write_bytes(b"fake")
        r = client.post(
            "/api/shipment/print", json={"file_path": str(test_file), "order_id": "abc"}
        )
        assert r.status_code == 400

    def test_rejects_existing_file_outside_shipment_outputs(
        self, client: TestClient, _mock_svc: MagicMock, tmp_path
    ):
        outside = tmp_path / "outside.xlsx"
        outside.write_bytes(b"private")
        r = client.post("/api/shipment/print", json={"file_path": str(outside)})
        assert r.status_code == 404


class TestShipmentDownload:
    def test_unicode_download_stays_inside_outputs(self, client: TestClient, tmp_path):
        outputs = Path(get_shipment_output_dir())
        from openpyxl import load_workbook

        from app.infrastructure.documents.shipment_resources import (
            load_legacy_shipment_document_generator,
        )

        legacy = load_legacy_shipment_document_generator(caller_file=__file__)
        generator = legacy.ShipmentDocumentGenerator(
            db_path=str(tmp_path / "db.sqlite"), output_dir=str(outputs)
        )
        template = Path(__file__).parents[1] / "fixtures/shipment_elt/闭环测试_送货单模板.xlsx"
        doc = generator.generate_document(
            "",
            {
                "date": "2026-08-01",
                "products": [
                    {
                        "name": "验收清漆",
                        "model_number": "RX",
                        "quantity_tins": 2,
                        "tin_spec": 25,
                        "quantity_kg": 50,
                        "unit_price": 18,
                        "amount": 900,
                    }
                ],
            },
            purchase_unit=legacy.PurchaseUnitInfo(name="验收客户"),
            template_name=str(template),
            custom_order_number="ACCEPT-42",
        )
        document = Path(doc.filepath)
        workbook = load_workbook(document, data_only=True)
        assert workbook.sheetnames == ["送货甲"]
        assert workbook.active["I4"].value == 900
        assert "2026年8月1日" in workbook.active["A2"].value
        workbook.close()
        response = client.get(f"/api/shipment/download/{document.name}")
        assert response.status_code == 200
        assert response.content == document.read_bytes()
        assert "filename*=utf-8''" in response.headers["content-disposition"]
        outside = tmp_path / "private.xlsx"
        outside.write_bytes(b"private")
        (outputs / "link.xlsx").symlink_to(outside)
        assert client.get("/api/shipment/download/link.xlsx").status_code == 404
        assert client.get("/api/shipment/download/%2e%2e%2fprivate.xlsx").status_code == 400
        assert client.get("/api/shipment/download/missing.xlsx").status_code == 404


# shipment orders list / search / latest


@pytest.mark.parametrize("prefix", ["/api/shipment/orders", "/api/orders"])
class TestOrdersList:
    def test_list(self, client, _mock_svc, prefix):
        _mock_svc.get_orders.return_value = [{"id": 1, "order_number": "25-06-00001A"}]
        response = client.get(prefix)
        assert response.status_code == 200
        assert response.json()["success"] is True

    def test_search(self, client, _mock_svc, prefix):
        _mock_svc.search_orders.return_value = [{"id": 1}]
        assert client.get(prefix + "/search", params={"q": "测试"}).json()["count"] == 1
        assert client.get(prefix + "/search").json()["data"] == []

    @pytest.mark.parametrize("rows", [[], [{"id": 1}]])
    def test_latest(self, client, _mock_svc, prefix, rows):
        _mock_svc.get_orders.return_value = rows
        assert client.get(prefix + "/latest").json()["success"] is True


@pytest.mark.parametrize(
    "url,record,status",
    [
        ("/api/shipment/orders/25-06-00001A", {"id": 1, "order_number": "25-06-00001A"}, 200),
        ("/api/shipment/orders/999", None, 404),
        ("/api/orders/1", {"id": 1}, 200),
        ("/api/orders/999", None, 404),
    ],
)
def test_order_readback(client, _mock_svc, url, record, status):
    _mock_svc.get_order.return_value = record
    assert client.get(url).status_code == status


class TestShipmentOrdersDelete:
    def test_requires_approval_scope(self, client, _mock_svc, local_tools):
        r = client.delete("/api/shipment/orders/1")
        _assert_approval_scope_required(r)
        _mock_svc.delete_shipment.assert_not_called()

    def test_invalid_format(self, client: TestClient, _mock_svc: MagicMock):
        r = client.delete("/api/shipment/orders/abc")
        assert r.status_code == 400


# api/orders (mirror routes)


class TestApiOrdersList:
    def test_create(self, client: TestClient, _mock_svc: MagicMock, local_tools):
        r = client.post(
            "/api/orders",
            json={
                "purchase_unit": "单位A",
                "products": [
                    {"product_name": "产品A", "quantity_tins": 1, "tin_spec": 10, "unit_price": 2}
                ],
            },
        )
        _assert_approval_scope_required(r)
        _mock_svc.create_shipment.assert_not_called()

    def test_create_requires_products(self, client: TestClient):
        r = client.post("/api/orders", json={"purchase_unit": "单位A", "products": []})
        assert r.status_code == 400


class TestApiOrdersGet:
    def test_invalid_number(self, client: TestClient, _mock_svc: MagicMock):
        r = client.get("/api/orders/abc")
        assert r.status_code == 404

    def test_update(self, client: TestClient, _mock_svc: MagicMock, local_tools):
        r = client.patch(
            "/api/orders/1",
            json={"purchase_unit": "单位B", "status": "completed"},
        )
        _assert_approval_scope_required(r)
        _mock_svc.update_shipment_record.assert_not_called()
        _mock_svc.get_order.assert_not_called()

    def test_update_rejects_unknown_status(self, client: TestClient):
        r = client.patch("/api/orders/1", json={"status": "shipped"})
        assert r.status_code == 400


class TestApiOrdersExport:
    def test_export_xlsx(self, client: TestClient, _mock_svc: MagicMock, tmp_path, monkeypatch):
        export_dir = tmp_path / "exports"
        export_dir.mkdir()
        export_file = export_dir / "shipment_records_all_20260714_000000.xlsx"
        export_file.write_bytes(b"xlsx-test")
        monkeypatch.setattr("app.utils.path_io.path_utils.get_data_dir", lambda: str(tmp_path))
        _mock_svc.export_shipment_records.return_value = {
            "success": True,
            "file_path": str(export_file),
            "filename": export_file.name,
        }
        r = client.get("/api/orders/export")
        assert r.status_code == 200
        assert "spreadsheetml" in r.headers["content-type"]


class TestApiOrdersDelete:
    def test_clear_all(self, client: TestClient, _mock_svc: MagicMock, local_tools):
        r = client.delete("/api/orders")
        _assert_approval_scope_required(r)
        _mock_svc.clear_all_orders.assert_not_called()


class TestApiOrdersSetSequence:
    def test_set(self, client: TestClient, _mock_svc: MagicMock, local_tools):
        r = client.post("/api/orders/set-sequence", json={"sequence": 10})
        _assert_approval_scope_required(r)
        _mock_svc.set_order_sequence.assert_not_called()


class TestApiOrdersResetSequence:
    def test_reset(self, client: TestClient, _mock_svc: MagicMock, local_tools):
        r = client.post("/api/orders/reset-sequence")
        _assert_approval_scope_required(r)
        _mock_svc.reset_order_sequence.assert_not_called()


class TestApiOrdersPurchaseUnits:
    def test_list(self, client: TestClient, _mock_svc: MagicMock):
        _mock_svc.get_purchase_units.return_value = ["单位A"]
        r = client.get("/api/orders/purchase-units")
        assert r.json()["count"] == 1


class TestApiOrdersClearShipment:
    def test_missing_unit(self, client: TestClient, _mock_svc: MagicMock):
        r = client.post("/api/orders/clear-shipment", json={})
        assert r.status_code == 400

    def test_requires_approval_scope(self, client, _mock_svc, local_tools):
        r = client.post("/api/orders/clear-shipment", json={"purchase_unit": "单位A"})
        _assert_approval_scope_required(r)
        _mock_svc.clear_shipment_by_unit.assert_not_called()


class TestApiOrdersClearAll:
    def test_clear(self, client: TestClient, _mock_svc: MagicMock, local_tools):
        r = client.delete("/api/orders/clear-all")
        _assert_approval_scope_required(r)
        _mock_svc.clear_all_orders.assert_not_called()


# shipment records


class TestShipmentRecordsDashboardAlias:
    def test_list(self, client: TestClient, _mock_svc: MagicMock):
        _mock_svc.get_shipment_records.return_value = [{"id": 1}]
        r = client.get("/api/shipment/records")
        assert r.json()["success"] is True

    def test_with_unit_filter(self, client: TestClient, _mock_svc: MagicMock):
        _mock_svc.get_shipment_records.return_value = []
        r = client.get("/api/shipment/records", params={"unit": "A"})
        assert r.json()["success"] is True


@pytest.mark.parametrize("method", ["POST", "PATCH", "DELETE"])
def test_shipment_record_requires_inputs(client, _mock_svc, method, trusted_actor):
    client.headers.update(trusted_actor(tenant_id=7).headers)
    assert (
        client.request(method, "/api/shipment/shipment-records/record", json={}).status_code == 400
    )


class TestShipmentRecordsExport:
    def test_no_file(self, client: TestClient, _mock_svc: MagicMock, trusted_actor):
        client.headers.update(trusted_actor(tenant_id=7).headers)
        _mock_svc.export_shipment_records.return_value = {"success": False, "message": "无数据"}
        r = client.get("/api/shipment/shipment-records/export")
        assert r.status_code == 500

    def test_missing_export_artifact_fails(self, client, _mock_svc, trusted_actor):
        client.headers.update(trusted_actor(tenant_id=7).headers)
        _mock_svc.export_shipment_records.return_value = {
            "success": True,
            "filename": "missing.xlsx",
        }
        response = client.get("/api/shipment/shipment-records/export")
        assert response.status_code == 500
        assert response.json()["success"] is False


def test_shipment_write_requires_session(client, _mock_svc):
    client.headers.pop("X-Session-ID")
    response = client.post(
        "/api/shipment/generate", json={"unit_name": "单位", "products": [{"name": "A"}]}
    )
    assert response.status_code == 401
    _mock_svc.generate_shipment_document.assert_not_called()


def test_legacy_shipment_write_rejects_tenant_session(client, trusted_actor, _mock_svc):
    client.headers.update(trusted_actor(tenant_id=7).headers)
    response = client.post(
        "/api/shipment/generate", json={"unit_name": "单位", "products": [{"name": "A"}]}
    )
    assert response.status_code == 403
    _mock_svc.generate_shipment_document.assert_not_called()
