"""附件工件 HTTP 接口：上传即入库，供对话工具按需取数。"""

from __future__ import annotations

import asyncio
import tempfile
import threading
from pathlib import Path
from typing import Any

from anyio import CancelScope, CapacityLimiter
from anyio.lowlevel import RunVar
from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from starlette.concurrency import run_in_threadpool

from app.application.attachment_artifacts.attachment_parser import (
    TemporaryDocument,
    UnsupportedDocument,
    parse_file,
)
from app.application.attachment_artifacts.models import ELT_WORKBOOK_SUFFIXES, ArtifactScope
from app.application.attachment_artifacts.store import ArtifactStore
from app.utils.operational_errors import BOUNDARY_ERRORS

router = APIRouter(prefix="/api/attachments", tags=["attachments"])

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_BATCH_FILES = 200
_CHUNK_BYTES = 1024 * 1024


# Keep at most two decoded workbooks resident per event loop while one is writing.
# Both jobs still use the host's existing shared thread pool.
_UPLOAD_WORKERS: RunVar[CapacityLimiter] = RunVar("attachment_ingest_workers")


class _TooLarge(Exception):
    """单个上传文件超过大小上限。"""


def _safe_name(upload: UploadFile, index: int) -> str:
    raw = (upload.filename or "").replace("\\", "/")
    return raw.rsplit("/", 1)[-1] or f"upload_{index}"


async def _save_upload(upload: UploadFile, target: Path) -> int:
    total = 0
    with target.open("wb") as handle:
        while chunk := await upload.read(_CHUNK_BYTES):
            total += len(chunk)
            if total > MAX_FILE_BYTES:
                raise _TooLarge
            handle.write(chunk)
    return total


def _ingest_identity(request: Request) -> tuple[int | None, int] | None:
    """取当前会话的租户与用户；没有登录账号时不接收工件。"""
    try:
        from app.infrastructure.auth.dependencies import resolve_session_user

        user = resolve_session_user(request)
    except BOUNDARY_ERRORS:
        return None
    if user is None:
        return None
    tenant = getattr(user, "tenant_id", None)
    owner = getattr(user, "id", None)
    if owner is None:
        return None
    return (int(tenant) if tenant is not None else None), int(owner)


def _request_scope(request: Request) -> ArtifactScope | None:
    identity = _ingest_identity(request)
    if identity is None:
        return None
    tenant, owner = identity
    return ArtifactScope(
        owner_user_id=str(owner),
        tenant_id="" if tenant is None else str(tenant),
    )


def _require_scope(request: Request) -> ArtifactScope:
    scope = _request_scope(request)
    if scope is None:
        raise HTTPException(status_code=401, detail="请先登录后使用附件")
    return scope


def _register_elt_upload(
    target: Path, name: str, content_type: str | None, identity: tuple[int | None, int] | None
) -> str:
    """把电子表格同时登记成 ELT 上传，数据对接中心可直接按文件名导入。"""
    if (
        identity is None
        or identity[0] is None
        or Path(name).suffix.lower() not in ELT_WORKBOOK_SUFFIXES
    ):
        return ""
    tenant, owner = identity
    try:
        from app.application.elt.service_uploads import UploadServiceMixin
        from app.db.session import get_db
        from app.infrastructure.tenant_scope import tenant_scope

        with tenant_scope(tenant), get_db() as db, target.open("rb") as stream:
            saved = UploadServiceMixin().save_upload(
                db,
                owner_user_id=owner,
                file_name=name,
                content_type=content_type,
                stream=stream,
            )
            return str(saved.get("upload_id") or "")
    except BOUNDARY_ERRORS:
        return ""


async def _ingest(
    upload: UploadFile,
    index: int,
    tmpdir: Path,
    store: ArtifactStore,
    identity: tuple[int | None, int] | None = None,
) -> dict[str, Any]:
    name = _safe_name(upload, index)
    base: dict[str, Any] = {"name": name}
    if name.startswith(("~$", "._")):
        return {**base, "status": "skipped", "message": "临时文件已跳过"}
    target = tmpdir / f"{index}_{name}"
    try:
        await _save_upload(upload, target)
    except _TooLarge:
        target.unlink(missing_ok=True)
        return {**base, "status": "too_large", "message": "文件超过 50MB 上限"}
    limiter = _UPLOAD_WORKERS.get(None)
    if limiter is None:
        limiter = CapacityLimiter(2)
        _UPLOAD_WORKERS.set(limiter)
    async with limiter:
        stopped = threading.Event()
        worker = asyncio.create_task(
            run_in_threadpool(
                _parse_and_save, target, name, upload.content_type, store, identity, stopped
            )
        )
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            stopped.set()
            # The caller owns target's temporary directory. Preserve it until the reader
            # exits or a save already in progress has finished its original ELT registration.
            with CancelScope(shield=True):
                while not worker.done():
                    try:
                        await asyncio.wait({worker})
                    except asyncio.CancelledError:
                        continue
            if not worker.cancelled():
                worker.exception()
            raise


def _parse_and_save(
    target: Path,
    name: str,
    content_type: str | None,
    store: ArtifactStore,
    identity: tuple[int | None, int] | None,
    stopped: threading.Event,
) -> dict[str, Any]:
    if stopped.is_set():
        raise asyncio.CancelledError
    base = {"name": name}
    try:
        record = parse_file(target, name=name)
    except TemporaryDocument as exc:
        return {**base, "status": "skipped", "message": str(exc)}
    except UnsupportedDocument as exc:
        return {**base, "status": "unsupported", "message": str(exc)}
    except (OSError, ValueError) as exc:
        return {**base, "status": "failed", "message": f"解析失败: {exc}"}
    if stopped.is_set():
        raise asyncio.CancelledError
    store.save(record, uploaded=True)
    elt_upload_id = _register_elt_upload(target, name, content_type, identity)
    return {
        **base,
        "status": "ok",
        "artifact": {
            "id": record.id,
            "size": record.size,
            "created_at": record.created_at,
            "elt_upload_id": elt_upload_id,
            "sheets": [
                {"name": sheet.name, "columns": sheet.columns, "row_count": sheet.row_count}
                for sheet in record.sheets
            ],
        },
    }


@router.post("/")
async def upload_attachments(
    request: Request, files: list[UploadFile] = File(...)
) -> dict[str, Any]:
    """批量上传；单文件失败不影响整批。"""
    if not files:
        raise HTTPException(status_code=400, detail="未选择文件")
    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(status_code=400, detail=f"单批最多 {MAX_BATCH_FILES} 个文件")
    for upload in files:
        declared = getattr(upload, "size", None)
        if declared is not None and declared > MAX_FILE_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"{_safe_name(upload, 0)} 超过 50MB 上限",
            )
    store = ArtifactStore(scope=_require_scope(request))
    identity = _ingest_identity(request)
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="xcagi_attachment_") as tmpdir:
        for index, upload in enumerate(files):
            results.append(await _ingest(upload, index, Path(tmpdir), store, identity))
    return {"ok": True, "results": results}


@router.get("/")
async def list_attachments_api(request: Request) -> dict[str, Any]:
    scope = _require_scope(request)
    attachments = await run_in_threadpool(lambda: ArtifactStore(scope=scope).list_all())
    return {"ok": True, "attachments": attachments}


@router.get("/{artifact_id}")
async def get_attachment(artifact_id: str, request: Request) -> dict[str, Any]:
    scope = _require_scope(request)
    record = await run_in_threadpool(lambda: ArtifactStore(scope=scope).get(artifact_id))
    if record is None:
        raise HTTPException(status_code=404, detail="附件不存在")
    return {"ok": True, "artifact": record.to_dict()}


@router.delete("/{artifact_id}")
async def delete_attachment(artifact_id: str, request: Request) -> dict[str, Any]:
    scope = _require_scope(request)
    deleted = await run_in_threadpool(lambda: ArtifactStore(scope=scope).delete(artifact_id))
    if not deleted:
        raise HTTPException(status_code=404, detail="附件不存在")
    return {"ok": True, "deleted": artifact_id}
