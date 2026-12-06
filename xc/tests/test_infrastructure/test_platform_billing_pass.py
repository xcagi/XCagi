"""平台计费 / 模型传递单元测试。"""

from __future__ import annotations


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


def test_record_platform_billing(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "ledger.json"))
    from app.infrastructure.llm.platform_billing_pass import record_platform_billing

    entry = record_platform_billing(
        {
            "model": "deepseek/deepseek-chat",
            "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
            "_xcagi_billing": {
                "provider": "deepseek",
                "model": "deepseek-chat",
                "resolved_model": "deepseek/deepseek-chat",
                "billed": True,
                "charge_amount_cny": 0.12,
                "request_id": "abc",
                "category": "llm",
            },
        },
        source="test",
        user_id="u1",
    )
    assert entry is not None
    assert entry["model"] == "deepseek/deepseek-chat"
    assert entry["billing_source"] == "platform_xcagi"
    assert entry["metadata"]["charge_amount_cny"] == 0.12


def test_platform_receipts_only_observe_and_do_not_rebind(tmp_path, monkeypatch):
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
    recorded = record_platform_billing(receipt, run_id="run-1", user_id="71")
    assert recorded is not None and recorded["wallet_backend"] == "audit"
    assert record_platform_billing(receipt, run_id="run-1", user_id="71") == recorded
    assert record_platform_billing(receipt, run_id="run-2", user_id="72") is None
    assert ledger.list_model_usage_entries() == [recorded]
    assert ledger.get_model_wallet("71")["balance_units"] == 100


def test_chat_receipt_cannot_resume_an_existing_pending_market_charge(tmp_path, monkeypatch):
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
    assert record_platform_billing(receipt, run_id="run-1", user_id="71") is None
    assert len(calls) == 1
    assert ledger.list_model_usage_entries() == [original]
