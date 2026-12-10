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
from app.infrastructure.xiaox.binding import XiaoxBinding, XiaoxBindingError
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
    employee_tool_registry.invalidate_employee_tool_cache()
    try:
        ledger = _ledger(trusted_actor(permissions=PERMISSIONS), monkeypatch)
        ledger.installed = installed
        yield ledger
    finally:
        employee_tool_registry.invalidate_employee_tool_cache()


def _binding(actor, *, context=None):
    run = AgentRun(user_id=str(actor.user_id), message="检查客户任务", status="running")
    run.metadata.update(
        runtime_type="xiaox",
        runtime_context=actor.context if context is None else context,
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
    assert [
        row["employee_id"] for row in original(binding.context, include_execution_facts=False)
    ] == [EMPLOYEE]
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


@pytest.mark.parametrize(
    "reason",
    ["missing_list", "missing_execute", "wrong_tenant", "retired", "bad_signature", "no_runtime"],
)
def test_delegation_remains_closed_when_admission_fails(employee_account, reason, monkeypatch):
    from app.application.employee_runtime import loader
    from app.db.models.permission import Role
    from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError
    from app.mod_sdk.duty_roster import retired_duty_employee_ids
    from app.mod_sdk.employee_tool_registry import invalidate_employee_tool_cache

    ledger = employee_account
    actor = ledger.actor
    binding = _binding(actor)
    if reason in {"missing_list", "missing_execute"}:
        revoked = {"missing_list": "employee.list", "missing_execute": "employee.execute"}[reason]
        with actor.factory.begin() as db:
            role = db.query(Role).filter_by(name="user").one()
            role.permissions = [
                permission for permission in role.permissions if permission.code != revoked
            ]
    elif reason == "wrong_tenant":
        binding = _binding(actor, context={**actor.context, "tenant_id": str(actor.tenant_id + 1)})
    elif reason == "retired":
        retired = sorted(retired_duty_employee_ids())[0]
        dest = ledger.installed.rename(ledger.installed.with_name(retired))
        manifest = dest / "manifest.json"
        config = json.loads(manifest.read_text(encoding="utf-8"))
        config["id"] = retired
        manifest.write_text(json.dumps(config), encoding="utf-8")
        assert loader.resolve_pack_dir(retired) is None
    elif reason == "bad_signature":
        receipt = ledger.installed / ".xcagi-install-receipt.json"
        receipt.write_text(json.dumps({"signature_verified": False}), encoding="utf-8")
        assert loader.verify_direct_python_pack_trust(ledger.installed) == (
            False,
            "missing_verified_install_receipt",
        )
    elif reason == "no_runtime":
        shutil.rmtree(ledger.installed / "backend")
        (ledger.installed / "rule_spec.json").unlink()
        assert not loader.pack_has_direct_python_runtime(ledger.installed)

    invalidate_employee_tool_cache()
    for detailed in (True, False):
        if reason == "wrong_tenant":
            with pytest.raises(AgentModAuthorizationError):
                capability_catalog.available_employees(
                    binding.context, include_execution_facts=detailed
                )
        else:
            assert (
                capability_catalog.available_employees(
                    binding.context, include_execution_facts=detailed
                )
                == []
            )
    if reason == "wrong_tenant":
        from copy import deepcopy

        from app.application.agent_runtime import task_complexity

        # A revoked identity is not an authorized actor with an empty directory.
        # Keep the real authorization path and fail if it reads downstream facts.
        before = deepcopy(binding.run.to_dict())

        def forbidden(*args, **kwargs):
            pytest.fail("cross-tenant assessment must not read downstream host facts")

        monkeypatch.setattr(task_complexity, "_attachment_metadata", forbidden)
        monkeypatch.setattr(capability_catalog, "available_employees", forbidden)
        with pytest.raises(XiaoxBindingError) as denied:
            assess_task(XiaoxToolBridge, binding, {})
        assert denied.value.code == "permission_denied"
        assert denied.value.before_dispatch is True
        assert isinstance(denied.value.__cause__, AgentModAuthorizationError)
        assert binding.run.to_dict() == before
        return

    result = assess_task(XiaoxToolBridge, binding, {})
    assert result["success"] and result["host_facts"]["can_delegate"] is False


def test_assessment_denied_if_employee_catalogue_recheck_loses_authority(
    employee_account, monkeypatch
):
    from copy import deepcopy

    from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError

    actor = employee_account.actor
    binding = _binding(actor)
    before = deepcopy(binding.run.to_dict())
    original = capability_catalog.available_employees
    rechecks = []

    def employee_recheck(context, *, include_execution_facts=True):
        rechecks.append(include_execution_facts)
        # Keep the real catalogue authorization check. Simulate the authority
        # becoming invalid between projection and the employee lookup.
        return original(
            {**context, "tenant_id": str(actor.tenant_id + 1)},
            include_execution_facts=include_execution_facts,
        )

    monkeypatch.setattr(capability_catalog, "available_employees", employee_recheck)
    with pytest.raises(XiaoxBindingError) as denied:
        assess_task(XiaoxToolBridge, binding, {})
    assert rechecks == [False]
    assert denied.value.code == "permission_denied"
    assert denied.value.before_dispatch is True
    assert isinstance(denied.value.__cause__, AgentModAuthorizationError)
    assert binding.run.to_dict() == before
