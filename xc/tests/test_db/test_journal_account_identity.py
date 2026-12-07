"""Verify posting and historical audit against independently committed ledger rows."""

from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import select, text

from app.db.models import ChartOfAccount, JournalEntry, JournalEntryLine
from app.domain.shared_services import accounting_services as ledger
from app.domain.shared_services.tools_workflow_erp import _registered_router_finance
from app.infrastructure.tenant_scope import owned_tenant_scope
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.finance_ledger import ledger_storage


def _post(identity, *, code="6001"):
    return _registered_router_finance(
        "journal_entry_create",
        {
            "lines": [
                {**identity, "debit": 100, "partner_id": 42},
                {"account_code": code, "credit": 100},
            ]
        },
        {},
        "normal",
        "",
    )


@pytest.mark.parametrize("backend", ["sqlite", "postgresql"])
def test_original_journal_identity_and_read_only_audit(tmp_path, monkeypatch, backend):
    audit = text(
        (
            Path(__file__).resolve().parents[2] / "scripts/ops/audit_journal_account_identity.sql"
        ).read_text()
    )
    with ledger_storage(
        tmp_path, monkeypatch, postgres=backend == "postgresql", tenant_id=None
    ) as engine:
        for model in (ChartOfAccount, JournalEntry, JournalEntryLine):
            model.__table__.create(engine)

        accounts = {}
        for tenant in [1, 2]:
            with owned_tenant_scope(tenant):
                assert ledger.seed_default_chart_of_accounts()["success"]
            with engine.connect() as reader:
                accounts[tenant] = reader.scalar(
                    select(ChartOfAccount.id).where(
                        ChartOfAccount.tenant_id == tenant, ChartOfAccount.code == "1122"
                    )
                )

        assert accounts[1] and accounts[2] and accounts[1] != accounts[2]
        with owned_tenant_scope(1):
            for identity in (
                {"account_id": accounts[1]},
                {"account_code": "1122"},
                {"account_id": str(accounts[1]), "account_code": "1122"},
            ):
                assert _post(identity)["success"]
            for identity in (
                {"account_id": accounts[1], "account_code": "1001"},
                {"account_id": accounts[2], "account_code": "1122"},
                {"account_id": 999999, "account_code": "1122"},
                {"account_id": 0, "account_code": "1122"},
            ):
                assert _post(identity)["success"] is False, identity
            assert (
                ledger.query_financial_ledger(account_id=accounts[1])["data"]
                == ledger.query_financial_ledger(account_code="1122")["data"]
            )
            assert ledger.aging_report("receivable", 42, date.today())["total_outstanding"] == 300
            assert ledger.aging_report("payable", 42, date.today())["total_outstanding"] == 0
        with owned_tenant_scope(2):
            assert ledger.query_financial_ledger(account_id=accounts[1])["success"] is False
            assert ledger.query_financial_ledger(account_code="1122")["total"] == 0
            assert ledger.aging_report("receivable", 42, date.today())["total_outstanding"] == 0

        with engine.connect() as reader:
            assert reader.scalar(text("SELECT count(*) FROM journal_entries")) == 3
            assert reader.scalar(text("SELECT count(*) FROM journal_entry_lines")) == 6
            assert reader.execute(audit, {"tenant_id": 1}).all() == []
            line_id = reader.scalar(
                text("SELECT min(id) FROM journal_entry_lines WHERE account_code = '1122'")
            )
        with owned_tenant_scope(1):
            sale = ledger.create_sale_invoice_entry(17, partner_id=43, amount=25)
            assert sale["success"]
            assert ledger.aging_report("receivable", 43, date.today())["total_outstanding"] == 25
        with engine.connect() as reader:
            amounts = reader.execute(
                text(
                    "SELECT line.account_code, line.debit, line.credit "
                    "FROM journal_entry_lines AS line JOIN journal_entries AS entry ON entry.id=line.entry_id "
                    "WHERE entry.reference_type='sale' AND entry.reference_id=17 ORDER BY line.id"
                )
            ).all()
            assert amounts == [("1122", 25, 0), ("6001", 0, 25)]
        # Build one pre-fix row in this temporary database. The operational query only reads it.
        with engine.begin() as fixture:
            fixture.execute(
                text("UPDATE journal_entry_lines SET account_code='1001' WHERE id=:id"),
                {"id": line_id},
            )
        with engine.connect() as reader:
            if backend == "sqlite":
                reader.exec_driver_sql("PRAGMA query_only=ON")
            else:
                reader.exec_driver_sql("SET TRANSACTION READ ONLY")
            (finding,) = reader.execute(audit, {"tenant_id": 1}).mappings()
            assert (
                finding["line_id"],
                finding["recorded_code"],
                finding["authoritative_code"],
                finding["finding"],
            ) == (line_id, "1001", "1122", "code_mismatch")
            assert reader.execute(audit, {"tenant_id": 2}).all() == []
            assert (
                reader.scalar(
                    text("SELECT account_code FROM journal_entry_lines WHERE id=:id"),
                    {"id": line_id},
                )
                == "1001"
            )


def test_journal_creation_waits_for_approval_before_any_sql_write(
    trusted_actor, local_tools, monkeypatch
):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import func

    from app.application.agent_orchestrator import InMemoryAgentRunRepository
    from app.fastapi_routes.tools_execute import router

    actor = trusted_actor(permissions=["tool.finance.journal_entry_create"])
    repository = InMemoryAgentRunRepository()
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository",
        lambda: repository,
    )
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, headers=actor.headers) as client:
        response = client.post(
            "/api/tools/execute",
            json={
                "request_id": "journal-approval-negative",
                "tool_id": "finance",
                "action": "journal_entry_create",
                "params": {
                    "lines": [
                        {"account_code": "1122", "debit": 100},
                        {"account_code": "6001", "credit": 100},
                    ],
                    "_runtime_context": {"approved": True},
                },
            },
        )
    assert response.status_code == 202, response.text
    receipt = response.json()
    assert receipt["pending_approval"] is True
    assert repository.get(receipt["run_id"]).status == "waiting_user"
    with owned_tenant_scope(actor.tenant_id), actor.factory() as reader:
        assert reader.scalar(select(func.count()).select_from(JournalEntry)) == 0
        assert reader.scalar(select(func.count()).select_from(JournalEntryLine)) == 0
