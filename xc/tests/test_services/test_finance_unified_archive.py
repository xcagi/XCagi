"""测试 finance_unified_archive 模块 - 财务统一归档。"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from app.domain.shared_services.finance_unified_archive import (
    _ledger_item_from_invoice,
    list_ledger,
    summarize_ledger,
)
from tests.fixtures.finance_ledger import ledger_storage, transactions


class TestLedgerItemFromInvoice:
    """测试 _ledger_item_from_invoice 辅助函数。"""

    def test_basic_invoice(self):
        inv = {
            "id": 1,
            "amount_cents": 10000,
            "status": "issued",
            "invoice_no": "INV-001",
            "payment_reference": "REF-001",
            "issued_at": "2024-01-01",
            "label": "测试账单",
            "market_user_id": 100,
        }
        result = _ledger_item_from_invoice(inv)
        assert result["source_type"] == "crm_invoice"
        assert result["source_id"] == 1
        assert result["track"] == "contract"
        assert result["amount_cents"] == 10000
        assert result["status"] == "issued"
        assert result["invoice_no"] == "INV-001"
        assert result["payment_ref"] == "REF-001"
        assert result["occurred_at"] == "2024-01-01"
        assert result["label"] == "测试账单"
        assert result["market_user_id"] == 100

    def test_invoice_with_amount_field(self):
        inv = {"id": 2, "amount": 5000}
        result = _ledger_item_from_invoice(inv)
        assert result["amount_cents"] == 5000

    def test_invoice_missing_amount(self):
        inv = {"id": 3}
        result = _ledger_item_from_invoice(inv)
        assert result["amount_cents"] == 0

    def test_invoice_defaults(self):
        inv = {"id": 4}
        result = _ledger_item_from_invoice(inv)
        assert result["status"] == "issued"
        assert result["invoice_no"] == ""
        assert result["payment_ref"] == ""
        assert result["track"] == "contract"

    def test_invoice_fallback_label(self):
        inv = {"id": 5, "invoice_no": "INV-005"}
        result = _ledger_item_from_invoice(inv)
        assert result["label"] == "INV-005"

    def test_invoice_default_label(self):
        inv = {"id": 6}
        result = _ledger_item_from_invoice(inv)
        assert result["label"] == "CRM 账单"

    def test_invoice_occurred_at_fallback(self):
        inv = {"id": 7, "created_at": "2024-06-01"}
        result = _ledger_item_from_invoice(inv)
        assert result["occurred_at"] == "2024-06-01"

    def test_invoice_large_amount_cents(self):
        inv = {"id": 8, "amount": 50000}
        result = _ledger_item_from_invoice(inv)
        assert result["amount_cents"] == 50000


class TestListLedger:
    """测试 list_ledger 函数。"""

    @pytest.fixture(autouse=True)
    def isolated_ledger(self, tmp_path, monkeypatch):
        from tests.fixtures.finance_ledger import ledger_storage

        with ledger_storage(tmp_path, monkeypatch):
            yield

    def test_empty_ledger(self):
        with patch(
            "app.domain.shared_services.finance_unified_archive._items_from_db", return_value=[]
        ):
            with patch(
                "app.domain.shared_services.finance_unified_archive._items_from_pipeline",
                return_value=[],
            ):
                result = list_ledger()
                assert result == []

    def test_db_items_returned_first(self):
        db_items = [{"source_type": "financial_transaction", "amount_cents": 100}]
        with patch(
            "app.domain.shared_services.finance_unified_archive._items_from_db",
            return_value=db_items,
        ):
            result = list_ledger()
            assert len(result) == 1
            assert result[0]["source_type"] == "financial_transaction"

    def test_limit_capped_at_2000(self):
        with patch(
            "app.domain.shared_services.finance_unified_archive._items_from_db",
            return_value=[],
        ):
            with patch(
                "app.domain.shared_services.finance_unified_archive._items_from_pipeline",
                return_value=[],
            ) as mock_pipeline:
                list_ledger(limit=5000)
                args, kwargs = mock_pipeline.call_args
                assert kwargs.get("limit") == 2000 or args[-1] == 2000

    def test_limit_minimum_1(self):
        with patch(
            "app.domain.shared_services.finance_unified_archive._items_from_db",
            return_value=[],
        ):
            with patch(
                "app.domain.shared_services.finance_unified_archive._items_from_pipeline",
                return_value=[],
            ) as mock_pipeline:
                list_ledger(limit=0)
                args, kwargs = mock_pipeline.call_args
                called_limit = kwargs.get("limit", args[-1] if args else None)
                assert called_limit >= 1

    def test_fallback_to_crm_invoices(self):
        with patch(
            "app.domain.shared_services.finance_unified_archive._items_from_db",
            return_value=[],
        ):
            with patch(
                "app.domain.shared_services.user_cs_crm_store.list_invoices_for_users",
                return_value=[{"id": 1, "market_user_id": 10, "amount_cents": 500}],
            ):
                with patch(
                    "app.domain.shared_services.finance_unified_archive._items_from_pipeline",
                    return_value=[],
                ):
                    result = list_ledger()
                    assert [row["amount_cents"] for row in result] == [500]

    def test_market_user_id_filter(self):
        with patch(
            "app.domain.shared_services.finance_unified_archive._items_from_db",
            return_value=[],
        ) as mock_db:
            list_ledger(market_user_id=42)
            args, kwargs = mock_db.call_args
            assert kwargs.get("market_user_id") == 42 or args[0] == 42


class TestSummarizeLedger:
    def test_empty_summary(self, tmp_path, monkeypatch):
        with ledger_storage(tmp_path, monkeypatch):
            assert summarize_ledger() == {}

    def test_summary_aggregation(self, tmp_path, monkeypatch):
        with ledger_storage(tmp_path, monkeypatch) as engine:
            transactions(
                engine, [("contract", 100, 1, 10), ("contract", 200, 1, 10), ("manual", 50, 1, 10)]
            )
            assert summarize_ledger() == {
                "contract": {"count": 2, "amount_cents": 300},
                "manual": {"count": 1, "amount_cents": 50},
            }

    def test_summary_missing_track_defaults_to_manual(self, tmp_path, monkeypatch):
        with ledger_storage(tmp_path, monkeypatch) as engine:
            transactions(engine, [("", 100, 1, 10)])
            assert summarize_ledger() == {"manual": {"count": 1, "amount_cents": 100}}

    @pytest.mark.parametrize("postgres", [False, True], ids=["sqlite", "postgres"])
    def test_manual_filter_matches_normalized_summary(self, tmp_path, monkeypatch, postgres):
        with ledger_storage(tmp_path, monkeypatch, postgres=postgres) as engine:
            transactions(
                engine,
                [
                    ("", 100, 1, 10),
                    ("manual", 200, 1, 10),
                    ("token", 400, 1, 10),
                    ("", 900, 2, 12),
                    ("manual", 300, 1, 11),
                ],
            )
            for account, expected_amounts in ((None, [100, 200, 300]), (10, [100, 200])):
                all_rows = list_ledger(market_user_id=account)
                manual = list_ledger(market_user_id=account, track="manual")
                assert {row["source_id"] for row in manual} == {
                    row["source_id"] for row in all_rows if row["track"] == "manual"
                }
                assert all(row["track"] == "manual" for row in manual)
                assert sorted(row["amount_cents"] for row in manual) == expected_amounts
                assert summarize_ledger(market_user_id=account)["manual"] == {
                    "count": len(expected_amounts),
                    "amount_cents": sum(expected_amounts),
                }
            assert [row["amount_cents"] for row in list_ledger(track="token")] == [400]
            assert list_ledger(track="unknown") == []
            assert list_ledger(market_user_id=12, track="manual") == []
            limited = list_ledger(market_user_id=10, track="manual", limit=1)
            assert len(limited) == 1 and limited[0]["track"] == "manual"

    def test_summary_explicit_zero_amount_cents(self, tmp_path, monkeypatch):
        with ledger_storage(tmp_path, monkeypatch):
            (tmp_path / "pipeline" / "10.json").write_text(
                '{"market_user_id":10,"invoice":{"invoice_no":"test","amount_cents":0}}', encoding="utf-8"
            )
            assert summarize_ledger() == {"contract": {"count": 1, "amount_cents": 0}}
