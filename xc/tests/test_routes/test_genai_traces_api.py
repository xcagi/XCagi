"""GET /api/admin/genai/traces 查询 API 测试。"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fastapi_routes.domains.genai_traces.genai_traces_routes import router
from app.infrastructure.auth.dependencies import get_logged_in_user


def _seed(base: Path) -> None:
    base.mkdir(parents=True, exist_ok=True)
    day = time.strftime("%Y-%m-%d")
    rows = [
        {
            "span_id": "s1",
            "trace_id": "t-1",
            "parent_span_id": None,
            "name": "chat",
            "start_time": time.time(),
            "end_time": time.time(),
            "duration_ms": 1.0,
            "status": "ok",
            "attributes": {"gen_ai.request.model": "m1"},
            "events": [],
        },
        {
            "span_id": "s2",
            "trace_id": "t-2",
            "parent_span_id": None,
            "name": "chat",
            "start_time": time.time(),
            "end_time": time.time(),
            "duration_ms": 2.0,
            "status": "error",
            "attributes": {"gen_ai.request.model": "m2"},
            "events": [],
        },
    ]
    (base / f"trace-{day}.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8"
    )


@pytest.fixture
def client(tmp_path: Path, monkeypatch):
    _seed(tmp_path)
    monkeypatch.setenv("XCAGI_GENAI_TRACE_DIR", str(tmp_path))
    from app.infrastructure.llm import trace_store

    trace_store.reset_trace_store()
    app = FastAPI()
    app.include_router(router)
    admin = type("U", (), {"role": "admin", "tier": "admin", "tenant_id": None})()
    app.dependency_overrides[get_logged_in_user] = lambda: admin
    yield TestClient(app)
    trace_store.reset_trace_store()


class TestListTraces:
    def test_tenant_admin_cannot_read_unattributed_platform_traces(self, client):
        admin = type("U", (), {"role": "admin", "tier": "admin", "tenant_id": 42})()
        client.app.dependency_overrides[get_logged_in_user] = lambda: admin
        assert client.get("/api/admin/genai/traces").json()["data"]["items"] == []

    @pytest.mark.parametrize("role", ["admin", "superadmin"])
    def test_missing_tenant_admin_is_not_a_global_observer(self, client, role):
        admin = type("U", (), {"role": role, "username": "unscoped"})()
        client.app.dependency_overrides[get_logged_in_user] = lambda: admin
        assert client.get("/api/admin/genai/traces").json()["data"]["items"] == []

    def test_admin_gets_items(self, client: TestClient):
        resp = client.get("/api/admin/genai/traces")
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["total"] == 2

    def test_filter_by_status(self, client: TestClient):
        resp = client.get("/api/admin/genai/traces", params={"status": "error"})
        items = resp.json()["data"]["items"]
        assert [i["span_id"] for i in items] == ["s2"]

    def test_filter_by_trace_id(self, client: TestClient):
        resp = client.get("/api/admin/genai/traces", params={"trace_id": "t-1"})
        assert resp.json()["data"]["total"] == 1

    def test_non_admin_forbidden(self, tmp_path: Path, monkeypatch):
        _seed(tmp_path)
        monkeypatch.setenv("XCAGI_GENAI_TRACE_DIR", str(tmp_path))
        from app.infrastructure.llm import trace_store

        trace_store.reset_trace_store()
        app = FastAPI()
        app.include_router(router)
        user = type("U", (), {"role": "viewer", "username": "bob"})()
        app.dependency_overrides[get_logged_in_user] = lambda: user
        resp = TestClient(app).get("/api/admin/genai/traces")
        assert resp.status_code == 403
        trace_store.reset_trace_store()


@pytest.mark.parametrize("length", [501, 1001])
def test_frozen_pages_disambiguate_equal_timestamps_and_ignore_appends(client, tmp_path, length):
    from datetime import date, timedelta

    uri = "/api/admin/genai/traces"
    yesterday = tmp_path / f"trace-{date.today() - timedelta(days=1)}.jsonl"
    today = tmp_path / f"trace-{date.today()}.jsonl"

    def row(i):
        return (
            json.dumps(
                {
                    "trace_id": "long",
                    "span_id": str(i),
                    "start_time": 10,
                    "status": "ok" if i == 0 else "error",
                    "parent_span_id": None if i == 0 else "0",
                    "attributes": {"xcagi.tenant_id": "7"},
                }
            )
            + "\n"
        )

    yesterday.write_text("".join(row(i) for i in range(100)), encoding="utf8")
    today.write_text("".join(row(i) for i in range(100, length)), encoding="utf8")
    params = {"trace_id": "long", "limit": 500}
    page = client.get(uri, params=params).json()["data"]
    assert page["total"] == page["returned_count"] == 500
    assert page["local_read_status"] == "retained_records_only"
    first_cursor = page["next_cursor"]
    assert client.get(uri, params={**params, "cursor": "invalid"}).status_code == 400
    assert (
        client.get(uri, params={**params, "status": "ok", "cursor": first_cursor}).status_code
        == 400
    )
    original_user = client.app.dependency_overrides[get_logged_in_user]
    client.app.dependency_overrides[get_logged_in_user] = lambda: type(
        "U", (), {"role": "admin", "tenant_id": 6}
    )()
    assert client.get(uri, params={**params, "cursor": first_cursor}).status_code == 400
    assert client.get(uri, params=params).json()["data"]["total"] == 0
    client.app.dependency_overrides[get_logged_in_user] = original_user
    with today.open("a", encoding="utf8") as stream:
        stream.write(row(length))
    seen = []
    while True:
        seen.extend(page["items"])
        assert page["execution_completeness"] == "unknown"
        if not page["has_more"]:
            assert page["next_cursor"] is None
            break
        page = client.get(uri, params={**params, "cursor": page["next_cursor"]}).json()["data"]
    assert [item["span_id"] for item in seen] == [str(i) for i in reversed(range(length))]
    assert seen[-1]["parent_span_id"] is None and seen[0]["parent_span_id"] == seen[-1]["span_id"]
    assert client.get(uri).json()["data"]["total"] == 100
    assert client.get(uri, params={"limit": 501}).status_code == 422
    yesterday.unlink()
    assert client.get(uri, params={**params, "cursor": first_cursor}).status_code == 409


def test_corrupt_local_record_marks_partial_across_pages(client, tmp_path):
    path = next(tmp_path.glob("trace-*.jsonl"))
    with path.open("a") as stream:
        stream.write("unreadable\n")
    params = {"limit": 1}
    first = client.get("/api/admin/genai/traces", params=params).json()["data"]
    assert first["local_read_status"] == "partial"
    second = client.get(
        "/api/admin/genai/traces", params={**params, "cursor": first["next_cursor"]}
    ).json()["data"]
    assert second["local_read_status"] == "partial"
    assert second["execution_completeness"] == "unknown"
