"""Authenticated loopback endpoints for the isolated qualification probe."""

import secrets
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from app.infrastructure.xiaox.policy import ModelRoute
from app.utils.operational_errors import BOUNDARY_ERRORS


def retain_pending_receipt(gateway_kind: str, observation: dict | None, error: Exception) -> bool:
    uncertain = (
        httpx.ReadTimeout,
        httpx.WriteTimeout,
        httpx.ReadError,
        httpx.WriteError,
        httpx.RemoteProtocolError,
        TimeoutError,
    )
    if (
        gateway_kind != "market"
        or observation is None
        or observation.get("request_dispatched") is not True
        or not isinstance(error, uncertain)
    ):
        return False
    observation["receipt_pending"] = True
    return True


def probe_app(route: ModelRoute, probe: Any, model_token: str, mcp_token: str) -> FastAPI:
    from app.infrastructure.xiaox.mcp_server import McpSessionResponse, mcp_session_lifespan
    from app.infrastructure.xiaox.qualification import (
        _forward_model,
        _probe_mcp_server,
        _QualificationError,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with mcp_session_lifespan(_probe_mcp_server(probe)) as manager:
            app.state.xiaox_mcp_manager = manager
            yield

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

    def authenticated(request: Request, token: str) -> bool:
        return secrets.compare_digest(request.headers.get("authorization", ""), "Bearer " + token)

    @app.api_route("/mcp", methods=["GET", "POST", "DELETE"])
    async def mcp(request: Request):
        if not authenticated(request, mcp_token):
            return Response(status_code=401)
        return McpSessionResponse(request.app.state.xiaox_mcp_manager)

    @app.post("/v1/responses")
    async def model(request: Request):
        if not authenticated(request, model_token):
            return Response(status_code=401)
        try:
            return await _forward_model(request, route, probe)
        except BOUNDARY_ERRORS as exc:
            probe.error_code = (
                exc.code if isinstance(exc, _QualificationError) else "runtime_model_probe_failed"
            )
            observation = getattr(request.state, "model_observation", None)
            if retain_pending_receipt(route.gateway_kind, observation, exc):
                probe.error_code = "runtime_qualification_receipt_pending"
            if observation is not None:
                observation["error_type"] = type(exc).__name__
                observation["error_code"] = probe.error_code
            return JSONResponse(
                {"error": {"message": "Qualification model request failed"}}, status_code=502
            )

    return app
