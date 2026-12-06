"""Product price documents and export template previews."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from .port_contracts import BusinessVisibility, Payload


@dataclass(frozen=True)
class ProductExports:
    verify_read: Callable[[Request], None]
    word_response: Callable[[str | None, str | None, str | None, str | None], Response]
    visibility_factory: Callable[[], BusinessVisibility]
    preview_factory: Callable[[], Callable[[str | None], Payload]]

    def document(
        self,
        request: Request,
        unit: str | None,
        keyword: str | None,
        export_date: str | None,
        template_id: str | None,
    ) -> Response:
        self.verify_read(request)
        return self.word_response(unit, keyword, export_date, template_id)

    def preview(self, request: Request, template_id: str | None) -> Payload:
        build_preview = self.preview_factory()
        self.verify_read(request)
        visibility = self.visibility_factory()
        if not visibility.business_data_exposed():
            raise HTTPException(
                status_code=503,
                detail=visibility.business_data_hidden_reason() or "扩展 Mod 未就绪。",
            )
        return build_preview(template_id)


class ProductExportRoutes:
    """Product price documents and export template previews."""

    def __init__(self, *, exports: Callable[[], ProductExports]) -> None:
        router = self.router = APIRouter()

        @router.get("/products/price-list-export")
        @router.get("/products/price-list-export/", include_in_schema=False)
        def products_price_list_export(
            request: Request,
            unit: str | None = Query(None),
            keyword: str | None = Query(None),
            export_date: str | None = Query(None, description="报价日期 YYYY-MM-DD，默认当天"),
            template_id: str | None = Query(
                None, description="模板 slug（GET /api/document-templates?role=price_list_docx）"
            ),
        ) -> Response:
            return exports().document(request, unit, keyword, export_date, template_id)

        self.products_price_list_export = products_price_list_export

        @router.get("/products/export.docx")
        @router.get("/products/export.docx/", include_in_schema=False)
        def products_export_docx(
            request: Request,
            unit: str | None = Query(None),
            keyword: str | None = Query(None),
            export_date: str | None = Query(None, description="报价日期 YYYY-MM-DD，默认当天"),
            template_id: str | None = Query(
                None, description="模板 slug（GET /api/document-templates?role=price_list_docx）"
            ),
        ) -> Response:
            return exports().document(request, unit, keyword, export_date, template_id)

        self.products_export_docx = products_export_docx

        @router.get("/products/price-list-template-preview")
        @router.get("/products/price-list-template-preview/", include_in_schema=False)
        def products_price_list_template_preview(
            request: Request,
            template_id: str | None = Query(
                None, description="模板 slug（与 price-list-export 一致）"
            ),
        ) -> dict:
            return exports().preview(request, template_id)

        self.products_price_list_template_preview = products_price_list_template_preview
