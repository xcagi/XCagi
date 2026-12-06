"""Product writes dispatched through the governed Agent workflow."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from logging import Logger
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse

from .port_contracts import Payload, ProductAgentCall, ProductServiceFacade


def service_enabled(
    factory: Callable[[], ProductServiceFacade],
    recoverable_errors: tuple[type[Exception], ...],
    logger: Logger,
) -> bool:
    try:
        return bool(factory().is_erp_products_via_service_enabled())
    except recoverable_errors:
        logger.debug("products compat service flag check skipped", exc_info=True)
        return False


def mutation_preflight(
    request: Request,
    action: str,
    payload: Payload,
    *,
    via_service: Callable[[], bool],
    verify_write: Callable[[Request], None],
    business_block: Callable[[], dict | None],
    parse_id: Callable[[object], int | None],
) -> dict | None:
    if via_service():
        return None
    verify_write(request)
    gate = business_block()
    if gate:
        return gate
    if action in {"update", "delete"}:
        pid = parse_id(payload.get("id"))
        if pid is None:
            raise HTTPException(status_code=400, detail="id 无效或缺失")
        payload["id"] = pid
    if action == "batch_delete":
        ids = payload.get("ids") or payload.get("product_ids") or []
        if not isinstance(ids, list) or not ids:
            raise HTTPException(status_code=400, detail="ids 须为非空数组")
        payload["ids"] = ids
    return None


@dataclass(frozen=True)
class ProductMutations:
    normalize_create: Callable[[Payload], Payload]
    preflight: Callable[[Request, str, Payload], dict | None]
    run_agent: ProductAgentCall
    response: Callable[[Payload, int], JSONResponse]

    def submit(
        self, request: Request, body: Payload, *, action: str, route_path: str
    ) -> Payload | JSONResponse:
        payload = dict(body or {})
        if action == "create":
            payload = self.normalize_create(payload)
        gate = self.preflight(request, action, payload)
        if gate:
            return gate
        result, status = self.run_agent(
            request=request, action=action, params=payload, route_path=route_path
        )
        return self.response(result, status)


class ProductMutationRoutes:
    """Product writes dispatched through the governed Agent workflow."""

    def __init__(self, *, mutations: Callable[[], ProductMutations]) -> None:
        router = self.router = APIRouter()

        @router.post("/products/update", response_model=None)
        @router.post("/products/update/", response_model=None, include_in_schema=False)
        def products_update(
            request: Request, body: dict = Body(default_factory=dict)
        ) -> dict[str, Any] | JSONResponse:
            return mutations().submit(request, body, action="update", route_path="/products/update")

        self.products_update = products_update

        @router.post("/products/add", response_model=None)
        @router.post("/products/add/", response_model=None, include_in_schema=False)
        def products_add(
            request: Request, body: dict = Body(default_factory=dict)
        ) -> dict[str, Any] | JSONResponse:
            return mutations().submit(request, body, action="create", route_path="/products/add")

        self.products_add = products_add

        @router.post("/products/delete", response_model=None)
        @router.post("/products/delete/", response_model=None, include_in_schema=False)
        def products_delete(
            request: Request, body: dict = Body(default_factory=dict)
        ) -> dict[str, Any] | JSONResponse:
            return mutations().submit(request, body, action="delete", route_path="/products/delete")

        self.products_delete = products_delete

        @router.post("/products/batch-delete", response_model=None)
        @router.post("/products/batch-delete/", response_model=None, include_in_schema=False)
        def products_batch_delete(
            request: Request, body: dict = Body(default_factory=dict)
        ) -> dict[str, Any] | JSONResponse:
            return mutations().submit(
                request, body, action="batch_delete", route_path="/products/batch-delete"
            )

        self.products_batch_delete = products_batch_delete
