"""A desktop duty handoff uses the active market session and one upstream POST."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import Request
from fastapi.responses import JSONResponse

from app.application.admin_control.protocols import MarketTransport
from app.fastapi_routes.admin_control import market_gateway


@pytest.mark.parametrize("allowed", [True, False])
def test_duty_handoff(monkeypatch, allowed):
    request = Request({"type": "http", "method": "POST", "path": "/", "headers": []})
    gate = Mock(return_value=None if allowed else JSONResponse({}, status_code=403))
    monkeypatch.setattr(market_gateway, "require_live_market_admin_session", gate)
    bound = AsyncMock(return_value="test-session")
    monkeypatch.setattr(market_gateway, "bound_market_authorization", bound)
    upstream = AsyncMock(return_value={"conversation_id": 1, "text": "reply"})
    transport = MarketTransport(str, AsyncMock(), upstream, str)
    gateway = market_gateway.MarketGateway(
        errors=Mock(),
        gate=Mock(return_value=None),
        proxy=None,
        maintenance=None,
        transport=lambda: transport,
    )
    body = {
        "request_id": "duty-example",
        "messages": [{"role": "user", "content": "test"}],
    }
    path = "/api/agent/butler/chat/analysis"
    result = asyncio.run(
        gateway._market_admin_proxy(request, "POST", path, json_body=body)
    )
    gate.assert_called_once_with(request)
    if allowed:
        bound.assert_awaited_once_with(request)
        upstream.assert_awaited_once_with(
            "POST",
            path,
            json_body=body,
            authorization="test-session",
            return_error_payload=True,
            retries=1,
        )
        assert result == upstream.return_value
    else:
        assert result.status_code == 403
        bound.assert_not_awaited()
        upstream.assert_not_awaited()
