"""Product read endpoints, unit choices and name resolution."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from logging import Logger
from typing import Any, cast

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from .port_contracts import Payload, ProductListDispatcher, ProductLookup, ProductServiceFacade


@dataclass(frozen=True)
class ProductQueries:
    verify_read: Callable[[Request], None]
    legacy_list: Callable[[int, int, str | None, str | None], tuple[list[dict], int, str | None]]
    business_block: Callable[[], dict | None]
    dispatcher_factory: Callable[[], ProductListDispatcher]
    service_factory: Callable[[], ProductServiceFacade]
    lookup_factory: Callable[[], ProductLookup]
    recoverable_errors: tuple[type[Exception], ...]
    logger: Logger

    def list(
        self, request: Request, page: int, per_page: int, keyword: str | None, unit: str | None
    ) -> Payload:
        try:
            mod_out = self.dispatcher_factory()(
                "products",
                "list",
                request=request,
                page=page,
                per_page=per_page,
                keyword=keyword,
                unit=unit,
            )
            if mod_out is not None:
                return mod_out
        except self.recoverable_errors:
            self.logger.debug("erp domain products.list dispatch skipped", exc_info=True)
        try:
            service = self.service_factory()
            if service.is_erp_products_via_service_enabled():
                return service.products_list(
                    request, page=page, per_page=per_page, keyword=keyword, unit=unit
                )
        except self.recoverable_errors:
            self.logger.debug("products list via service skipped", exc_info=True)
        self.verify_read(request)
        try:
            items, total, schema_hint = self.legacy_list(page, per_page, keyword, unit)
            out: Payload = {"success": True, "data": items, "total": total}
            if schema_hint:
                out["schema_hint"] = schema_hint
            return out
        except self.recoverable_errors:
            self.logger.exception("products list failed (postgresql)")
            return {
                "success": False,
                "message": "产品服务暂时不可用，请稍后重试",
                "data": [],
                "total": 0,
            }

    def get(self, request: Request, product_id: int) -> Payload | JSONResponse:
        try:
            service = self.service_factory()
            if service.is_erp_products_via_service_enabled():
                return service.products_get(request, product_id)
        except self.recoverable_errors:
            self.logger.debug("products get via service skipped", exc_info=True)
        self.verify_read(request)
        result = self.lookup_factory().get_product(product_id)
        return result if result.get("success") else JSONResponse(result, status_code=404)

    def resolve_name_hints(self, request: Request, body: Payload) -> Payload:
        self.verify_read(request)
        raw = body.get("hints") or body.get("names") or []
        if not isinstance(raw, list):
            return {"success": False, "message": "hints 须为字符串数组", "data": []}
        hints = [str(value).strip() for value in raw if str(value).strip()]
        if not hints:
            return {"success": False, "message": "hints 不能为空", "data": []}
        gate = self.business_block()
        if gate:
            return {**gate, "data": []}
        raise HTTPException(
            status_code=501,
            detail="products/resolve-name-hints 已停用，请使用销售合同流程中的 name_hint 解析能力。",
        )


class ProductQueryRoutes:
    """Product read endpoints, unit choices and name resolution."""

    def __init__(
        self,
        *,
        queries: Callable[[], ProductQueries],
        verify_read: Callable[[Request], None],
        product_units: Callable[[], dict[str, Any]],
        shipment_units: Callable[[], dict[str, Any]],
        purchase_units: Callable[[], object],
    ) -> None:
        router = self.router = APIRouter()

        @router.get("/mod/xcagi-erp-domain-bridge/products/units", include_in_schema=False)
        @router.get("/products/units")
        def products_units(request: Request) -> dict:
            verify_read(request)
            return cast("dict[Any, Any]", product_units())

        self.products_units = products_units

        @router.get("/shipment/shipment-records/units")
        @router.get("/shipment/shipment-records/units/", include_in_schema=False)
        def shipment_records_units() -> dict:
            return shipment_units()

        self.shipment_records_units = shipment_records_units

        @router.get("/mod/taiyangniao-pro/shipment/shipment-records/units")
        @router.get(
            "/mod/taiyangniao-pro/shipment/shipment-records/units/", include_in_schema=False
        )
        def taiyangniao_shipment_records_units_host_alias(request: Request) -> dict:
            """Stable host alias for desktop clients with independently updated private Mods."""
            from app.domain.app_pure.attendance_reference_data import attendance_unit_names
            from app.infrastructure.auth.dependencies import resolve_session_user
            from app.mod_sdk.attendance_account_binding import resolve_attendance_owner
            from app.mod_sdk.private_sqlite import resolve_mod_private_sqlite_path

            user = resolve_session_user(request)
            owner = (
                resolve_attendance_owner(
                    resolve_mod_private_sqlite_path("taiyangniao_pro.db"), user
                )
                if user and user.is_active
                else ""
            )
            units = attendance_unit_names(product_units(), owner_username=owner)
            return {"success": True, "data": units, "units": units, "source": "host_compat"}

        self.taiyangniao_shipment_records_units_host_alias = (
            taiyangniao_shipment_records_units_host_alias
        )

        @router.get("/purchase_units")
        @router.get("/purchase_units/", include_in_schema=False)
        def purchase_units_list() -> dict:
            return {"success": True, "data": purchase_units()}

        self.purchase_units_list = purchase_units_list

        @router.get("/products/list")
        def products_list(
            request: Request,
            page: int = Query(default=1, ge=1),
            per_page: int = Query(default=20, ge=1, le=2000),
            keyword: str | None = Query(None),
            unit: str | None = Query(None),
        ) -> dict:
            return queries().list(request, page, per_page, keyword, unit)

        self.products_list = products_list

        @router.get("/products/{product_id:int}", response_model=None)
        @router.get("/products/{product_id:int}/", response_model=None, include_in_schema=False)
        def products_get_by_id(request: Request, product_id: int) -> dict | JSONResponse:
            return queries().get(request, product_id)

        self.products_get_by_id = products_get_by_id

        @router.post(
            "/products/resolve-name-hints",
            deprecated=True,
            responses={
                501: {"description": "兼容解析已停用；请使用销售合同流程的 name_hint 解析。"}
            },
        )
        @router.post("/products/resolve-name-hints/", include_in_schema=False, deprecated=True)
        def products_resolve_name_hints(
            request: Request, body: dict = Body(default_factory=dict)
        ) -> dict:
            return queries().resolve_name_hints(request, body)

        self.products_resolve_name_hints = products_resolve_name_hints
