"""
财务冲销/账龄/科目初始化服务测试（Task 5, upgrade-erp-modules-odoo18）

覆盖 app/services/accounting_services.py：
- seed_default_chart_of_accounts 幂等种入默认科目
- journal_entry_reverse 反向冲销（借贷平衡、原凭证标记、重复冲销拒绝）
- aging_report 应收/应付账龄分组

用真实 sqlite :memory:，并通过 patch 覆盖 accounting_services.get_db 指向内存库。
多租户过滤：用 tenant_scope(1) 提供租户上下文。
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db.db_base import Base
from app.db.models import ChartOfAccount, JournalEntry, JournalEntryLine
from app.infrastructure.tenant_scope import tenant_scope
from app.services import accounting_services as svc


@pytest.fixture(scope="function")
def db_session():
    """真实 sqlite 内存库会话。"""
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _override_get_db(monkeypatch, db_session):
    """把 accounting_services.get_db 覆盖为返回内存库会话。"""

    @contextmanager
    def _get_db():
        yield db_session

    monkeypatch.setattr(svc, "get_db", _get_db)
    yield


def _create_entry(
    source_id: int, journal_date: date, partner_id: int, amount: float
) -> JournalEntry:
    """创建一个『借应收 / 贷主营业务收入』的销售凭证（含 partner，供账龄/冲销用）。"""
    result = svc.create_journal_entry(
        {
            "journal_date": journal_date,
            "status": "posted",
            "description": f"销售-{source_id}",
            "reference_type": "sale",
            "reference_id": source_id,
            "lines": [
                {
                    "account_code": "1122",
                    "partner_id": partner_id,
                    "partner_name": "客户A",
                    "debit": amount,
                    "credit": 0,
                },
                {
                    "account_code": "6001",
                    "debit": 0,
                    "credit": amount,
                },
            ],
        }
    )
    assert result["success"] is True, result.get("message")
    return result["data"]


class TestSeedDefaultChartOfAccounts:
    def test_seed_idempotent(self, db_session):
        """种子幂等：跑两次不重复，首次新增 8 个。"""
        with tenant_scope(1):
            first = svc.seed_default_chart_of_accounts()
            assert first["success"] is True
            assert first["created"] == 8

            second = svc.seed_default_chart_of_accounts()
            assert second["success"] is True
            assert second["created"] == 0

            count = db_session.query(ChartOfAccount).count()
            assert count == 8

    def test_seed_codes_present(self, db_session):
        """默认科目 code 齐全且类型正确。"""
        with tenant_scope(1):
            svc.seed_default_chart_of_accounts()
            payable = db_session.query(ChartOfAccount).filter(ChartOfAccount.code == "2201").first()
            assert payable is not None
            assert payable.type == "liability"
            assert payable.debit_credit == "credit"


class TestJournalEntryReverse:
    def test_reverse_creates_balanced_entry(self, db_session):
        """冲销生成反向分录且借贷平衡、方向反转。"""
        with tenant_scope(1):
            svc.seed_default_chart_of_accounts()
            original = _create_entry(1, date.today() - timedelta(days=10), 100, 500.0)

            result = svc.journal_entry_reverse(original["id"])
            assert result["success"] is True, result.get("message")

            rev = result["data"]
            assert rev["status"] == "posted"
            assert rev["reference_type"] == "reversal"
            assert rev["reference_id"] == original["id"]
            assert rev["reversed_of_id"] == original["id"]
            assert rev["balanced"] is True
            assert rev["entry_no"] != original["entry_no"]
            # 方向反转：原借应收 500 → 冲销贷应收 500
            rev_lines = {l["account_code"]: l for l in rev["lines"]}
            assert rev_lines["1122"]["credit"] == 500.0
            assert rev_lines["1122"]["debit"] == 0.0
            assert rev_lines["6001"]["debit"] == 500.0
            assert rev_lines["6001"]["credit"] == 0.0

    def test_original_marked_reversed(self, db_session):
        """原凭证被标记为已冲销（reversed_at 非空）。"""
        with tenant_scope(1):
            svc.seed_default_chart_of_accounts()
            original = _create_entry(2, date.today() - timedelta(days=5), 100, 200.0)

            svc.journal_entry_reverse(original["id"])

            reloaded = (
                db_session.query(JournalEntry).filter(JournalEntry.id == original["id"]).first()
            )
            assert reloaded.reversed_at is not None

    def test_duplicate_reverse_rejected(self, db_session):
        """重复冲销被拒。"""
        with tenant_scope(1):
            svc.seed_default_chart_of_accounts()
            original = _create_entry(3, date.today() - timedelta(days=3), 100, 100.0)

            first = svc.journal_entry_reverse(original["id"])
            assert first["success"] is True

            second = svc.journal_entry_reverse(original["id"])
            assert second["success"] is False
            assert "已冲销" in second["message"]

    def test_reverse_draft_rejected_without_posted_side_effect(self, db_session):
        with tenant_scope(1):
            svc.seed_default_chart_of_accounts()
            result = svc.create_journal_entry(
                {
                    "journal_date": date.today(),
                    "status": "draft",
                    "lines": [
                        {"account_code": "1122", "partner_id": 42, "debit": 100, "credit": 0},
                        {"account_code": "6001", "debit": 0, "credit": 100},
                    ],
                }
            )
            assert result["success"] is True
            entry_id = result["data"]["id"]
            count = db_session.query(JournalEntry).count()
            assert svc.journal_entry_reverse(entry_id)["success"] is False
            db_session.expire_all()
            original = db_session.query(JournalEntry).filter(JournalEntry.id == entry_id).one()
            assert original.status == "draft"
            assert original.reversed_at is None
            assert db_session.query(JournalEntry).count() == count
            assert svc.aging_report("receivable", 42)["total_outstanding"] == 0.0

    def test_reverse_missing_entry(self, db_session):
        """原凭证不存在返回失败。"""
        with tenant_scope(1):
            result = svc.journal_entry_reverse(999999)
            assert result["success"] is False


class TestAgingReport:
    def _seed_entries(self):
        svc.seed_default_chart_of_accounts()
        today = date.today()
        # 10 天前 → 0-30 桶
        _create_entry(10, today - timedelta(days=10), 200, 1000.0)
        # 45 天前 → 31-60 桶
        _create_entry(11, today - timedelta(days=45), 200, 2000.0)
        # 100 天前 → 90+ 桶
        _create_entry(12, today - timedelta(days=100), 200, 3000.0)

    def test_receivable_buckets(self, db_session):
        """应收账龄按账期分组输出。"""
        with tenant_scope(1):
            self._seed_entries()
            result = svc.aging_report("receivable", 200, as_of_date=date.today())
            assert result["success"] is True
            buckets = {b["bucket"]: b["amount"] for b in result["data"]}
            assert buckets["0-30"] == 1000.0
            assert buckets["31-60"] == 2000.0
            assert buckets["90+"] == 3000.0
            assert result["total_outstanding"] == 6000.0

    def test_invalid_party_type(self, db_session):
        """非法 party_type 返回失败。"""
        with tenant_scope(1):
            result = svc.aging_report("unknown", 200)
            assert result["success"] is False

    @pytest.mark.parametrize(
        "party_type,code,opposite,debit,credit,other_debit,other_credit",
        [
            ("receivable", "1122", "2201", 100, 0, 0, 40),
            ("payable", "2201", "1122", 0, 100, 40, 0),
        ],
    )
    def test_only_posted_matching_account_and_cutoff(
        self, db_session, party_type, code, opposite, debit, credit, other_debit, other_credit
    ):
        as_of = date(2026, 12, 7)

        def add(account_code, dr, cr, *, status="posted", days=10, partner=42):
            result = svc.create_journal_entry(
                {
                    "journal_date": as_of - timedelta(days=days),
                    "status": status,
                    "lines": [
                        {
                            "account_code": account_code,
                            "partner_id": partner,
                            "debit": dr,
                            "credit": cr,
                        },
                        {"account_code": "6001", "debit": cr, "credit": dr},
                    ],
                }
            )
            assert result["success"] is True
            db_session.commit()
            return result["data"]["id"]

        with tenant_scope(1):
            svc.seed_default_chart_of_accounts()
            add(code, debit, credit)
            add(code, debit, credit, status="draft")
            add(opposite, other_debit, other_credit)
            add("1001", debit, credit)
            add(code, debit, credit, days=-1)
            add(code, debit, credit, partner=43)
        with tenant_scope(2):
            add(code, debit, credit)
        with tenant_scope(1):
            db_session.expire_all()
            result = svc.aging_report(party_type, 42, as_of_date=as_of)
            assert result["success"] is True
            assert result["total_outstanding"] == 100.0
            assert [b["amount"] for b in result["data"]] == [100.0, 0.0, 0.0, 0.0]
            # A posted counter-entry on the cutoff reduces the net balance,
            # without erasing the original balance at the earlier cutoff.
            add(code, credit, debit, days=0)
            assert svc.aging_report(party_type, 42, as_of)["total_outstanding"] == 0.0
            assert (
                svc.aging_report(party_type, 42, as_of - timedelta(days=1))["total_outstanding"]
                == 100.0
            )

    @pytest.mark.parametrize("party_type,code", [("receivable", "1122"), ("payable", "2201")])
    def test_decimal_amounts_at_bucket_boundaries(self, db_session, party_type, code):
        as_of = date(2026, 12, 7)
        with tenant_scope(1):
            for amount, days in [("0.10", 30), ("0.20", 31), ("0.30", 61), ("0.40", 91)]:
                dr, cr = (amount, 0) if party_type == "receivable" else (0, amount)
                result = svc.create_journal_entry(
                    {
                        "journal_date": as_of - timedelta(days=days),
                        "status": "posted",
                        "lines": [
                            {"account_code": code, "partner_id": 42, "debit": dr, "credit": cr},
                            {"account_code": "1001", "debit": cr, "credit": dr},
                        ],
                    }
                )
                assert result["success"] is True
            db_session.commit()
            db_session.expire_all()
            result = svc.aging_report(party_type, 42, as_of)
            assert result["success"] is True
            assert [b["amount"] for b in result["data"]] == [0.1, 0.2, 0.3, 0.4]
            assert result["total_outstanding"] == 1.0
            assert all(type(b["amount"]) is float for b in result["data"])


@pytest.mark.parametrize("mode", ["id", "code", "both", "conflict", "missing_id"])
def test_journal_account_identity_matches_authoritative_code(db_session, mode):
    with tenant_scope(1):
        svc.seed_default_chart_of_accounts()
        account = db_session.query(ChartOfAccount).filter_by(code="1001").one()
        identity = {
            "id": {"account_id": account.id},
            "code": {"account_code": "1001"},
            "both": {"account_id": account.id, "account_code": "1001"},
            "conflict": {"account_id": account.id, "account_code": "1122"},
            "missing_id": {"account_id": 99999999, "account_code": "1001"},
        }[mode]
        result = svc.create_journal_entry(
            {
                "lines": [
                    {"account_code": "6001", "credit": 100},
                    {**identity, "debit": 100},
                ]
            },
            db=db_session,
        )
        db_session.commit()
        db_session.expire_all()
        if mode in {"conflict", "missing_id"}:
            assert result["success"] is False
            assert db_session.query(JournalEntry).count() == 0
            assert db_session.query(JournalEntryLine).count() == 0
        else:
            assert result["success"] is True
            line = db_session.query(JournalEntryLine).filter_by(account_id=account.id).one()
            assert line.account_code == account.code == "1001"
            by_id = svc.query_financial_ledger(account_id=account.id)
            by_code = svc.query_financial_ledger(account_code=account.code)
            assert by_id["total"] == by_code["total"] == 1
            assert by_id["data"] == by_code["data"]


@pytest.mark.parametrize("identity", [0, False, True, 1.5, "bad", "9" * 40, 2**64])
def test_invalid_explicit_account_id_cannot_fall_back_to_a_valid_code(db_session, identity):
    with tenant_scope(1):
        svc.seed_default_chart_of_accounts()
        result = svc.create_journal_entry(
            {
                "lines": [
                    {"account_code": "6001", "credit": 100},
                    {"account_id": identity, "account_code": "1001", "debit": 100},
                ]
            },
            db=db_session,
        )
        assert result["success"] is False
        assert db_session.query(JournalEntry).count() == 0
        assert db_session.query(JournalEntryLine).count() == 0
