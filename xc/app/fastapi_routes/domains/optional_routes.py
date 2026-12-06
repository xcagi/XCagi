"""Register the optional compatibility endpoints owned by the five domain routers."""

from __future__ import annotations

from copy import copy

from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute

from app.http.route_inventory import iter_effective_routes


def register_optional_domain_routes(app: FastAPI) -> None:
    from .conversation.conversation_routes import router as conversation
    from .excel.excel_routes import router as excel
    from .shipment.shipment_routes import router as shipment
    from .static.static_routes import router as static
    from .system.system_routes import router as system

    mounted = {
        (route.path, method)
        for route in iter_effective_routes(app.routes)
        for method in route.methods or ()
    }
    optional = APIRouter()
    for domain in (conversation, excel, static, system, shipment):
        for route in domain.routes:
            if not isinstance(route, APIRoute):
                optional.routes.append(route)
                continue
            methods = {method for method in route.methods if (route.path, method) not in mounted}
            if not methods:
                continue
            mounted.update((route.path, method) for method in methods)
            if methods != route.methods:
                # Keep the original domain router intact for standalone applications.
                route = copy(route)
                route.methods = methods
            optional.routes.append(route)
    if optional.routes:
        app.include_router(optional)
