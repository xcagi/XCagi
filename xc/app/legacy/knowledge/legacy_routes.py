"""Compatibility HTTP shapes over the governed Persy document store."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from app.application.dataset_rag.models import DatasetAccessContext, _clean_key
from app.application.knowledge.protocols import AccessResolver
from app.fastapi_routes.knowledge.schemas import (
    IngestRequest,
    IngestResponse,
    QueryRequest,
    QueryResponse,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS

if TYPE_CHECKING:
    from app.application.dataset_rag_app_service import DatasetRagApplicationService


class LegacyRoutes:
    """Adapt the original text endpoints to the current tenant's persisted dataset."""

    def __init__(
        self,
        *,
        service: Callable[[], DatasetRagApplicationService],
        access: AccessResolver,
        dataset_id: str,
        rag_enabled: Callable[[], bool],
        require_tenant: Callable[[Request], None],
    ) -> None:
        router = self.router = APIRouter()

        def tenant_access(request: Request) -> tuple[DatasetAccessContext, str]:
            principal = access(request)
            tenant = _clean_key(principal.tenant_id, default="") if principal else ""
            if principal is None or not tenant:
                raise HTTPException(403, "需要知识库租户身份")
            return principal, tenant

        @router.post(
            "/ingest", response_model=IngestResponse, dependencies=[Depends(require_tenant)]
        )
        def ingest(req: IngestRequest, request: Request) -> IngestResponse | JSONResponse:
            principal, tenant = tenant_access(request)
            receipt = IngestResponse(
                success=False, chunk_count=0, source=req.source, strategy=req.chunk_strategy
            )
            if not req.text.strip():
                receipt.message = "正文不能为空"
                return receipt
            try:
                result = service().ingest_document(
                    dataset_id=dataset_id,
                    tenant_id=tenant,
                    access_context=principal,
                    text=req.text,
                    source=req.source.strip() or "legacy-ingest",
                    chunk_strategy=req.chunk_strategy,
                    chunk_size=req.chunk_size,
                    chunk_overlap=req.chunk_overlap,
                    metadata={"entrypoint": "legacy_ingest"},
                )
            except RECOVERABLE_ERRORS:
                result = {}
            if result.get("error_code") == "dataset_permission_denied":
                raise HTTPException(403, "权限不足")
            count = result.get("chunk_count")
            document = result.get("document")
            if (
                result.get("success") is not True
                or result.get("dataset_id") != dataset_id
                or not isinstance(document, dict)
                or document.get("tenant_id") != tenant
                or not document.get("document_id")
                or type(count) is not int
                or count < 1
                or document.get("chunk_count") != count
            ):
                receipt.message = "未能确认入库结果，请先查询该来源的已保存文档"
                return JSONResponse(receipt.model_dump(), status_code=503)
            receipt.success = True
            if result.get("duplicate"):
                receipt.message = f"已复用来源「{document['source']}」中的相同正文，新增 0 个 chunk"
            else:
                receipt.chunk_count = count
                receipt.message = f"已入库 {count} 个 chunk"
            return receipt

        self.ingest = ingest

        @router.post("/query", response_model=QueryResponse, dependencies=[Depends(require_tenant)])
        def query(req: QueryRequest, request: Request) -> QueryResponse | JSONResponse:
            principal, tenant = tenant_access(request)
            response = QueryResponse(
                success=False, query=req.query, chunks=[], citations=[], rag_enabled=rag_enabled()
            )
            if not req.query.strip():
                return response
            try:
                result = service().query(
                    dataset_id=dataset_id,
                    tenant_id=tenant,
                    access_context=principal,
                    query=req.query,
                    top_k=req.top_k,
                )
            except RECOVERABLE_ERRORS:
                result = {}
            if result.get("error_code") == "dataset_permission_denied":
                raise HTTPException(403, "权限不足")
            if (
                result.get("success") is not True
                or result.get("dataset_id") != dataset_id
                or result.get("tenant_id") != tenant
            ):
                return JSONResponse(response.model_dump(), status_code=503)
            response.success = True
            response.chunks = [
                {key: chunk[key] for key in ("chunk_index", "text", "score", "source")}
                for chunk in result["chunks"]
            ]
            return response

        self.query = query
