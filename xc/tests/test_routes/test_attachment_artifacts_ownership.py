"""附件接口按登录账号隔离：跨账号读取、删除与匿名访问都必须失败。

直接调用路由处理器，避免整机启动依赖；归属写入与读取由 ArtifactStore 负责。
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import threading
from io import BytesIO
from types import SimpleNamespace

import httpx
import openpyxl
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.application.attachment_artifacts.models import ArtifactRecord, ArtifactScope
from app.application.attachment_artifacts.router import (
    delete_attachment,
    get_attachment,
    list_attachments_api,
    router,
)
from app.application.attachment_artifacts.store import ArtifactStore

ARTIFACT_ID = "a1b2c3d4e5f6a7b8"


def _login(monkeypatch: pytest.MonkeyPatch, user_id: int, tenant_id: int | None) -> None:
    user = SimpleNamespace(id=user_id, tenant_id=tenant_id, is_active=True)
    monkeypatch.setattr(
        "app.infrastructure.auth.dependencies.resolve_session_user",
        lambda _request: user,
    )


def _store(tmp_path) -> ArtifactStore:
    scope = ArtifactScope(owner_user_id="11", tenant_id="7")
    store = ArtifactStore(tmp_path, scope=scope)
    store.save(
        ArtifactRecord(
            id=ARTIFACT_ID,
            name="订单.xlsx",
            suffix=".xlsx",
            size=128,
            sha1=ARTIFACT_ID,
            created_at="2026-11-17T10:00:00",
        )
    )
    return store


async def test_attachment_handlers_enforce_account_scope(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    store = _store(tmp_path)
    request = SimpleNamespace(headers={}, cookies={})

    _login(monkeypatch, user_id=11, tenant_id=7)
    assert (await get_attachment(ARTIFACT_ID, request))["artifact"]["id"] == ARTIFACT_ID
    assert [item["id"] for item in (await list_attachments_api(request))["attachments"]] == [
        ARTIFACT_ID
    ]

    _login(monkeypatch, user_id=22, tenant_id=7)
    with pytest.raises(HTTPException) as other_owner:
        await get_attachment(ARTIFACT_ID, request)
    assert other_owner.value.status_code == 404
    assert (await list_attachments_api(request))["attachments"] == []
    with pytest.raises(HTTPException) as other_delete:
        await delete_attachment(ARTIFACT_ID, request)
    assert other_delete.value.status_code == 404
    assert store.get(ARTIFACT_ID) is not None

    _login(monkeypatch, user_id=11, tenant_id=8)
    with pytest.raises(HTTPException) as other_tenant:
        await get_attachment(ARTIFACT_ID, request)
    assert other_tenant.value.status_code == 404

    _login(monkeypatch, user_id=11, tenant_id=7)
    assert (await delete_attachment(ARTIFACT_ID, request))["deleted"] == ARTIFACT_ID
    assert store.get(ARTIFACT_ID) is None


async def test_attachment_handlers_reject_anonymous(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    request = SimpleNamespace(headers={}, cookies={})
    monkeypatch.setattr(
        "app.infrastructure.auth.dependencies.resolve_session_user",
        lambda _request: None,
    )
    with pytest.raises(HTTPException) as list_denied:
        await list_attachments_api(request)
    with pytest.raises(HTTPException) as get_denied:
        await get_attachment(ARTIFACT_ID, request)
    with pytest.raises(HTTPException) as delete_denied:
        await delete_attachment(ARTIFACT_ID, request)
    assert {list_denied.value.status_code, get_denied.value.status_code} == {401}
    assert delete_denied.value.status_code == 401


@pytest.mark.parametrize("suffix", ["xlsx", "xlsm"])
@pytest.mark.parametrize("bad_first", [True, False])
def test_corrupt_excel_does_not_abort_batch(tmp_path, monkeypatch, suffix, bad_first) -> None:
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    _login(monkeypatch, user_id=11, tenant_id=7)
    elt_names: list[str] = []

    def register_elt(_target, name, _content_type, identity):
        assert identity == (7, 11)
        elt_names.append(name)
        return "elt-good"

    monkeypatch.setattr(
        "app.application.attachment_artifacts.router._register_elt_upload", register_elt
    )
    workbook = openpyxl.Workbook()
    workbook.active.append(["amount"])
    workbook.active.append([12])
    payload = BytesIO()
    workbook.save(payload)
    workbook.close()
    good_body = payload.getvalue()
    bad_body = b"not a zip"
    good = ("good.xlsx", good_body, "application/octet-stream")
    bad = (f"bad.{suffix}", bad_body, "application/octet-stream")
    uploads = [bad, good] if bad_first else [good, bad]
    app = FastAPI()
    app.include_router(router)

    with TestClient(app) as client:
        response = client.post("/api/attachments/", files=[("files", f) for f in uploads])
        assert response.status_code == 200
        assert response.json()["ok"] is True
        results = response.json()["results"]
        assert [item["name"] for item in results] == [f[0] for f in uploads]
        assert [item["status"] for item in results] == (
            ["failed", "ok"] if bad_first else ["ok", "failed"]
        )
        failure = next(item for item in results if item["status"] == "failed")
        success = next(item for item in results if item["status"] == "ok")
        assert "Excel" in failure["message"]
        assert "artifact" not in failure
        assert success["artifact"]["elt_upload_id"] == "elt-good"
        good_id = success["artifact"]["id"]
        good_digest = hashlib.sha1(good_body, usedforsecurity=False).hexdigest()
        bad_id = hashlib.sha1(bad_body, usedforsecurity=False).hexdigest()
        store = ArtifactStore(tmp_path, scope=ArtifactScope(owner_user_id="11", tenant_id="7"))
        assert store.get(good_id).sha1 == good_digest
        assert store.get(bad_id) is None
        assert store.load_rows(good_id) == {"Sheet": [["12"]]}
        assert [item["id"] for item in store.list_all()] == [good_id]
        assert elt_names == ["good.xlsx"]
        _login(monkeypatch, user_id=22, tenant_id=7)
        assert client.get(f"/api/attachments/{good_id}").status_code == 404
        _login(monkeypatch, user_id=11, tenant_id=8)
        assert client.get(f"/api/attachments/{good_id}").status_code == 404


@pytest.mark.parametrize("bad_first", [True, False])
@pytest.mark.parametrize("overflow", [True, False])
def test_csv_field_limit_isolated_in_batch(tmp_path, monkeypatch, bad_first, overflow) -> None:
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    _login(monkeypatch, user_id=11, tenant_id=7)
    limit = csv.field_size_limit()
    long_body = b"note\n" + b"a" * (limit + int(overflow)) + b"\n"
    good_body = b"amount\n12\n"
    long_csv = ("long.csv", long_body, "text/csv")
    good_csv = ("good.csv", good_body, "text/csv")
    uploads = [long_csv, good_csv] if bad_first else [good_csv, long_csv]
    app = FastAPI()
    app.include_router(router)

    with TestClient(app) as client:
        response = client.post("/api/attachments/", files=[("files", f) for f in uploads])
        assert response.status_code == 200
        assert response.json()["ok"] is True
        results = response.json()["results"]
        assert [item["name"] for item in results] == [f[0] for f in uploads]
        by_name = {item["name"]: item for item in results}
        assert by_name["good.csv"]["status"] == "ok"
        assert by_name["long.csv"]["status"] == ("failed" if overflow else "ok")
        good_id = by_name["good.csv"]["artifact"]["id"]
        store = ArtifactStore(tmp_path, scope=ArtifactScope(owner_user_id="11", tenant_id="7"))
        assert store.get(good_id).sha1 == hashlib.sha1(good_body, usedforsecurity=False).hexdigest()
        assert store.load_rows(good_id) == {"good": [["12"]]}
        if overflow:
            assert "CSV" in by_name["long.csv"]["message"]
            assert "artifact" not in by_name["long.csv"]
            assert {item["id"] for item in store.list_all()} == {good_id}
        else:
            long_id = by_name["long.csv"]["artifact"]["id"]
            assert store.get(long_id).sha1 == hashlib.sha1(long_body, usedforsecurity=False).hexdigest()
            assert store.load_rows(long_id) == {"long": [["a" * limit]]}
            assert {item["id"] for item in store.list_all()} == {good_id, long_id}
        _login(monkeypatch, user_id=22, tenant_id=7)
        assert client.get(f"/api/attachments/{good_id}").status_code == 404
        _login(monkeypatch, user_id=11, tenant_id=8)
        assert client.get(f"/api/attachments/{good_id}").status_code == 404


async def test_attachment_parse_does_not_block_unrelated_http(tmp_path, monkeypatch) -> None:
    from app.application.attachment_artifacts.attachment_parser import parse_file

    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    _login(monkeypatch, user_id=11, tenant_id=7)
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    started = asyncio.Event()
    release = threading.Event()
    parse_threads: list[int] = []

    def held_parse(path, *, name):
        if name == "good.csv":
            parse_threads.append(threading.get_ident())
            loop.call_soon_threadsafe(started.set)
            assert release.wait(5), "attachment parse blocked unrelated HTTP"
        return parse_file(path, name=name)

    monkeypatch.setattr(
        "app.application.attachment_artifacts.router.parse_file", held_parse
    )
    app = FastAPI()
    app.include_router(router)

    @app.get("/health")
    async def health():
        return {"ok": True}

    body = b"amount\n12\n"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        upload = asyncio.create_task(
            client.post(
                "/api/attachments/",
                files=[
                    ("files", ("good.csv", body, "text/csv")),
                    ("files", ("bad.bin", b"bad", "application/octet-stream")),
                ],
            )
        )
        try:
            await asyncio.wait_for(started.wait(), timeout=5)
            health_response = await asyncio.wait_for(client.get("/health"), timeout=5)
            assert health_response.json() == {"ok": True}
            assert len(parse_threads) == 1 and parse_threads[0] != loop_thread
            assert not upload.done()
        finally:
            release.set()
            response = await upload
        assert response.status_code == 200
        results = response.json()["results"]
        assert [item["status"] for item in results] == ["ok", "unsupported"]
        artifact_id = results[0]["artifact"]["id"]
        store = ArtifactStore(tmp_path, scope=ArtifactScope(owner_user_id="11", tenant_id="7"))
        saved = store.get(artifact_id)
        assert saved is not None and saved.name == "good.csv" and saved.id == artifact_id
        assert saved.sha1 == hashlib.sha1(body, usedforsecurity=False).hexdigest()
        assert store.load_rows(artifact_id) == {"good": [["12"]]}
        _login(monkeypatch, user_id=22, tenant_id=7)
        assert (await client.get(f"/api/attachments/{artifact_id}")).status_code == 404


@pytest.mark.parametrize(
    ("method", "url", "store_method"),
    [
        ("GET", "/", "list_all"),
        ("GET", f"/{ARTIFACT_ID}", "get"),
        ("DELETE", f"/{ARTIFACT_ID}", "delete"),
    ],
)
async def test_attachment_index_io_runs_outside_http_loop(
    tmp_path, monkeypatch, method, url, store_method
):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    _login(monkeypatch, user_id=11, tenant_id=7)
    store = _store(tmp_path)
    loop_thread = threading.get_ident()
    original = getattr(ArtifactStore, store_method)
    io_threads = []

    def observe_io(self, *args):
        io_threads.append(threading.get_ident())
        return original(self, *args)

    monkeypatch.setattr(ArtifactStore, store_method, observe_io)
    app = FastAPI()
    app.include_router(router)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://fixture") as client:
        response = await client.request(method, f"/api/attachments{url}")
    assert response.status_code == 200
    assert len(io_threads) == 1 and io_threads[0] != loop_thread
    assert bool(store.list_all()) == (method != "DELETE")
