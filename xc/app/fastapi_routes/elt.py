"""企业版数据对接中心 API。"""

from __future__ import annotations

from collections.abc import Iterator
from mimetypes import guess_type
from typing import IO, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from starlette.types import Receive, Scope, Send

from app.application.elt.service import get_elt_service
from app.db.session import get_db_dependency
from app.fastapi_routes.elt_dependencies import elt_error_boundary, require_elt_center
from app.fastapi_routes.elt_dependencies import elt_user_id as _user_id
from app.infrastructure.auth.dependencies import require_permission
from app.mod_sdk.product_skus import resolve_product_sku


# Keep distinct FastAPI override keys for the separately mounted routers.
def _feature_gate() -> None:
    require_elt_center(resolve_product_sku)


def _error_boundary() -> Iterator[None]:
    yield from elt_error_boundary()


router = APIRouter(
    prefix="/api/elt",
    tags=["elt"],
    dependencies=[Depends(_feature_gate), Depends(_error_boundary)],
)

_read = require_permission("elt.read")
_execute = require_permission("elt.execute")


@router.get("/capabilities")
def capabilities(_user: Any = Depends(_read)):
    return {"success": True, "data": get_elt_service().capabilities()}


@router.get("/runs/{run_id}")
def get_run(
    run_id: str,
    db: Session = Depends(get_db_dependency),
    user: Any = Depends(_read),
):
    return {
        "success": True,
        "data": get_elt_service().get_run(db, run_id=run_id, owner_user_id=_user_id(user)),
    }


@router.get("/runs/{run_id}/download")
def download_run_export(
    run_id: str,
    db: Session = Depends(get_db_dependency, scope="function"),
    user: Any = Depends(_read),
):
    content, file_name = get_elt_service().download_content(
        db, run_id=run_id, owner_user_id=_user_id(user)
    )
    return _attachment_response(
        content, file_name, guess_type(file_name)[0] or "application/octet-stream"
    )


sources_router = APIRouter(
    prefix="/api/elt/sources",
    tags=["elt"],
    dependencies=[Depends(_feature_gate), Depends(_error_boundary)],
)


@sources_router.post("", status_code=201)
def create_source(
    file: UploadFile = File(...),
    request_key: str = Form(..., min_length=1, max_length=80),
    db: Session = Depends(get_db_dependency, scope="function"),
    user: Any = Depends(_execute),
):
    data = get_elt_service().create_source(
        db,
        owner_user_id=_user_id(user),
        file_name=file.filename or "upload",
        content_type=file.content_type,
        stream=file.file,
        request_key=request_key,
    )
    return {"success": True, "data": data}


@sources_router.get("/{asset_id}")
def get_source(
    asset_id: str,
    db: Session = Depends(get_db_dependency),
    user: Any = Depends(_read),
):
    data = get_elt_service().get_source(db, asset_id=asset_id, owner_user_id=_user_id(user))
    return {"success": True, "data": data}


@sources_router.post("/{asset_id}/revisions", status_code=201)
def append_source_revision(
    asset_id: str,
    expected_version: int = Form(..., ge=1),
    file: UploadFile = File(...),
    request_key: str = Form(..., min_length=1, max_length=80),
    db: Session = Depends(get_db_dependency, scope="function"),
    user: Any = Depends(_execute),
):
    data = get_elt_service().append_source_revision(
        db,
        asset_id=asset_id,
        expected_version=expected_version,
        owner_user_id=_user_id(user),
        file_name=file.filename or "upload",
        content_type=file.content_type,
        stream=file.file,
        request_key=request_key,
    )
    return {"success": True, "data": data}


@sources_router.get("/{asset_id}/revisions")
def list_source_revisions(
    asset_id: str,
    db: Session = Depends(get_db_dependency),
    user: Any = Depends(_read),
):
    data = get_elt_service().list_source_revisions(
        db, asset_id=asset_id, owner_user_id=_user_id(user)
    )
    return {"success": True, "data": data}


@sources_router.get("/{asset_id}/revisions/{revision_id}")
def get_source_revision(
    asset_id: str,
    revision_id: str,
    db: Session = Depends(get_db_dependency),
    user: Any = Depends(_read),
):
    data = get_elt_service().get_source_revision(
        db, asset_id=asset_id, revision_id=revision_id, owner_user_id=_user_id(user)
    )
    return {"success": True, "data": data}


@sources_router.get("/{asset_id}/revisions/{revision_id}/content")
def get_source_content(
    asset_id: str,
    revision_id: str,
    db: Session = Depends(get_db_dependency, scope="function"),
    user: Any = Depends(_read),
):
    content, file_name = get_elt_service().get_source_content(
        db, asset_id=asset_id, revision_id=revision_id, owner_user_id=_user_id(user)
    )
    return _attachment_response(content, file_name)


def _attachment_response(
    content: IO[bytes], file_name: str, media_type: str = "application/octet-stream"
) -> StreamingResponse:
    size = content.seek(0, 2)
    content.seek(0)

    def chunks() -> Iterator[bytes]:
        yield from iter(lambda: content.read(64 * 1024), b"")

    class ClosingResponse(StreamingResponse):
        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            try:
                await super().__call__(scope, receive, send)
            finally:
                content.close()

    return ClosingResponse(
        chunks(),
        media_type=media_type,
        headers={
            "Content-Length": str(size),
            "Content-Disposition": f"attachment; filename*=utf-8''{quote(file_name, safe='')}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )
