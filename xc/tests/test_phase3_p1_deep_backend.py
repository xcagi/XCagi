"""COVERAGE_RAMP Phase 3 round 1: workflow utility and service deep branches, price_list_export,
service_bridge + excel_extract routes, compat_db writes."""

from __future__ import annotations

import json
import os
import tempfile
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest
from docx import Document
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.application.tools.workflow import (
    execute_workflow_tool,
    handle_excel_analysis,
)
from app.infrastructure.documents.price_list_export import (
    _format_price_cell,
    _header_text,
    _parse_header_serial_and_column_map,
    _product_row_cell_values,
    _row_keyword_score,
    build_price_list_docx_bytes,
    build_price_list_template_preview_json,
)
from app.infrastructure.persistence.compat_db.writes import _customer_pg_insert

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write_xlsx(path: Path, rows: list[list], sheet: str = "Sheet1") -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    for row in rows:
        ws.append(row)
    wb.save(path)
    return path


def _write_docx_template(path: Path) -> Path:
    doc = Document()
    doc.add_paragraph("客户：{{客户}} 日期：{{报价日期}}")
    tbl = doc.add_table(rows=2, cols=4)
    hdr = tbl.rows[0].cells
    hdr[0].text = "序号"
    hdr[1].text = "型号"
    hdr[2].text = "名称"
    hdr[3].text = "单价"
    body = tbl.rows[1].cells
    body[0].text = "1"
    body[1].text = "M1"
    body[2].text = "样例"
    body[3].text = "0"
    doc.save(path)
    return path


@pytest.fixture
def bridge_client() -> TestClient:
    from app.fastapi_routes import service_bridge

    app = FastAPI()
    app.include_router(service_bridge.router)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def excel_client() -> TestClient:
    from app.fastapi_routes import excel_extract

    app = FastAPI()
    app.include_router(excel_extract.router)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def configured_excel_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Configure the same narrow workspace root that production validates."""
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    managed_temp = tmp_path / "temp_excel"
    managed_temp.mkdir()
    from app.fastapi_routes import excel_extract

    monkeypatch.setattr(excel_extract, "TEMP_EXCEL_DIR", str(managed_temp))
    real_named_temporary_file = tempfile.NamedTemporaryFile

    def named_file_in_workspace(*args, **kwargs):
        kwargs.setdefault("dir", tmp_path)
        return real_named_temporary_file(*args, **kwargs)

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", named_file_in_workspace)
    return tmp_path


def _mock_db_ctx(query_result=None, count_result=0):
    db = MagicMock()
    q = MagicMock()
    q.filter.return_value = q
    q.first.return_value = query_result
    q.count.return_value = count_result
    q.order_by.return_value = q
    q.offset.return_value = q
    q.limit.return_value = q
    q.all.return_value = query_result or []
    db.query.return_value = q
    ctx = MagicMock()
    ctx.__enter__ = MagicMock(return_value=db)
    ctx.__exit__ = MagicMock(return_value=False)
    return ctx, db


# ---------------------------------------------------------------------------
# workflow execute_workflow_tool branches
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _bypass_native_planner_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    """跳过 mod/员工工具分发，命中 workflow 本地实现。"""
    monkeypatch.setattr(
        "app.mod_sdk.planner_native_tools.try_execute_native_planner_tool",
        lambda *a, **k: (None, None),
    )
    monkeypatch.setattr(
        "app.mod_sdk.employee_tool_registry.is_employee_tool",
        lambda _n: False,
    )
    monkeypatch.setattr(
        "app.domain.app_pure.employee_pack_runner.try_execute_employee_planner_tool",
        lambda *a, **k: None,
    )


def test_execute_workflow_tool_json_string_args() -> None:
    raw = execute_workflow_tool("excel_chart_recommend", "{}")
    out = json.loads(raw)
    assert out["error_code"] == "unknown_tool"
    assert out["execution_status"] == "not_started"


def test_execute_workflow_tool_invalid_json_args() -> None:
    raw = execute_workflow_tool("excel_chart_recommend", "not-json")
    out = json.loads(raw)
    assert out["error_code"] == "unknown_tool"
    assert out["execution_status"] == "not_started"


def test_handle_excel_analysis_read_query_aggregate(tmp_path) -> None:
    df = pd.DataFrame({"cat": ["A", "A", "B"], "qty": [2, 3, 1]})
    p = tmp_path / "data.xlsx"
    _write_xlsx(p, [["cat", "qty"], ["A", 2], ["A", 3], ["B", 1]])
    with patch("app.application.tools.workflow._read_excel_dataframe", return_value=df):
        read = handle_excel_analysis(
            {"file_path": p.name, "action": "read"},
            workspace_root=str(tmp_path),
        )
    assert read["success"] is True
    assert read["row_count"] == 3

    with patch("app.application.tools.workflow._read_excel_dataframe", return_value=df):
        query = handle_excel_analysis(
            {"file_path": p.name, "action": "query", "query_expression": "qty > 1"},
            workspace_root=str(tmp_path),
        )
    assert query["success"] is True

    with patch("app.application.tools.workflow._read_excel_dataframe", return_value=df):
        agg = handle_excel_analysis(
            {
                "file_path": p.name,
                "action": "aggregate",
                "group_by": ["cat"],
                "metrics": [{"column": "qty", "op": "sum"}],
            },
            workspace_root=str(tmp_path),
        )
    assert agg["success"] is True

    with patch("app.application.tools.workflow._read_excel_dataframe", return_value=df):
        stats = handle_excel_analysis(
            {"file_path": p.name, "action": "statistics"},
            workspace_root=str(tmp_path),
        )
    assert stats["success"] is True


def test_handle_excel_analysis_missing_file(tmp_path) -> None:
    out = handle_excel_analysis(
        {"file_path": "missing.xlsx", "action": "read"},
        workspace_root=str(tmp_path),
    )
    assert out["success"] is False


def test_handle_excel_analysis_unsupported_action(tmp_path) -> None:
    p = _write_xlsx(tmp_path / "t.xlsx", [["a"], [1]])
    out = handle_excel_analysis(
        {"file_path": p.name, "action": "nope"},
        workspace_root=str(tmp_path),
    )
    assert out["success"] is False


# ---------------------------------------------------------------------------
# price_list_export
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "val,expected",
    [
        (None, ""),
        ("", ""),
        (100.0, "100"),
        (99.5, "99.50"),
        ("文本", "文本"),
    ],
)
def test_format_price_cell(val, expected) -> None:
    assert _format_price_cell(val) == expected


def test_row_keyword_score_and_header_map() -> None:
    cells = [MagicMock(text=v) for v in ["序号", "型号", "名称", "规格", "单价"]]
    assert _row_keyword_score(cells) >= 3
    has_serial, col_map = _parse_header_serial_and_column_map(cells)
    assert has_serial is True
    assert "model" in col_map or "name" in col_map


def test_product_row_cell_values_cn_keys() -> None:
    vals = _product_row_cell_values({"型号": "M9", "产品名称": "漆", "规格": "1L", "单价": 50})
    assert any("M9" in v or "漆" in v for v in vals)


@patch("app.infrastructure.documents.price_list_export.resolve_price_list_docx_template")
def test_build_price_list_template_preview(mock_resolve: MagicMock) -> None:
    mock_resolve.return_value = (Path("/tmp/t.docx"), "templates/t.docx")
    out = build_price_list_template_preview_json()
    assert out["success"] is True


def test_build_price_list_docx_bytes(tmp_path) -> None:
    tpl = _write_docx_template(tmp_path / "tpl.docx")
    data = build_price_list_docx_bytes(
        template_path=tpl,
        customer_name="甲公司",
        quote_date="2026-06-14",
        products=[{"model": "5003", "name": "清漆", "spec": "25kg", "price": 120}],
    )
    assert isinstance(data, bytes)
    assert len(data) > 100


def test_build_price_list_docx_bytes_no_template_raises() -> None:
    with pytest.raises(ValueError):
        build_price_list_docx_bytes(template_path=None)


def test_header_text_from_cell() -> None:
    cell = MagicMock()
    cell.text = "  单价  "
    assert _header_text(cell) == "单价"


# ---------------------------------------------------------------------------
# service_bridge routes
# ---------------------------------------------------------------------------


@patch("app.fastapi_routes.service_bridge.get_db")
def test_service_bridge_config_get(mock_get_db: MagicMock, bridge_client: TestClient) -> None:
    ctx, _ = _mock_db_ctx()
    mock_get_db.return_value = ctx
    r = bridge_client.get("/api/service-bridge/config")
    assert r.status_code == 200
    assert r.json()["success"] is True
    assert "instance_id" in r.json()["data"]


@patch("app.fastapi_routes.service_bridge._set_config_value")
def test_service_bridge_config_put(mock_set: MagicMock, bridge_client: TestClient) -> None:
    r = bridge_client.put(
        "/api/service-bridge/config",
        json={"main_server_url": "http://main", "instance_name": "测试实例"},
    )
    assert r.status_code == 200
    assert r.json()["success"] is True
    assert mock_set.call_count >= 1


@patch("app.fastapi_routes.service_bridge.get_db")
def test_service_bridge_list_requests(mock_get_db: MagicMock, bridge_client: TestClient) -> None:
    ctx, db = _mock_db_ctx(query_result=[])
    mock_get_db.return_value = ctx
    r = bridge_client.get("/api/service-bridge/requests")
    assert r.status_code == 200
    assert r.json()["total"] == 0


@patch("app.fastapi_routes.service_bridge.get_db")
def test_service_bridge_get_request_not_found(
    mock_get_db: MagicMock, bridge_client: TestClient
) -> None:
    ctx, _ = _mock_db_ctx(query_result=None)
    mock_get_db.return_value = ctx
    r = bridge_client.get("/api/service-bridge/requests/999")
    assert r.status_code == 404


@patch("app.fastapi_routes.service_bridge.get_db")
def test_service_bridge_receive_request(mock_get_db: MagicMock, bridge_client: TestClient) -> None:
    ctx, db = _mock_db_ctx()
    mock_get_db.return_value = ctx
    req_obj = MagicMock()
    req_obj.to_dict.return_value = {"id": 1, "title": "help"}
    with patch("app.db.models.service_request.ServiceRequest", return_value=req_obj):
        r = bridge_client.post(
            "/api/service-bridge/requests",
            json={
                "source_instance_id": "inst-1",
                "source_instance_name": "A",
                "title": "help",
            },
        )
    assert r.status_code == 200
    assert r.json()["success"] is True


def test_service_bridge_ping_main(bridge_client: TestClient) -> None:
    with (
        patch("app.fastapi_routes.service_bridge._get_config_value", return_value=""),
        patch("app.fastapi_routes.service_bridge.httpx.AsyncClient") as remote,
    ):
        r = bridge_client.get("/api/service-bridge/ping-main")
    assert r.status_code == 200
    assert r.json() == {"success": True, "connected": True, "main_server": "(本机直写)"}
    remote.assert_not_called()


# ---------------------------------------------------------------------------
# excel_extract routes
# ---------------------------------------------------------------------------


def test_excel_extract_missing_file_path(excel_client: TestClient) -> None:
    r = excel_client.post("/api/excel/data/extract", json={})
    assert r.status_code == 400


def test_excel_extract_from_path(
    tmp_path, excel_client: TestClient, configured_excel_workspace: Path
) -> None:
    p = _write_xlsx(tmp_path / "e.xlsx", [["产品", "单价"], ["漆", 99]])
    r = excel_client.post(
        "/api/excel/data/extract",
        json={"file_path": str(p), "header_row": 1},
    )
    assert r.status_code == 200
    assert r.json()["success"] is True
    assert r.json()["total_rows"] == 1


def test_excel_extract_test_endpoint(excel_client: TestClient) -> None:
    r = excel_client.get("/api/excel/data/extract/test")
    assert r.status_code == 200


def test_excel_generate_missing_data(excel_client: TestClient) -> None:
    r = excel_client.post("/api/excel/data/generate", json={})
    assert r.status_code == 400


def test_excel_generate_and_download(
    excel_client: TestClient, configured_excel_workspace: Path
) -> None:
    rows = [{"产品": "漆", "单价": 88}]
    r = excel_client.post(
        "/api/excel/data/generate",
        json={"data": rows, "filename": "out.xlsx"},
    )
    assert r.status_code == 200
    assert r.json()["success"] is True
    r2 = excel_client.post(
        "/api/excel/data/generate/download",
        json={"data": rows, "filename": "out.xlsx"},
    )
    assert r2.status_code == 200
    assert "spreadsheetml" in r2.headers.get("content-type", "")


def test_excel_extract_upload_invalid_ext(excel_client: TestClient) -> None:
    r = excel_client.post(
        "/api/excel/data/extract/upload",
        files={"excel_file": ("bad.txt", b"hello", "text/plain")},
    )
    assert r.status_code == 400


def test_excel_extract_upload_ok(
    excel_client: TestClient, tmp_path, configured_excel_workspace: Path
) -> None:
    p = _write_xlsx(tmp_path / "up.xlsx", [["a"], [1]])
    with open(p, "rb") as f:
        r = excel_client.post(
            "/api/excel/data/extract/upload",
            files={
                "excel_file": (
                    "up.xlsx",
                    f.read(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
    assert r.status_code == 200
    assert r.json()["success"] is True


# ---------------------------------------------------------------------------
# compat_db writes (mocked engine)
# ---------------------------------------------------------------------------


def _parse_price(v):
    return float(v or 0)


def _parse_qty(v):
    return int(v or 0)


def _parse_active(v):
    return bool(v) if v is not None else True


@patch("app.infrastructure.persistence.compat_db.writes._customer_pg_fetch_by_id")
@patch("app.infrastructure.persistence.compat_db.writes._customer_pg_engine_insp")
def test_customer_pg_insert_mocked(mock_ei: MagicMock, mock_fetch: MagicMock) -> None:
    eng = MagicMock()
    conn = MagicMock()
    eng.connect.return_value.__enter__ = MagicMock(return_value=conn)
    eng.connect.return_value.__exit__ = MagicMock(return_value=False)
    insp = MagicMock()
    insp.get_columns.return_value = [
        {"name": "unit_name", "type": "VARCHAR"},
        {"name": "is_active", "type": "BOOLEAN"},
        {"name": "created_at"},
        {"name": "updated_at"},
    ]
    mock_ei.return_value = (eng, insp)
    conn.execute.return_value.first.return_value = None
    conn.execute.return_value.scalar_one.return_value = 7
    mock_fetch.return_value = {"id": 7, "unit_name": "甲公司"}
    out = _customer_pg_insert("甲公司", "张三", "138", "成都")
    assert out["id"] == 7

@pytest.mark.parametrize("mode", ["", "attendance_detail"])
def test_excel_upload_does_not_block_other_async_requests(
    configured_excel_workspace: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    import asyncio
    import threading

    import httpx

    from app.fastapi_routes import excel_extract

    if mode:
        rows = [["部门", "性质", "姓名"], [], [], ["研发", "正式", "甲"]]
        parser_name = "_extract_attendance_detail_roster"
    else:
        rows = [["产品", "单价"], ["漆", 99]]
        parser_name = "_extract_from_excel"
    workbook_path = _write_xlsx(configured_excel_workspace / "source.xlsx", rows)
    workbook = workbook_path.read_bytes()
    original = getattr(excel_extract, parser_name)

    async def exercise() -> None:
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        released = threading.Event()
        observations = []
        request_thread = threading.get_ident()

        def checked_parser(*args, **kwargs):
            loop.call_soon_threadsafe(started.set)
            observations.append((threading.get_ident(), released.wait(timeout=5)))
            return original(*args, **kwargs)

        monkeypatch.setattr(excel_extract, parser_name, checked_parser)
        app = FastAPI()
        app.include_router(excel_extract.router)

        @app.get("/ping")
        async def ping():
            released.set()
            return {"ok": True}

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            upload = asyncio.create_task(
                client.post(
                    "/api/excel/data/extract/upload",
                    data={"parse_mode": mode},
                    files={"excel_file": ("source.xlsx", workbook)},
                )
            )
            try:
                await asyncio.wait_for(started.wait(), timeout=10)
                assert (await client.get("/ping")).json() == {"ok": True}
            finally:
                released.set()
                result = await upload
        assert result.status_code == 200
        assert result.json()["total_rows"] == 1
        assert len(observations) == 1
        worker_thread, ping_during_parse = observations[0]
        assert worker_thread != request_thread
        assert ping_during_parse
        assert not list((configured_excel_workspace / "temp_excel").iterdir())

    asyncio.run(exercise())


def test_excel_upload_concurrent_same_filename_isolated(
    configured_excel_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import threading

    import httpx

    from app.fastapi_routes import excel_extract

    original = excel_extract._extract_from_excel
    barrier = threading.Barrier(2)
    paths = []

    def checked_parser(file_path, *args):
        paths.append(Path(file_path))
        barrier.wait(timeout=5)
        return original(file_path, *args)

    monkeypatch.setattr(excel_extract, "_extract_from_excel", checked_parser)
    data = [
        _write_xlsx(configured_excel_workspace / f"source-{i}.xlsx", [["value"], [i]])
        .read_bytes()
        for i in (1, 2)
    ]

    async def exercise():
        app = FastAPI()
        app.include_router(excel_extract.router)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            results = await asyncio.gather(
                *(
                    client.post(
                        "/api/excel/data/extract/upload",
                        files={"excel_file": ("same.xlsx", body)},
                    )
                    for body in data
                )
            )
        assert all(response.status_code == 200 for response in results)
        assert [response.json()["rows"] for response in results] == [
            [{"value": 1}], [{"value": 2}]
        ]
        assert len(set(paths)) == 2
        assert not list((configured_excel_workspace / "temp_excel").iterdir())

    asyncio.run(exercise())
