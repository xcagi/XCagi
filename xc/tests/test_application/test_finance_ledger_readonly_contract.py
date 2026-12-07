"""Exact ledger-query contract; no generic LOW-risk or name-based exemption."""

from datetime import date, timedelta

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

from app.application.agent_orchestrator.business_action_ledger import (
    BusinessActionLedger,
)
from app.application.agent_orchestrator.run_models import AgentStep
from app.application.agent_orchestrator.tool_executor import AgentToolExecutor
from app.application.agent_orchestrator.tool_spec import get_tool_action_spec
from app.db.models import ChartOfAccount, JournalEntry, JournalEntryLine
from app.domain.shared_services.accounting_services import query_financial_ledger
from app.domain.value_objects.date_range import DateRange
from app.infrastructure.tenant_scope import tenant_scope
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def test_only_reviewed_finance_read_is_exempt():
    spec = get_tool_action_spec("finance", "ledger_query")
    assert spec.read_only and spec.idempotent and spec.risk == "low"
    assert spec.permission == "tool.finance.ledger_query" and spec.required_params == []
    for action in (
        "journal_entry_create",
        "journal_entry_reverse",
        "chart_seed",
        "aging_report",
    ):
        assert not get_tool_action_spec("finance", action).read_only


def test_ledger_period_filters_by_both_calendar_month_boundaries(trusted_actor):
    actor = trusted_actor(permissions=["tool.finance.ledger_query"])
    month = DateRange.this_month()
    with tenant_scope(actor.tenant_id), actor.factory.begin() as db:
        db.add_all(
            JournalEntry(tenant_id=actor.tenant_id, entry_no=entry, journal_date=when)
            for entry, when in (
                ("previous", month.start - timedelta(days=1)),
                ("first", month.start),
                ("last", month.end),
                ("next", month.end + timedelta(days=1)),
            )
        )
    step = AgentStep(
        node_id="monthly-ledger",
        tool_id="finance",
        action="ledger_query",
        params={"period": "this_month"},
    )
    result = AgentToolExecutor().execute(step, runtime_context=actor.context)
    assert result["success"] is True
    assert [entry["entry_no"] for entry in result["data"]] == ["last", "first"]


@pytest.mark.parametrize("params", [{}, {"account_code": "1000"}, {"account_code": "missing"}])
def test_real_ledger_route_preserves_result_and_never_writes(trusted_actor, monkeypatch, params):
    actor = trusted_actor(permissions=["tool.finance.ledger_query"])
    denied = trusted_actor(role="no-finance", permissions=[])
    for tenant, number in ((7, "visible"), (8, "foreign")):
        with tenant_scope(tenant), actor.factory.begin() as db:
            account = ChartOfAccount(tenant_id=tenant, code="1000", name=number)
            db.add(account)
            db.flush()
            db.add(
                JournalEntry(
                    tenant_id=tenant,
                    entry_no=number,
                    journal_date=date(2026, 1, 1),
                    lines=[
                        JournalEntryLine(
                            tenant_id=tenant,
                            account_id=account.id,
                            account_code="1000",
                            debit=1,
                            credit=0,
                        )
                    ],
                )
            )
    with tenant_scope(7):
        expected = query_financial_ledger(**params)
    if not params:
        assert expected["total"] == 1 and expected["data"][0]["entry_no"] == "visible"
    elif params["account_code"] == "1000":
        assert expected["total"] == 1 and expected["data"][0]["entry_no"] == "visible"
        assert expected["account"]["name"] == "visible" and expected["data"][0]["debit"] == 1
    else:
        assert expected == {"success": False, "message": "科目不存在", "data": []}

    def dump():
        with actor.factory.kw["bind"].connect() as connection:
            return list(connection.connection.driver_connection.iterdump())

    def reject_claim(*args, **kwargs):
        pytest.fail("A pure ledger query must not claim the business-action ledger")

    def read_sql_only(connection, cursor, statement, parameters, context, executemany):
        assert statement.lstrip().split()[0].upper() in {"SELECT", "PRAGMA"}, statement

    monkeypatch.setattr(BusinessActionLedger, "claim", reject_claim)
    before = dump()
    event.listen(Engine, "before_cursor_execute", read_sql_only)
    try:
        executor = AgentToolExecutor()
        step = AgentStep(
            node_id="ledger-read",
            tool_id="finance",
            action="ledger_query",
            params=params,
        )
        assert executor.execute(step, runtime_context=actor.context) == expected
        assert executor.execute(step, runtime_context=actor.context) == expected
        for context, code in (
            ({}, "tool_identity_required"),
            (denied.context, "tool_permission_denied"),
        ):
            result = executor.execute(step, runtime_context=context)
            assert result["success"] is False and result["error_code"] == code
        forged = AgentStep(
            node_id="foreign",
            tool_id="finance",
            action="ledger_query",
            params={**params, "tenant_id": 8},
        )
        result = executor.execute(forged, runtime_context=actor.context)
        assert result["success"] is False and result["error_code"] == "tool_identity_override"
    finally:
        event.remove(Engine, "before_cursor_execute", read_sql_only)
    assert dump() == before

@pytest.mark.parametrize("by_code", [False, True])
def test_filtered_ledger_paginates_matching_lines_with_stable_total(trusted_actor, by_code):
    actor = trusted_actor(permissions=["tool.finance.ledger_query"])
    day = date(2026, 1, 1)
    with tenant_scope(actor.tenant_id), actor.factory.begin() as db:
        selected = ChartOfAccount(tenant_id=actor.tenant_id, code="1122", name="selected")
        other = ChartOfAccount(tenant_id=actor.tenant_id, code="6001", name="other")
        db.add_all([selected, other])
        db.flush()
        selected_id = selected.id

        def add_entry(number, account, references, *, status="posted", when=day):
            db.add(
                JournalEntry(
                    tenant_id=actor.tenant_id,
                    entry_no=number,
                    journal_date=when,
                    status=status,
                    lines=[
                        JournalEntryLine(
                            tenant_id=actor.tenant_id,
                            account_id=account.id,
                            account_code=account.code,
                            debit=1,
                            credit=0,
                            reference=reference,
                        )
                        for reference in references
                    ],
                )
            )
            db.flush()

        add_entry("oldest", selected, ["a", "b"])
        add_entry("matching", selected, ["c"])
        add_entry("draft", selected, ["draft"], status="draft")
        add_entry("before", selected, ["before"], when=day - timedelta(days=1))
        for i in range(3):
            add_entry(f"unrelated-{i}", other, [str(i)])
    with tenant_scope(8), actor.factory.begin() as db:
        foreign = ChartOfAccount(tenant_id=8, code="1122", name="foreign")
        db.add(foreign)
        db.flush()
        db.add(JournalEntry(
            tenant_id=8, entry_no="foreign", journal_date=day, status="posted",
            lines=[JournalEntryLine(tenant_id=8, account_id=foreign.id,
                                    account_code="1122", debit=1, credit=0)],
        ))

    params = {"account_code": "1122"} if by_code else {"account_id": selected_id}
    executor = AgentToolExecutor()
    def query(page):
        return executor.execute(
            AgentStep(
                node_id=f"ledger-page-{page}", tool_id="finance", action="ledger_query",
                params={**params, "page": page, "per_page": 2, "status": "posted",
                        "start_date": day.isoformat(), "end_date": day.isoformat()},
            ),
            runtime_context=actor.context,
        )

    first, second, empty = (query(page) for page in (1, 2, 3))
    for result in (first, second, empty):
        assert result["success"] is True
        assert result["total"] == 3
    assert [row["reference"] for row in first["data"]] == ["c", "a"]
    assert [row["reference"] for row in second["data"]] == ["b"]
    assert empty["data"] == []
