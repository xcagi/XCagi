"""WorklistRoutes: explicit collaborators for one mobile capability."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.application.mobile_extensions.protocols import (
    EmployeeSsotPayloadCall,
    MobilePrincipal,
    UserDependency,
)
from app.fastapi_routes.mobile_extensions.read_models import MobileReadModels
from app.utils.device_system.mobile_api import format_mobile_response, paginate_list


def _forbidden() -> JSONResponse:
    return JSONResponse(
        format_mobile_response(None, "当前账号无权查看此工作清单", success=False, code=403),
        status_code=403,
    )


@dataclass(frozen=True)
class WorklistRoutesPorts:
    read_models: MobileReadModels
    employee_ssot_payload: EmployeeSsotPayloadCall


class WorklistRoutes:
    def __init__(self, ports: WorklistRoutesPorts, get_user: UserDependency) -> None:
        self.ports = ports
        self.router = router = APIRouter()

        @router.get("/approval/requests", response_model=None)
        async def mobile_approval_list(
            request: Request,
            status: str | None = None,
            page: int = Query(1, ge=1),
            page_size: int = Query(50, ge=1, le=200),
            user: MobilePrincipal | None = Depends(get_user),
        ) -> object:
            def read_page():
                if user is None:
                    return JSONResponse(
                        format_mobile_response(None, "未授权", success=False, code=401),
                        status_code=401,
                    )
                scope = ports.read_models.worklist_scope(user)
                if scope is None:
                    return _forbidden()
                offset = (page - 1) * page_size
                items = []
                total = 0
                with closing(ports.read_models.approval_rows(scope, status)) as rows:
                    for row in rows:
                        if offset <= total < offset + page_size:
                            items.append(row)
                        total += 1
                return format_mobile_response(data=paginate_list(items, total, page, page_size))

            return await run_in_threadpool(read_page)

        self.mobile_approval_list = mobile_approval_list

        @router.get("/customers", response_model=None)
        async def mobile_customers(
            page: int = Query(1, ge=1),
            per_page: int = Query(20, ge=1, le=100),
            user: MobilePrincipal | None = Depends(get_user),
        ) -> object:
            def read_page():
                if user is None:
                    return JSONResponse(
                        format_mobile_response(None, "未授权", success=False, code=401),
                        status_code=401,
                    )
                from app.bootstrap import get_customer_app_service
                from app.infrastructure.tenant_scope import owned_tenant_scope

                scope = ports.read_models.worklist_scope(user, "customer.view")
                if scope is None:
                    return _forbidden()
                with owned_tenant_scope(scope[1]):
                    result = get_customer_app_service().get_all(page=page, per_page=per_page)
                if not result["success"]:
                    return JSONResponse(
                        format_mobile_response(None, result["message"], success=False, code=503),
                        status_code=503,
                    )
                items = [
                    {"id": row["id"], "name": row["customer_name"], "phone": row["contact_phone"]}
                    for row in result["data"]
                ]
                total = result["total"]
                return format_mobile_response(data=paginate_list(items, total, page, per_page))

            return await run_in_threadpool(read_page)

        self.mobile_customers = mobile_customers

        @router.get("/shipments", response_model=None)
        async def mobile_shipments(
            page: int = Query(1, ge=1),
            per_page: int = Query(20, ge=1, le=100),
            user: MobilePrincipal | None = Depends(get_user),
        ) -> object:
            def read_page():
                if user is None:
                    return JSONResponse(
                        format_mobile_response(None, "未授权", success=False, code=401),
                        status_code=401,
                    )
                scope = ports.read_models.worklist_scope(user, "shipment.view")
                if scope is None:
                    return _forbidden()
                items, total = ports.read_models.shipment_page(
                    scope[1], (page - 1) * per_page, per_page
                )
                return format_mobile_response(data=paginate_list(items, total, page, per_page))

            return await run_in_threadpool(read_page)

        self.mobile_shipments = mobile_shipments

        @router.get("/employee-ssot", response_model=None)
        async def mobile_employee_ssot(
            request: Request,
            response: Response,
            user: MobilePrincipal | None = Depends(get_user),
        ) -> object:
            if user is None:
                return JSONResponse(
                    format_mobile_response(None, "未授权", success=False, code=401),
                    status_code=401,
                )
            response.headers["Cache-Control"] = "private, no-store"
            return format_mobile_response(data=ports.employee_ssot_payload(request, user))

        self.mobile_employee_ssot = mobile_employee_ssot
