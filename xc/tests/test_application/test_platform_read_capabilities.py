"""Regression for platform-only read contracts; market calls use test doubles."""
from unittest.mock import AsyncMock

import pytest

from app.application.agent_orchestrator.tool_permission import actor_tool_denial
from app.application.agent_orchestrator.tool_spec import get_tool_action_spec
from app.application.tools import platform_read
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.mark.parametrize("tool,action", [
    ("market", "overview"), ("market", "catalog_query"), ("delivery", "overview"),
    ("delivery", "standard_query"), ("delivery", "trial_query"), ("delivery", "custom_query"),
])
def test_registered_read_only_and_unbound_denied(tool, action):
    spec = get_tool_action_spec(tool, action)
    assert spec is not None and spec.read_only and spec.idempotent and not spec.approval_required
    assert actor_tool_denial(tool, action, {}, {}) is not None


def test_missing_market_counts_are_not_zero():
    with pytest.raises(platform_read.ReadFailure):
        platform_read._counts({"total": 2}, platform_read._MARKET_KEYS)


def test_company_scope_does_not_inherit_platform_grants():
    assert not platform_read.platform_read_allowed({"tenant_id": "7", "role": "admin"})


@pytest.mark.asyncio
async def test_market_summary_uses_original_counts(monkeypatch):
    read = AsyncMock(return_value={"counts": {
        "total": 900, "pending": 10, "listed": 800, "restricted": 20, "delisted": 70,
    }, "items": [], "total": 900})
    monkeypatch.setattr(platform_read, "_read", read)
    result = await platform_read._market("overview", {}, "bound-token")
    assert result["counts"]["total"] == 900
    read.assert_awaited_once_with("/api/admin/catalog?limit=1", "bound-token")


@pytest.mark.asyncio
async def test_delivery_rejects_legacy_paginated_counts(monkeypatch):
    monkeypatch.setattr(platform_read, "_read", AsyncMock(return_value={
        "total": 1, "summary": {key: 1 for key in platform_read._DELIVERY_KEYS},
    }))
    with pytest.raises(platform_read.ReadFailure, match="全量统计"):
        await platform_read._delivery("standard", "bound-token")


@pytest.mark.asyncio
async def test_custom_sample_not_reported_as_complete(monkeypatch):
    read = AsyncMock(return_value={"total": 200, "sampled": 100, "stage_counts": {"acceptance": 100}})
    monkeypatch.setattr(platform_read, "_read", read)
    result = await platform_read._delivery("custom", "bound-token")
    assert result["total"] == 200 and not result["stage_counts_complete"]
    read.assert_awaited_once_with("/api/customer-service/custom-deliveries/statistics?limit=100", "bound-token")

def test_platform_catalog_requires_live_market_admin(trusted_actor, monkeypatch):
    from app.application.capability_catalog import authorized_tool_specs
    from app.db.models.user import Session as UserSession
    from app.infrastructure.auth.agent_mod_scope import bind_agent_actor_scope

    monkeypatch.setattr("app.application.desktop_admin_gate.is_desktop_runtime", lambda: False)
    actor = trusted_actor(tenant_id=None, role="admin", tier="admin")
    with actor.factory.begin() as db:
        row = db.get(UserSession, actor.session_row_id)
        row.account_kind = "admin"
        row.market_is_admin = True
        row.market_user_id = 41
    context = dict(actor.context)
    context["_actor_authorization"] = bind_agent_actor_scope(
        session_id=actor.session_id, user_id=str(actor.user_id),
    )
    specs = authorized_tool_specs(context)
    assert ("market", "overview") in specs
    assert ("delivery", "overview") in specs
    with actor.factory.begin() as db:
        row = db.get(UserSession, actor.session_row_id)
        row.market_is_admin = False
    assert ("market", "overview") not in authorized_tool_specs(context)
