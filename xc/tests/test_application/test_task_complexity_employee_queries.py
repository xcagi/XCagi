"""Measure the original complexity call with an isolated account, installed employee and SQL ledger."""

import json
import math
import os
import re
import shutil
import time
from pathlib import Path

import pytest
from sqlalchemy import event

from app.application import capability_catalog
from app.application.agent_orchestrator.run_models import AgentRun
from app.application.agent_runtime.task_complexity import assess_task, initialize_complexity
from app.domain.task_lifecycle.agent_runtime_contract import build_goal_contract
from app.infrastructure.xiaox.binding import XiaoxBinding
from app.infrastructure.xiaox.tools import XiaoxToolBridge
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_application.test_employee_catalog_contract_facts import PERMISSIONS, _ledger, _run


HISTORY_TABLES = re.compile(
    r"\b(?:from|join)\s+(?:agent_runs|agent_tasks|agent_task_executions|agent_task_workers)\b",
    re.IGNORECASE,
)
EMPLOYEE = "excel-full-read-employee"


@pytest.fixture
def employee_account(tmp_path, monkeypatch, trusted_actor):
    from app.infrastructure.mods import mod_manager
    from app.mod_sdk import edition_policy, employee_tool_registry

    mods = tmp_path / "mods"
    installed = mods / "_employees" / EMPLOYEE
    installed.parent.mkdir(parents=True)
    # The registry discovers one genuine, runnable, bundled first-party package.
    bundled = Path(__file__).resolve().parents[2] / "mods" / "_employees" / EMPLOYEE
    shutil.copytree(bundled, installed)
    monkeypatch.setattr(edition_policy, "bundled_mods_dir", lambda: bundled.parents[1])
    monkeypatch.setattr(mod_manager, "_default_mods_root", lambda: str(mods))
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    employee_tool_registry._cached_tool_rows.cache_clear()
    try:
        yield _ledger(trusted_actor(permissions=PERMISSIONS), monkeypatch)
    finally:
        employee_tool_registry._cached_tool_rows.cache_clear()


def _binding(actor):
    run = AgentRun(user_id=str(actor.user_id), message="检查客户任务", status="running")
    run.metadata.update(
        runtime_type="xiaox",
        runtime_context=actor.context,
        xiaox_runtime={"allowed_actions": ["employee.execute"]},
    )
    goal = build_goal_contract(run)
    run.metadata.update(runtime_goal_contract=goal, runtime_goal_digest=goal["digest"])
    initialize_complexity(run)
    return XiaoxBinding(run)


@pytest.mark.parametrize("task_count", [0, 10, 100])
def test_delegation_existence_does_not_read_employee_task_history(
    employee_account, monkeypatch, task_count
):
    ledger = employee_account
    binding = _binding(ledger.actor)
    engine = ledger.actor.factory.kw["bind"]
    for index in range(task_count):
        _run(ledger, f"catalog-benchmark-{index}", employee=EMPLOYEE)
    original = capability_catalog.available_employees
    assert [row["employee_id"] for row in original(binding.context, include_execution_facts=False)] == [
        EMPLOYEE
    ]
    counts = {"total_selects": 0, "history_selects": 0}

    def count_select(connection, cursor, statement, parameters, context, executemany):
        if statement.lstrip().lower().startswith("select"):
            counts["total_selects"] += 1
            if HISTORY_TABLES.search(statement):
                counts["history_selects"] += 1

    def with_history(context, *, include_execution_facts=True):
        return original(context, include_execution_facts=True)

    samples = int(os.environ.get("XCAGI_COMPLEXITY_QUERY_SAMPLES", "1"))
    assert samples > 0
    rows = {"original": [], "fixed": []}
    event.listen(engine, "before_cursor_execute", count_select)
    try:
        # Both variants retain the same catalog, actor, SQL data and host entry point.
        # Alternate order, omit the first pair used to warm caches.
        for index in range(samples + 1):
            variants = ("original", "fixed") if index % 2 == 0 else ("fixed", "original")
            for variant in variants:
                with monkeypatch.context() as patch:
                    if variant == "original":
                        patch.setattr(capability_catalog, "available_employees", with_history)
                    counts.update(total_selects=0, history_selects=0)
                    start = time.perf_counter_ns()
                    result = assess_task(XiaoxToolBridge, binding, {})
                    elapsed = (time.perf_counter_ns() - start) / 1_000_000
                assert result["success"] and result["host_facts"]["can_delegate"]
                if variant == "fixed":
                    assert counts["history_selects"] == 0
                else:
                    assert counts["history_selects"] >= 1 + 2 * task_count
                if index:
                    rows[variant].append({"elapsed_ms": elapsed, **counts})
    finally:
        event.remove(engine, "before_cursor_execute", count_select)

    report_dir = os.environ.get("XCAGI_COMPLEXITY_QUERY_RECEIPTS")
    if report_dir:
        report = {"tasks": task_count, "samples_per_variant": samples, "variants": {}}
        for variant, observed in rows.items():
            ordered = sorted(row["elapsed_ms"] for row in observed)
            report["variants"][variant] = {
                "latency_ms": {
                    f"p{percent}": round(ordered[math.ceil(percent * samples / 100) - 1], 4)
                    for percent in (50, 95, 99)
                },
                "samples": observed,
            }
        path = Path(report_dir) / f"employee-queries-{task_count}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=2), encoding="utf-8")
