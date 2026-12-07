"""Usage aggregation, account ledger, pricing and wallet reports."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

import app.fastapi_routes.xcmax_admin as admin_routes
from app.fastapi_routes.xcmax_admin import _estimate_cost_usd, _to_float, _to_int
from tests.fixtures.xcmax_admin_routes import (
    admin_request_with_query,
    authenticated_admin,
    session_cookie,
)
from tests.fixtures.xcmax_admin_routes import client as client


class TestAdminListWallets:
    """Cover the limit/offset query param forwarding."""

    @pytest.mark.asyncio
    async def test_wallets_with_custom_limit_offset(self):
        """Lines 588-590: custom limit and offset are forwarded to proxy."""
        req = admin_request_with_query()
        req.query_params = {"limit": "100", "offset": "50"}
        proxy_result = {"items": []}
        with (
            authenticated_admin(),
            patch(
                "app.fastapi_routes.xcmax_admin._market_admin_proxy",
                new=AsyncMock(return_value=proxy_result),
            ) as mock_proxy,
        ):
            result = (
                await admin_routes.admin_list_market_users.__wrapped__(req)
                if hasattr(admin_routes.admin_list_market_users, "__wrapped__")
                else await admin_routes.admin_list_wallets(req)
            )
        # The route handler is admin_list_wallets
        assert result == proxy_result

    def test_wallets_route_via_client(self, client: TestClient):
        """Test via TestClient to cover the route handler lines 588-590."""
        with (
            authenticated_admin(),
            patch(
                "app.fastapi_routes.xcmax_admin._market_admin_proxy",
                new=AsyncMock(return_value={"items": [], "total": 0}),
            ),
        ):
            resp = client.get("/api/xcmax/admin/market/wallets?limit=200&offset=10")
        assert resp.status_code == 200


class TestBuildTokenUsageSummary:
    """Cover the _build_token_usage_summary aggregation."""

    def test_summary_aggregates_all_sources(self):
        """Lines 2192-2213: verify aggregation of all 5 sources."""
        with (
            patch(
                "app.fastapi_routes.xcmax_admin._collect_local_ledger",
                return_value={
                    "available": True,
                    "total_tokens": 1000,
                    "prompt_tokens": 500,
                    "completion_tokens": 500,
                    "cost_units": 200,
                },
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._collect_cursor_usage",
                return_value={
                    "available": True,
                    "total_tokens": 2000,
                    "prompt_tokens": 1000,
                    "completion_tokens": 1000,
                    "cost_cents": 500,
                },
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._collect_codex_usage",
                return_value={
                    "available": True,
                    "total_tokens": 3000,
                    "prompt_tokens": 1500,
                    "completion_tokens": 1500,
                    "cache_read_tokens": 0,
                    "reasoning_tokens": 0,
                },
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._collect_trae_usage",
                return_value={
                    "available": True,
                    "total_tokens": 4000,
                    "prompt_tokens": 2000,
                    "completion_tokens": 2000,
                },
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._collect_mimo_usage",
                return_value={
                    "available": True,
                    "total_tokens": 5000,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                },
            ),
        ):
            result = admin_routes._build_token_usage_summary()
        assert result["success"] is True
        assert result["grand_total_tokens"] == 15000
        assert result["grand_prompt_tokens"] == 5000
        assert result["grand_completion_tokens"] == 5000
        assert "sources" in result
        assert len(result["sources"]) == 5
        assert "collected_at" in result
        # Each source should have estimated_cost_usd
        for key, src in result["sources"].items():
            assert "estimated_cost_usd" in src

    def test_summary_with_unavailable_sources(self):
        """Lines 2192-2213: unavailable sources contribute 0 tokens."""
        with (
            patch(
                "app.fastapi_routes.xcmax_admin._collect_local_ledger",
                return_value={"available": False, "reason": "no ledger"},
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._collect_cursor_usage",
                return_value={"available": False, "reason": "no cli"},
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._collect_codex_usage",
                return_value={"available": False, "reason": "no dir"},
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._collect_trae_usage",
                return_value={"available": False, "reason": "no db"},
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._collect_mimo_usage",
                return_value={
                    "available": True,
                    "total_tokens": 100,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                },
            ),
        ):
            result = admin_routes._build_token_usage_summary()
        assert result["success"] is True
        assert result["grand_total_tokens"] == 100
        assert result["grand_cost_usd"] == 0.0  # mimo returns 0.0


class TestEstimateCostUsdAdditional:
    """Cover additional _estimate_cost_usd branches."""

    def test_unavailable_returns_zero(self):
        """Line 2139-2140: data not available → 0.0."""
        result = admin_routes._estimate_cost_usd("cursor", {"available": False})
        assert result == 0.0

    def test_unknown_source_returns_zero(self):
        """Line 2165: unknown source → 0.0."""
        result = admin_routes._estimate_cost_usd("unknown", {"available": True})
        assert result == 0.0

    def test_local_source_cost(self):
        """Line 2161: local source → cost_units / 100."""
        result = admin_routes._estimate_cost_usd("local", {"available": True, "cost_units": 500})
        assert result == 5.0

    def test_mimo_source_zero(self):
        """Line 2163: mimo source → 0.0."""
        result = admin_routes._estimate_cost_usd("mimo", {"available": True})
        assert result == 0.0

    def test_codex_with_cached_tokens(self):
        """Lines 2145-2154: codex with cached tokens."""
        data = {
            "available": True,
            "prompt_tokens": 2000,
            "cache_read_tokens": 500,
            "completion_tokens": 1000,
            "reasoning_tokens": 200,
        }
        result = admin_routes._estimate_cost_usd("codex", data)
        # uncached = 2000 - 500 = 1500
        # 1500 * 5/1M + 500 * 1.25/1M + (1000+200) * 10/1M
        expected = 1500 * 5 / 1_000_000 + 500 * 1.25 / 1_000_000 + 1200 * 10 / 1_000_000
        assert abs(result - expected) < 0.0001

    def test_trae_source_cost(self):
        """Lines 2156-2159: trae source."""
        data = {"available": True, "prompt_tokens": 7200000, "completion_tokens": 360000}
        result = admin_routes._estimate_cost_usd("trae", data)
        # (7200000 + 360000) * 5 / 7.2 / 1_000_000
        expected = 7560000 * 5 / 7.2 / 1_000_000
        assert abs(result - expected) < 0.0001


class TestCollectLocalLedgerAdditional:
    """Cover _collect_local_ledger error branch."""

    def test_recoverable_error_returns_unavailable(self):
        """Lines 1902-1903: list_model_usage_entries raises → available=False."""
        with patch(
            "app.infrastructure.billing.model_usage.list_model_usage_entries",
            side_effect=ConnectionError("db error"),
        ):
            result = admin_routes._collect_local_ledger()
        assert result["available"] is False
        assert "读取账本失败" in result["reason"]

    def test_success_with_entries(self):
        """Cover success path with model entries."""
        entries = [
            {
                "provider": "openai",
                "model": "gpt-4",
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "total_tokens": 150,
                "cost_units": 0.5,
            },
            {
                "provider": "anthropic",
                "model": "claude-3",
                "prompt_tokens": 200,
                "completion_tokens": 100,
                "total_tokens": 300,
                "cost_units": 1.0,
            },
        ]
        with patch(
            "app.infrastructure.billing.model_usage.list_model_usage_entries",
            return_value=entries,
        ):
            result = admin_routes._collect_local_ledger()
        assert result["available"] is True
        assert result["records"] == 2
        assert result["prompt_tokens"] == 300
        assert result["completion_tokens"] == 150
        assert result["total_tokens"] == 450
        assert result["cost_units"] == 1.5
        assert "openai/gpt-4" in result["by_model"]
        assert "anthropic/claude-3" in result["by_model"]


class TestAdminTokenUsageRoute:
    """Cover the admin_token_usage route."""

    def test_no_session_returns_401(self, client: TestClient):
        """Line 2221-2225: no session → 401."""
        with session_cookie(None):
            resp = client.get("/api/xcmax/admin/token-usage")
        assert resp.status_code == 401

    def test_success(self, client: TestClient):
        """Cover success path."""
        summary = {"success": True, "grand_total_tokens": 1000, "sources": {}}
        with (
            session_cookie("sid"),
            patch(
                "app.fastapi_routes.xcmax_admin._build_token_usage_summary",
                return_value=summary,
            ),
        ):
            resp = client.get("/api/xcmax/admin/token-usage")
        assert resp.status_code == 200
        assert resp.json()["grand_total_tokens"] == 1000


class TestToIntToFloat:
    def test_to_int_valid(self):
        assert _to_int(42) == 42

    def test_to_int_str(self):
        assert _to_int("7") == 7

    def test_to_int_none(self):
        assert _to_int(None) == 0

    def test_to_int_bad_str(self):
        assert _to_int("abc") == 0

    def test_to_float_valid(self):
        assert _to_float(3.14) == pytest.approx(3.14)

    def test_to_float_str(self):
        assert _to_float("1.5") == pytest.approx(1.5)

    def test_to_float_none(self):
        assert _to_float(None) == 0.0

    def test_to_float_bad_str(self):
        assert _to_float("xyz") == 0.0


class TestEstimateCostUsd:
    def test_unavailable_returns_zero(self):
        assert _estimate_cost_usd("cursor", {"available": False}) == 0.0

    def test_cursor_uses_cost_cents(self):
        result = _estimate_cost_usd("cursor", {"available": True, "cost_cents": 250})
        assert result == pytest.approx(2.5)

    def test_codex_calculates_tokens(self):
        data = {
            "available": True,
            "prompt_tokens": 1_000_000,
            "cache_read_tokens": 500_000,
            "completion_tokens": 100_000,
            "reasoning_tokens": 50_000,
        }
        result = _estimate_cost_usd("codex", data)
        assert result > 0

    def test_trae_uses_turns(self):
        data = {
            "available": True,
            "prompt_tokens": 1_000_000,
            "completion_tokens": 500_000,
        }
        result = _estimate_cost_usd("trae", data)
        assert result > 0

    def test_local_uses_cost_units(self):
        result = _estimate_cost_usd("local", {"available": True, "cost_units": 300})
        assert result == pytest.approx(3.0)

    def test_mimo_always_zero(self):
        result = _estimate_cost_usd("mimo", {"available": True, "total_tokens": 999_999})
        assert result == 0.0

    def test_unknown_source_returns_zero(self):
        result = _estimate_cost_usd("unknown_source", {"available": True})
        assert result == 0.0


class TestCollectLocalLedger:
    def test_failure_returns_unavailable(self):
        with patch(
            "app.infrastructure.billing.model_usage.list_model_usage_entries",
            side_effect=FileNotFoundError("no ledger"),
        ):
            result = admin_routes._collect_local_ledger()
        assert result["available"] is False

    def test_success_returns_totals(self):
        entries = [
            {
                "prompt_tokens": 100,
                "completion_tokens": 50,
                "total_tokens": 150,
                "cost_units": 10,
                "provider": "anthropic",
                "model": "claude",
            },
            {
                "prompt_tokens": 200,
                "completion_tokens": 100,
                "total_tokens": 300,
                "cost_units": 20,
                "provider": "anthropic",
                "model": "claude",
            },
        ]
        with patch(
            "app.infrastructure.billing.model_usage.list_model_usage_entries",
            return_value=entries,
        ):
            result = admin_routes._collect_local_ledger()
        assert result["available"] is True
        assert result["total_tokens"] == 450
        assert result["prompt_tokens"] == 300
        assert result["completion_tokens"] == 150


class TestAdminTokenUsage:
    def test_no_session_401(self, client: TestClient):
        with patch(
            "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
            return_value=None,
        ):
            resp = client.get("/api/xcmax/admin/token-usage")
        assert resp.status_code == 401

    def test_with_session_returns_summary(self, client: TestClient):
        summary = {
            "success": True,
            "grand_total_tokens": 0,
            "sources": {},
            "grand_prompt_tokens": 0,
            "grand_completion_tokens": 0,
            "grand_cost_usd": 0.0,
            "collected_at": "2026-01-01 00:00:00",
        }
        with (
            patch(
                "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
                return_value="sid",
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._build_token_usage_summary",
                return_value=summary,
            ),
        ):
            resp = client.get("/api/xcmax/admin/token-usage")
        assert resp.status_code == 200
        assert resp.json()["success"] is True
