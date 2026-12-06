"""平台计费 / 模型传递单元测试。"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest


def test_billing_meta_from_headers_and_body():
    from app.infrastructure.llm.platform_billing_pass import (
        attach_billing_meta,
        billing_meta_from_headers,
        billing_meta_from_response,
    )

    headers = {
        "X-Xiuci-Provider": "deepseek",
        "X-Xiuci-Resolved-Model": "deepseek-chat",
        "X-Xiuci-Billed": "1",
        "X-Xiuci-Charge-CNY": "0.03",
        "X-Xiuci-Request-Id": "req-1",
    }
    meta = billing_meta_from_headers(headers)
    assert meta["provider"] == "deepseek"
    assert meta["model"] == "deepseek-chat"
    assert meta["billed"] is True
    assert meta["charge_amount_cny"] == 0.03

    result = {
        "model": "old",
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        "xcagi": {
            "provider": "deepseek",
            "model": "deepseek-chat",
            "resolved_model": "deepseek/deepseek-chat",
            "billed": True,
            "charge_amount_cny": 0.03,
        },
    }
    attach_billing_meta(result, headers=headers)
    assert result["model"] == "deepseek/deepseek-chat"
    assert result["_xcagi_billing"]["billed"] is True
    assert billing_meta_from_response(result)["resolved_model"] == "deepseek/deepseek-chat"


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["local", "market"])
@pytest.mark.parametrize("billed", [True, False])
async def test_record_platform_billing(tmp_path, monkeypatch, backend, billed):
    from app.domain.shared_services.conversation.modstore_adapter import ModstorePlatformAdapter
    from app.infrastructure.billing import model_usage as ledger
    from app.infrastructure.llm.providers.modstore_provider import ModstoreProvider

    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", backend)
    monkeypatch.setattr(
        ledger, "_apply_market_wallet_debit", lambda **kw: pytest.fail("duplicate debit")
    )
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "ledger.json"))
    from app.infrastructure.llm.platform_billing_pass import record_platform_billing

    ledger.set_model_wallet_balance("u1", 10)
    adapter = ModstorePlatformAdapter(auth_token="test-only")
    adapter.chat_completion = AsyncMock(
        return_value={
            "model": "deepseek/deepseek-chat",
            "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
            "_xcagi_billing": {
                "provider": "deepseek",
                "model": "deepseek-chat",
                "resolved_model": "deepseek/deepseek-chat",
                "billed": billed,
                "key_source": "platform" if billed else "user_override",
                "charge_amount_cny": 0.12 if billed else 0,
                "request_id": "abc",
                "category": "llm",
            },
        }
    )
    response = await ModstoreProvider(adapter).chat_completion([])
    entry = record_platform_billing(response, source="test", user_id="u1")
    assert entry is not None
    assert entry["model"] == "deepseek/deepseek-chat"
    assert entry["billing_source"] == ("platform_xcagi" if billed else "estimated_token_units")
    assert entry["metadata"]["charge_amount_cny"] == (0.12 if billed else 0)
    assert entry["wallet_backend"] == "audit"
    assert ledger.get_model_wallet("u1")["balance_units"] == 10


@pytest.mark.parametrize("claim", [{"billed": True}, {"billed": False, "key_source": "byok"}])
def test_provider_metadata_cannot_disable_wallet_debit(tmp_path, monkeypatch, claim):
    from app.infrastructure.billing import model_usage as ledger
    from app.infrastructure.llm.platform_billing_pass import record_platform_billing

    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "local")
    ledger.set_model_wallet_balance("u1", 10)
    result = {
        "usage": {"total_tokens": 3000},
        "xcagi": {"request_id": "receipt", "model": "test", **claim},
    }
    entry = record_platform_billing(result, user_id="u1")
    assert entry["billing_status"] == "debited"
    assert entry["usage_key"] != "receipt"
    assert record_platform_billing(result, user_id="u1")["usage_id"] == entry["usage_id"]
    assert ledger.get_model_wallet("u1")["balance_units"] == 7


def test_platform_receipts_only_observe_and_do_not_rebind(tmp_path, monkeypatch):
    from app.domain.shared_services.conversation.billing_metadata import (
        AuthenticatedPlatformCompletion,
    )
    from app.infrastructure.billing import model_usage as ledger
    from app.infrastructure.llm.platform_billing_pass import record_platform_billing

    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "local")
    ledger.set_model_wallet_balance("71", 100)
    receipt = {
        "usage": {"prompt_tokens": 1500, "completion_tokens": 500, "total_tokens": 2000},
        "xcagi": {
            "provider": "platform",
            "model": "chosen",
            "request_id": "r-1",
            "key_source": "user_override",
            "billed": False,
            "charge_amount_cny": 0,
        },
    }
    receipt = AuthenticatedPlatformCompletion(receipt)
    recorded = record_platform_billing(receipt, run_id="run-1", user_id="71")
    assert recorded is not None and recorded["wallet_backend"] == "audit"
    assert record_platform_billing(receipt, run_id="run-1", user_id="71") == recorded
    assert record_platform_billing(receipt, run_id="run-2", user_id="72") is None
    assert ledger.list_model_usage_entries() == [recorded]
    assert ledger.get_model_wallet("71")["balance_units"] == 100


def test_chat_receipt_cannot_resume_an_existing_pending_market_charge(tmp_path, monkeypatch):
    from app.domain.shared_services.conversation.billing_metadata import (
        AuthenticatedPlatformCompletion,
    )
    from app.infrastructure.billing import model_usage as ledger
    from app.infrastructure.llm.platform_billing_pass import record_platform_billing

    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "market")
    calls = []

    def pending(**request):
        calls.append(request)
        return "market_debit_pending", {"outcome_unknown": True}

    monkeypatch.setattr(ledger, "_apply_market_wallet_debit", pending)
    original = ledger.record_model_usage(
        usage_key="overlap",
        run_id="run-1",
        user_id="71",
        total_tokens=2000,
    )
    assert len(calls) == 1
    receipt = {
        "usage": {"total_tokens": 2000},
        "xcagi": {"provider": "p", "model": "m", "request_id": "overlap", "billed": True},
    }
    receipt = AuthenticatedPlatformCompletion(receipt)
    assert record_platform_billing(receipt, run_id="run-1", user_id="71") is None
    assert len(calls) == 1
    assert ledger.list_model_usage_entries() == [original]
