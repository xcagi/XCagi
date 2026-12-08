"""Cancel actual multipart requests at either side of the attachment commit boundary."""

import asyncio
import hashlib
import threading
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import anyio
import httpx
import openpyxl
import pytest
from fastapi import FastAPI
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.application.attachment_artifacts import router as routes
from app.application.attachment_artifacts.models import ArtifactScope
from app.application.attachment_artifacts.store import ArtifactStore
from app.db.models.elt import EltUpload
from app.infrastructure.tenant_scope import tenant_scope


@pytest.mark.parametrize("cancel_kind", ["asyncio", "anyio"])
@pytest.mark.parametrize("phase", ["parsing", "saving"])
async def test_request_cancellation_keeps_original_until_worker_finishes(
    tmp_path,
    monkeypatch,
    cancel_kind,
    phase,
):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    user = SimpleNamespace(id=11, tenant_id=7)
    monkeypatch.setattr(
        "app.infrastructure.auth.dependencies.resolve_session_user", lambda req: user
    )
    engine = create_engine(f"sqlite:///{tmp_path / 'uploads.db'}")
    EltUpload.__table__.create(engine)
    monkeypatch.setattr("app.db.session.SessionLocal", lambda: Session(engine))
    output = BytesIO()
    wb = openpyxl.Workbook()
    wb.active.append(["amount"])
    wb.active.append([12])
    wb.save(output)
    wb.close()
    payload = output.getvalue()
    event_loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    paths = []
    scopes = []
    real_parse = routes.parse_file
    real_save = ArtifactStore.save

    def hold():
        event_loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)
        assert paths[0].read_bytes() == payload

    def parse(path, **kwargs):
        paths.append(path)
        if phase == "parsing":
            hold()
        return real_parse(path, **kwargs)

    def save(store, record, **kwargs):
        if phase == "saving":
            hold()
        return real_save(store, record, **kwargs)

    monkeypatch.setattr(routes, "parse_file", parse)
    monkeypatch.setattr(ArtifactStore, "save", save)
    app = FastAPI()
    app.include_router(routes.router)
    responses = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://host"
    ) as client:

        async def upload():
            with anyio.CancelScope() as scope:
                scopes.append(scope)
                responses.append(
                    await client.post(
                        "/api/attachments/",
                        files=[
                            ("files", ("original.xlsx", payload)),
                            ("files", ("never.csv", b"amount\n12\n")),
                        ],
                    )
                )

        task = asyncio.create_task(upload())
        try:
            await asyncio.wait_for(entered.wait(), 10)
            if cancel_kind == "asyncio":
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
            else:
                scopes[0].cancel()
            await asyncio.sleep(0.01)
            assert paths[0].is_file()
            assert not task.done()
        finally:
            release.set()
        if cancel_kind == "asyncio":
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 10)
        else:
            await asyncio.wait_for(task, 10)
    assert not paths[0].exists() and len(paths) == 1 and not responses
    store = ArtifactStore(tmp_path, scope=ArtifactScope("11", "7"))
    entries = store.list_all()
    with tenant_scope(7), Session(engine) as db:
        rows = list(db.scalars(select(EltUpload)))
        if phase == "parsing":
            assert not rows and not entries
        else:
            (row,) = rows
            (entry,) = entries
            assert row.tenant_id == 7 and row.owner_user_id == 11
            assert row.sha256 == hashlib.sha256(payload).hexdigest()
            assert Path(row.storage_path).read_bytes() == payload
            assert store.load_rows(entry["id"]) == {"Sheet": [["12"]]}
            assert store.get(entry["id"]).name == row.file_name == "original.xlsx"
    engine.dispose()
