"""Preserve the original business filename when upload bytes are shared."""

import asyncio
import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import BytesIO
from types import SimpleNamespace

import openpyxl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.application.attachment_artifacts.attachment_parser import parse_file
from app.application.attachment_artifacts.models import ArtifactScope
from app.application.attachment_artifacts.router import router
from app.application.attachment_artifacts.store import ArtifactStore
from app.application.attachment_evidence import collect_evidence
from app.application.elt.batch_continuation import BatchContinuationBlocked, _resolve_uploads
from app.db.models.elt import EltUpload
from app.utils.time import utc_now_naive


@pytest.mark.parametrize("suffix", [".csv", ".xlsx"])
def test_same_content_keeps_both_business_names(tmp_path, monkeypatch, suffix):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    user = SimpleNamespace(id=11, tenant_id=7, is_active=True)
    monkeypatch.setattr(
        "app.infrastructure.auth.dependencies.resolve_session_user", lambda request: user
    )
    engine = create_engine(f"sqlite:///{tmp_path / 'uploads.db'}")
    EltUpload.__table__.create(engine)
    monkeypatch.setattr("app.db.session.SessionLocal", lambda: Session(engine))
    if suffix == ".csv":
        body = b"amount\n12\n"
    else:
        wb = openpyxl.Workbook()
        wb.active.append(["amount"])
        wb.active.append([12])
        stream = BytesIO()
        wb.save(stream)
        wb.close()
        body = stream.getvalue()
    names = ["January" + suffix, "February" + suffix]
    app = FastAPI()
    app.include_router(router)
    store = ArtifactStore(tmp_path, scope=ArtifactScope("11", "7"))
    with TestClient(app) as client:
        def upload(name):
            response = client.post("/api/attachments/", files={"files": (name, body)})
            response.raise_for_status()
            result = response.json()["results"][0]
            assert result["status"] == "ok"
            return result["artifact"]

        with ThreadPoolExecutor(max_workers=2) as pool:
            receipts = list(pool.map(upload, names))
        ids = [r["id"] for r in receipts]
        assert ids[0] != ids[1]
        for name, identity in zip(names, ids, strict=True):
            record = client.get("/api/attachments/" + identity).json()["artifact"]
            assert record["name"] == name
            assert record["sha1"] == hashlib.sha1(body, usedforsecurity=False).hexdigest()
            sheet = name[:-4] if suffix == ".csv" else "Sheet"
            assert store.load_rows(identity) == {sheet: [["12"]]}
        evidence = asyncio.run(collect_evidence("", ids, store=store))
        assert [(m["id"], m["name"]) for m in evidence["manifest"]] == list(zip(ids, names))
        if suffix == ".xlsx":
            scope = ArtifactScope("11", "7")
            context = {"file_context": {"attachment_manifest": evidence["manifest"]}}
            cut_off = utc_now_naive() + timedelta(seconds=1)
            uploads = [r["elt_upload_id"] for r in receipts]
            assert all(uploads)
            assert _resolve_uploads(names, context, scope, cut_off) == uploads
            assert _resolve_uploads(uploads, context, scope, cut_off) == uploads
            wrong = {"file_context": {"attachment_manifest": [{"name": names[0], "id": ids[1]}]}}
            with pytest.raises(BatchContinuationBlocked):
                _resolve_uploads([names[0]], wrong, scope, cut_off)
            with pytest.raises(BatchContinuationBlocked):
                _resolve_uploads(uploads, context, ArtifactScope("12", "7"), cut_off)
        assert [upload(n)["id"] for n in names] == ids
        user.tenant_id = 8
        assert all(client.get("/api/attachments/" + identity).status_code == 404 for identity in ids)
        user.tenant_id = 7
        assert client.delete("/api/attachments/" + ids[0]).status_code == 200
        assert upload("March" + suffix)["id"] not in ids
        assert client.get("/api/attachments/" + ids[0]).status_code == 404
        assert client.get("/api/attachments/" + ids[1]).json()["artifact"]["name"] == names[1]
    engine.dispose()


def test_legacy_upload_keeps_original_id_only_for_matching_name_and_scope(tmp_path):
    path = tmp_path / "sample.csv"
    path.write_bytes(b"item\na\n")
    scope = ArtifactScope("11", "7", "mod1", "chat1")
    store = ArtifactStore(tmp_path, scope=scope)

    def parsed(name):
        return parse_file(path, name=name)

    legacy_id = store.save(parsed("old.csv")).id
    assert legacy_id == hashlib.sha1(path.read_bytes(), usedforsecurity=False).hexdigest()
    assert store.save(parsed("old.csv"), uploaded=True).id == legacy_id
    new_id = store.save(parsed("new.csv"), uploaded=True).id
    assert new_id != legacy_id
    assert store.get(legacy_id).name == "old.csv"
    other = ArtifactStore(tmp_path, scope=ArtifactScope("11", "7", "mod1", "chat2"))
    independent = other.save(parsed("old.csv"), uploaded=True).id
    assert independent not in {new_id, legacy_id}
    assert other.get(legacy_id) is None and store.get(independent) is None
    assert store.delete(legacy_id)
    assert store.save(parsed("new.csv"), uploaded=True).id == new_id
    assert store.save(parsed("third.csv"), uploaded=True).id not in {legacy_id, new_id}
    assert store.get(legacy_id) is None
    path.write_bytes(b"item\nb\n")
    assert store.save(parsed("new.csv"), uploaded=True).id != new_id
