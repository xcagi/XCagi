"""全站 API 速率限制（按 IP + 路径前缀）。"""

from __future__ import annotations

import os

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.security.lan_ip import get_client_ip
from app.utils.resilience.rate_limiter import check_http_rate_limit


def _global_rate_limit_enabled() -> bool:
    if (os.environ.get("XCAGI_DESKTOP_MODE") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return False
    return (os.environ.get("XCAGI_GLOBAL_RATE_LIMIT") or "1").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _max_requests() -> int:
    try:
        return int(os.environ.get("XCAGI_GLOBAL_RATE_LIMIT_MAX", "300"))
    except ValueError:
        return 300


def _window_seconds() -> int:
    try:
        return int(os.environ.get("XCAGI_GLOBAL_RATE_LIMIT_WINDOW", "60"))
    except ValueError:
        return 60


class GlobalRateLimitMiddleware(BaseHTTPMiddleware):
    """对 /api/* 请求做粗粒度限流，health/metrics/docs 除外。"""

    # Route registration is trusted application state; raw request paths are not.
    # Refresh when the router list is replaced or extended (deferred Mod routes).
    _route_groups_snapshot: tuple[object, int, frozenset[str]] | None = None

    def _endpoint(self, request: Request, path: str) -> str:
        routes = getattr(request.app, "routes", ())
        snapshot = self._route_groups_snapshot
        if snapshot is None or snapshot[0] is not routes or snapshot[1] != len(routes):
            groups = set()
            for route in routes:
                route_path = getattr(route, "path", "")
                if route_path.startswith("/api/"):
                    group = route_path.split("/", 3)[2]
                    if group and "{" not in group and "}" not in group:
                        groups.add(group)
            snapshot = (routes, len(routes), frozenset(groups))
            self._route_groups_snapshot = snapshot
        group = path.split("/", 3)[2]
        return f"global:{group}" if group in snapshot[2] else "global-unregistered"

    async def dispatch(self, request: Request, call_next):
        if not _global_rate_limit_enabled():
            return await call_next(request)

        path = request.url.path or ""
        if not path.startswith("/api/"):
            return await call_next(request)
        if path in ("/api/ping", "/api/desktop/status"):
            return await call_next(request)
        if path.startswith(("/api/health", "/api/system/health", "/metrics")):
            return await call_next(request)
        if path.startswith("/api/platform-shell/"):
            return await call_next(request)

        client = (
            get_client_ip(request.scope, os.environ.get("LAN_TRUSTED_PROXIES", "").split(","))
            or "unknown"
        )
        endpoint = self._endpoint(request, path)
        key = f"{client}:{endpoint}"

        result = await check_http_rate_limit(
            key,
            endpoint,
            max_requests=_max_requests(),
            window_seconds=_window_seconds(),
        )
        if not result.get("allowed", True):
            retry_after = int(result.get("retry_after") or 60)
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": str(max(1, retry_after))},
                content={
                    "success": False,
                    "code": "RATE_LIMITED",
                    "message": "请求过于频繁，请稍后再试",
                    "retry_after": retry_after,
                },
            )
        response = await call_next(request)
        if "X-RateLimit-Remaining" not in response.headers:
            remaining = result.get("remaining")
            if remaining is not None:
                response.headers["X-RateLimit-Remaining"] = str(remaining)
        return response
