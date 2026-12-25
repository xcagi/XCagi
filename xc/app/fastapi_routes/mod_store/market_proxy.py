"""桌面/企业宿主：把「AI 员工制作」「模块制作」用到的修茈市场接口转发到市场服务。"""

from __future__ import annotations

from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from app.infrastructure.market_bridge.settings import _market_api_base_url

# 制作功能依赖的市场接口前缀（去掉前导斜杠，匹配 /api/mod-store/market-proxy/ 之后的路径）。
_ALLOWED_PREFIXES = (
    "api/workbench/",
    "api/mods",
    "api/employees",
    "api/llm/",
    "api/knowledge/",
    "api/auth/",
    "api/admin/",
    "api/market/",
    "api/wallet",
    "api/templates",
    "api/script-workflows",
    "api/workflow",
    "api/openapi-connectors",
    "api/developer/",
    "api/payment",
    "api/refunds",
    "api/notifications",
    "api/eskills",
    "api/package-audit",
    "api/asset-installations",
    "api/agent/",
    "api/author/",
    "api/authoring/",
    "api/system/",
    "api/config",
    "api/my-store",
    "api/sync/",
    "api/account/",
)

_FORWARD_REQUEST_HEADERS = (
    "content-type",
    "accept",
    "accept-language",
    "x-csrf-token",
    "x-request-id",
)
_FORWARD_RESPONSE_HEADERS = (
    "content-type",
    "cache-control",
    "content-disposition",
    "x-request-id",
    "x-ratelimit-limit",
    "x-ratelimit-remaining",
)
router = APIRouter(tags=["mod-store"])


def _allowed_path(path: str) -> bool:
    normalized = path.lstrip("/")
    if ".." in normalized or "\\" in normalized or "//" in normalized:
        return False
    return any(normalized == prefix or normalized.startswith(prefix) for prefix in _ALLOWED_PREFIXES)


async def _market_authorization(request: Request) -> str:
    from app.application.market_account import _authorization_from_request_resolved

    return await _authorization_from_request_resolved(request, {})


async def market_authoring_proxy(request: Request, path: str) -> StreamingResponse:
    if not _allowed_path(path):
        raise HTTPException(status_code=404, detail="不支持代理该市场接口")
    authorization = await _market_authorization(request)
    if not authorization:
        raise HTTPException(status_code=401, detail="请先登录修茈市场账号")
    target = f"{_market_api_base_url()}/{path.lstrip('/')}"
    if request.url.query:
        target = f"{target}?{request.url.query}"
    headers: dict[str, str] = {"Authorization": authorization}
    for name in _FORWARD_REQUEST_HEADERS:
        value = request.headers.get(name)
        if value:
            headers[name] = value
    method = request.method.upper()
    content: Any = None if method in {"GET", "HEAD", "OPTIONS"} else request.stream()
    client = httpx.AsyncClient(timeout=httpx.Timeout(3600.0, connect=10.0), trust_env=False)
    try:
        upstream = client.build_request(method, target, headers=headers, content=content)
        response = await client.send(upstream, stream=True)
    except httpx.HTTPError as exc:
        await client.aclose()
        raise HTTPException(status_code=502, detail=f"修茈市场暂时不可用：{exc}") from exc
    response_headers = {
        name: response.headers[name]
        for name in _FORWARD_RESPONSE_HEADERS
        if name in response.headers
    }

    async def cleanup() -> None:
        await response.aclose()
        await client.aclose()

    return StreamingResponse(
        response.aiter_raw(),
        status_code=response.status_code,
        headers=response_headers,
        background=BackgroundTask(cleanup),
    )


for _proxy_method in ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"):
    router.add_api_route(
        "/market-proxy/{path:path}",
        market_authoring_proxy,
        methods=[_proxy_method],
        response_model=None,
    )
