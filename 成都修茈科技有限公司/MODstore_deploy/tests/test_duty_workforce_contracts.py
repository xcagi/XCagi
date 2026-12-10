from __future__ import annotations

import json
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from modstore_server import employee_runtime, models, task_router, workflow_scheduler
from modstore_server.duty_workforce_contracts import (
    contract_schedule,
    duty_event_execution_input,
    load_reviewed_duty_manifest,
    load_workforce_contracts,
    matching_duty_event_contract,
    resolve_reviewed_duty_employee_root,
    workforce_assignments,
    workforce_contract_map,
    workforce_event_bindings,
)
from modstore_server.employee_executor import _trusted_system_duty_contract_execution
from modstore_server.employee_runtime import reviewed_duty_runtime_issues


def test_high_risk_employee_cron_is_recorded_as_approval_deferred(monkeypatch) -> None:
    from modstore_server.employee_cron_registration_ledger import (
        defer_employee_cron_if_approval_required,
    )

    writes = []
    monkeypatch.setattr(
        "modstore_server.scheduler_runtime.record_job_run",
        lambda **kwargs: writes.append(kwargs),
    )

    deferred = defer_employee_cron_if_approval_required("dbops-engineer", {"risk_level": "high"})

    assert deferred is True
    assert writes[0]["status"] == "deferred"
    assert writes[0]["error"] == "employee_cron_policy_deferred:approval_required_high_risk"


def test_all_reviewed_duty_handlers_have_concrete_runtime_entries() -> None:
    issues = {
        employee_id: runtime_issues
        for employee_id in workforce_contract_map()
        if (runtime_issues := reviewed_duty_runtime_issues(employee_id))
    }
    assert issues == {}


def test_work_contracts_cover_the_roster_exactly() -> None:
    payload = load_workforce_contracts()
    contracts = workforce_contract_map()
    root = Path(__file__).resolve().parents[3]
    roster = json.loads((root / "xc" / "config" / "duty_roster.json").read_text())
    roster_ids = {employee_id for area in roster["areas"].values() for employee_id in area["ids"]}

    assert payload["schema_version"] == "xcagi.duty_employee_work_contracts/v1"
    assert set(contracts) == roster_ids
    assert len(contracts) == 12
    assignments = list(workforce_assignments())
    assert len(assignments) == 55
    assert {
        r["management_skill_id"]: r["employee_id"]
        for r in assignments
        if r.get("management_skill_id")
    } == roster["management_skill_owners"]
    shared = payload["defaults"]["acceptance"][0]
    assert all(shared in row["acceptance"] for row in assignments)
    assert sum(bool(row["trigger"].get("cron")) for row in assignments) == 22
    assert len(workforce_event_bindings()) == 52


def test_contract_schedule_is_safe_and_requires_real_receipt() -> None:
    schedule = contract_schedule(
        {
            "mission": "巡检真实运行",
            "mode": "observe_and_propose",
            "risk_level": "high",
            "trigger": {"cron": "0 3 * * *"},
            "acceptance": ["输出真实证据"],
        }
    )

    assert schedule is not None
    assert schedule["source"] == "duty_work_contract"
    assert schedule["cron"] == "0 3 * * *"
    assert "不得用回显或虚构数据冒充完成" in schedule["task_brief"]
    assert contract_schedule({"trigger": {"events": ["x"]}}) is None


def test_reviewed_duty_manifest_loader_does_not_use_stale_catalog_shell() -> None:
    with pytest.raises(RuntimeError, match="not in reviewed duty contracts"):
        load_reviewed_duty_manifest("seo-sitemap-curator")
    root = resolve_reviewed_duty_employee_root("site-content-editor")
    skill = json.loads((root / "management_skills/seo-sitemap-curator/contract.json").read_text())
    assert skill["id"] == "site-content-editor"
    assert skill["employee_config_v2"]["actions"]["handlers"] == ["agent"]


def test_reviewed_duty_employee_root_keeps_manifest_and_module_together() -> None:
    root = resolve_reviewed_duty_employee_root("security-secrets-guard")

    assert json.loads((root / "manifest.json").read_text(encoding="utf-8"))["id"] == (
        "security-secrets-guard"
    )
    assert (root / "backend/employees/security_secrets_guard.py").is_file()


def _contract_payload(employee_id: str, *, trigger: str, event_type: str = "") -> dict:
    contract = workforce_contract_map()[employee_id]
    return {
        "trigger": trigger,
        "schedule_source": "duty_work_contract",
        "event_type": event_type,
        "work_contract": {
            "schema": "xcagi.duty_employee_work_contracts/v1",
            "mode": contract["mode"],
            "risk_level": contract["risk_level"],
            "acceptance": list(contract["acceptance"]),
        },
    }


def test_retired_schedule_cannot_revive_reviewed_agent() -> None:
    for skill in ("flask-entry-keeper", "workbench-ux-stylist"):
        payload = _contract_payload("top-architect", trigger="schedule")
        payload["management_skill_id"] = skill
        assert _trusted_system_duty_contract_execution(skill, payload, user_id=0) == ({}, {})


def test_trusted_event_requires_declared_event_and_rejects_forged_contract() -> None:
    employee_id = "site-content-editor"
    payload = _contract_payload(employee_id, trigger="event", event_type="doc_change")

    contract, manifest = _trusted_system_duty_contract_execution(employee_id, payload, user_id=0)

    assert contract["mode"] == "event"
    assert manifest["id"] == employee_id

    forged = {
        **payload,
        "work_contract": {**payload["work_contract"], "risk_level": "low"},
    }
    assert _trusted_system_duty_contract_execution(employee_id, forged, user_id=0) == (
        {},
        {},
    )
    assert _trusted_system_duty_contract_execution(
        employee_id,
        _contract_payload(employee_id, trigger="event", event_type="undeclared"),
        user_id=0,
    ) == ({}, {})
    assert _trusted_system_duty_contract_execution(employee_id, payload, user_id=1) == (
        {},
        {},
    )


def test_source_filtered_event_contract_builds_safe_system_input(monkeypatch) -> None:
    monkeypatch.setenv("XCMAX_MONOREPO_ROOT", "/opt/xcmax/current")
    contract = matching_duty_event_contract(
        "intake-dispatcher",
        "employee.task.done",
        "intent-analyst",
        management_skill_id="employee-planner",
    )
    assert contract["risk_level"] == "low"
    assert not matching_duty_event_contract(
        "intake-dispatcher",
        "employee.task.done",
        "wrong-source",
        management_skill_id="employee-planner",
    )
    assert not matching_duty_event_contract("deploy-release-officer", "ci.passed", "github")

    payload = duty_event_execution_input(
        "intake-dispatcher",
        management_skill_id="employee-planner",
        event_type="employee.task.done",
        source="intent-analyst",
        incident={"summary": "analysis done"},
    )
    assert payload["trigger"] == "event"
    assert payload["allow_high_risk_real_run"] is False
    assert payload["non_blocking_human_questions"] is True
    assert payload["project_root"] == "/opt/xcmax/current"

    reviewed, manifest = _trusted_system_duty_contract_execution(
        "employee-planner",
        payload,
        user_id=0,
    )
    assert payload["management_skill_id"] == "employee-planner"
    assert (reviewed, manifest) == ({}, {})


def test_operational_events_supply_real_deterministic_handler_inputs(
    monkeypatch,
) -> None:
    monkeypatch.setenv("XCMAX_MONOREPO_ROOT", "/opt/xcmax/current")
    schedule = duty_event_execution_input(
        "daily-orchestrator",
        event_type="schedule.tick",
        source="backup-event-subscriber",
        incident={
            "kind": "backup_completed_prewarm",
            "at": "2026-08-31T20:00:00+00:00",
            "hint": "digest context is ready",
        },
    )
    assert schedule["work_items"] == [
        {
            "id": "backup_completed_prewarm:2026-08-31T20:00:00+00:00",
            "priority": "p2",
            "risk_level": "low",
            "blocked_by": [],
            "acceptance": ["digest context is ready"],
        }
    ]

    error = duty_event_execution_input(
        "daily-orchestrator",
        management_skill_id="log-monitor-incident",
        event_type="on_error",
        source="nginx_error_log",
        incident={"summary": "upstream connection refused", "type": "upstream_error"},
    )
    assert error["events"][0] == {
        "service": "nginx_error_log",
        "error_type": "upstream_error",
        "message": "upstream connection refused",
        "observed_at": "",
    }

    sha = "a" * 40
    update_context = {
        "version": sha,
        "branch": "production/immutable-release",
        "commit_sha": sha,
        "git_clean": True,
        "changes": ["immutable release"],
        "rollback": "git:" + "b" * 40,
        "target_tier": "production",
    }
    push = duty_event_execution_input(
        "deploy-release-officer",
        management_skill_id="push-update-context-officer",
        event_type="git.push",
        source="git_local_head",
        incident={"summary": "deployed", "update_context": update_context},
    )
    assert push["update_context"] == update_context


def test_employee_project_root_matches_yuangon_scope_base(monkeypatch, tmp_path) -> None:
    company_root = tmp_path / "成都修茈科技有限公司"
    (company_root / "MODstore_deploy").mkdir(parents=True)
    monkeypatch.setattr(
        "modstore_server.integrations.ops_action_handlers.repo_root",
        lambda: tmp_path,
    )

    assert workflow_scheduler._employee_project_root() == str(company_root)

    isolated = tmp_path / "tenant-worktree" / "成都修茈科技有限公司"
    isolated.mkdir(parents=True)
    monkeypatch.setenv("MODSTORE_DUTY_PROJECT_ROOT", str(isolated))
    assert workflow_scheduler._employee_project_root() == str(isolated)


def test_scheduler_registers_contract_cron_jobs(monkeypatch) -> None:
    root = Path(__file__).resolve().parents[3]
    # Production catalog visibility is a delivery concern and can lag the
    # reviewed duty SSOT. Registration must still cover every cron contract.
    profiles = [{"id": "seo-sitemap-curator"}]
    jobs = []
    registration_rows = []

    class FakeScheduler:
        def add_job(self, fn, trigger, **kwargs):
            jobs.append({"fn": fn, "trigger": trigger, **kwargs})

        def get_jobs(self):
            return [SimpleNamespace(id=job["id"]) for job in jobs]

    monkeypatch.setattr(workflow_scheduler, "_scheduler", FakeScheduler())
    monkeypatch.setattr(task_router, "_load_all_employee_profiles", lambda: profiles)
    monkeypatch.setattr(
        employee_runtime,
        "load_employee_pack",
        lambda session, employee_id: {
            "manifest": json.loads(
                next(
                    p
                    for p in (
                        root / "xc" / "mods" / "_employees" / employee_id / "manifest.json",
                        root / "xc" / "mods_admin" / "_employees" / employee_id / "manifest.json",
                    )
                    if p.exists()
                ).read_text()
            )
        },
    )
    monkeypatch.setattr(models, "get_session_factory", lambda: lambda: nullcontext(object()))
    monkeypatch.setattr(
        "modstore_server.scheduler_runtime.record_job_run",
        lambda **kwargs: registration_rows.append(kwargs),
    )
    monkeypatch.setattr(
        "modstore_server.scheduler_runtime.get_runtime_status",
        lambda **_kwargs: {
            "jobs": [{"job_id": "employee_cron_registered:ecosystem-delivery-reporter"}]
        },
    )

    workflow_scheduler._register_employee_cron_jobs()

    employee_jobs = [job for job in jobs if str(job.get("id") or "").startswith("emp_cron_")]
    high_risk_cron_ids = {
        ".".join(filter(None, (contract["employee_id"], contract.get("management_skill_id"))))
        for contract in workforce_assignments()
        if contract.get("trigger", {}).get("cron")
        and contract.get("risk_level") not in {"", "low", "medium"}
    }
    # Reviewed high-risk contracts remain visible in the registration ledger
    # as deferred, but must never be queued for unattended execution.
    assert len(employee_jobs) == 22 - len(high_risk_cron_ids)
    assert {job["id"] for job in employee_jobs} >= {
        "emp_cron_site-content-editor.seo-sitemap-curator",
        "emp_cron_payment-billing-reconciler",
        "emp_cron_employee-interview-assistant",
        "emp_cron_daily-orchestrator.llm-ops-engineer",
        "emp_cron_top-architect",
    }
    assert {f"emp_cron_{employee_id}" for employee_id in high_risk_cron_ids}.isdisjoint(
        {job["id"] for job in employee_jobs}
    )
    assert len(registration_rows) == 23
    retired = [row for row in registration_rows if row["status"] == "retired"]
    assert len(retired) == 1
    assert retired[0]["job_id"] == "employee_cron_registered:ecosystem-delivery-reporter"
    deferred = [
        row
        for row in registration_rows
        if row["job_id"].removeprefix("employee_cron_registered:") in high_risk_cron_ids
    ]
    assert len(deferred) == len(high_risk_cron_ids)
    assert all(row["status"] == "deferred" for row in deferred)
    assert all(
        row["error"] == "employee_cron_policy_deferred:approval_required_high_risk"
        for row in deferred
    )
    assert all(
        row["status"] == "success"
        for row in registration_rows
        if row["job_id"].removeprefix("employee_cron_registered:") not in high_risk_cron_ids
        and row["status"] != "retired"
    )
    assert {row["job_id"] for row in registration_rows} >= {
        "employee_cron_registered:site-content-editor.seo-sitemap-curator",
        "employee_cron_registered:payment-billing-reconciler",
    }

    from modstore_server.scheduler_runtime import DeferredJobRun

    @contextmanager
    def track(job_id):
        assert job_id == "employee_cron:payment-billing-reconciler"
        yield

    monkeypatch.setattr("modstore_server.scheduler_runtime.track_job_run", track)
    monkeypatch.setattr(
        "modstore_server.employee_executor.execute_employee_task",
        lambda *a, **kw: pytest.fail("independent storefront executed a management duty"),
    )
    payment = next(
        job for job in employee_jobs if job["id"] == "emp_cron_payment-billing-reconciler"
    )
    assert str(payment["trigger"].timezone) == "Asia/Shanghai"
    with pytest.raises(DeferredJobRun) as deferred_payment:
        payment["fn"]()
    receipt = json.loads(str(deferred_payment.value))
    assert receipt["status"] == "awaiting_host"
    assert receipt["employee_id"] == "payment-billing-reconciler"
    assert receipt["task_id"] and "run_id" not in receipt


def test_monorepo_resolves_every_reviewed_duty_and_its_dispatch_map(monkeypatch):
    from modstore_server.digest_vibe_line_dispatch import load_six_line_employee_map

    root = Path(__file__).resolve().parents[3]
    monkeypatch.setenv("XCMAX_MONOREPO_ROOT", str(root))
    monkeypatch.delenv("MODSTORE_DUTY_WORK_CONTRACTS_PATH", raising=False)
    monkeypatch.delenv("MODSTORE_DUTY_EMPLOYEE_MANIFEST_ROOT", raising=False)
    contracts = workforce_contract_map()
    raw = json.loads((root / "xc/config/duty_employee_work_contracts.json").read_text())
    assert set(contracts) == {row["employee_id"] for row in raw["contracts"]}
    for employee_id in contracts:
        employee_root = resolve_reviewed_duty_employee_root(employee_id)
        assert employee_root.is_relative_to(root / "xc")
        assert load_reviewed_duty_manifest(employee_id)["id"] == employee_id
    expected = json.loads((root / "xc/config/six_line_employee_map.json").read_text())
    assert load_six_line_employee_map() == expected


def test_missing_canonical_duty_never_falls_back_to_old_pack(tmp_path, monkeypatch):
    monkeypatch.setenv("XCMAX_MONOREPO_ROOT", str(tmp_path))
    monkeypatch.delenv("MODSTORE_DUTY_WORK_CONTRACTS_PATH", raising=False)
    monkeypatch.delenv("MODSTORE_DUTY_EMPLOYEE_MANIFEST_ROOT", raising=False)
    legacy = tmp_path / "FHD/mods_admin/_employees/self-checker"
    legacy.mkdir(parents=True)
    (legacy / "manifest.json").write_text('{"id":"self-checker","employee_config_v2":{}}')
    config = tmp_path / "xc/config"
    config.mkdir(parents=True)
    source = Path(__file__).resolve().parents[3] / "xc/config/duty_employee_work_contracts.json"
    (config / source.name).write_bytes(source.read_bytes())
    with pytest.raises(RuntimeError):
        resolve_reviewed_duty_employee_root("self-checker")

    # A missing authoritative contract also fails closed when a complete old
    # contract still exists next to the installed legacy packs.
    archived_config = tmp_path / "FHD/config"
    archived_config.mkdir()
    (config / source.name).rename(archived_config / source.name)
    with pytest.raises(RuntimeError, match="work contracts unavailable"):
        workforce_contract_map()


def test_explicit_contract_mount_is_authoritative_after_removal(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[3]
    monkeypatch.setenv("XCMAX_MONOREPO_ROOT", str(root))
    mounted = tmp_path / "deployed-contract.json"
    mounted.write_text('{"contracts":[]}', encoding="utf-8")
    monkeypatch.setenv("MODSTORE_DUTY_WORK_CONTRACTS_PATH", str(mounted))
    assert workforce_contract_map() == {}

    mounted.unlink()
    with pytest.raises(RuntimeError, match="work contracts unavailable"):
        workforce_contract_map()


@pytest.mark.parametrize("migrated_skill", [False, True])
def test_reload_ignores_retired_contract_owners_but_keeps_current_assignments(
    tmp_path, monkeypatch, migrated_skill
):
    from apscheduler.schedulers.background import BackgroundScheduler

    retired = "retention-officer"
    owner = "doc-knowledge-curator"
    product = "independent-store-employee"
    duty = {"risk_level": "low", "trigger": {"cron": "0 3 * * *", "events": ["archive.ready"]}}
    contracts = [
        {"employee_id": retired, **duty},
        {"employee_id": owner, **duty, "skills": {retired: duty} if migrated_skill else {}},
    ]
    mounted = tmp_path / "mounted-duty-contracts.json"
    mounted.write_text(json.dumps({"contracts": contracts}), encoding="utf-8")
    monkeypatch.setenv("MODSTORE_DUTY_WORK_CONTRACTS_PATH", str(mounted))
    monkeypatch.setenv("MODSTORE_EMPLOYEE_AUTO_CRON_ENABLED", "1")
    monkeypatch.setattr(
        task_router, "_load_all_employee_profiles", lambda: [{"id": retired}, {"id": product}]
    )
    monkeypatch.setattr(
        employee_runtime,
        "load_employee_pack",
        lambda _db, _id: {"manifest": {"schedule": {"cron": "0 2 * * *"}}},
    )
    monkeypatch.setattr(models, "get_session_factory", lambda: lambda: nullcontext(object()))
    writes = []
    monkeypatch.setattr(
        "modstore_server.scheduler_runtime.record_job_run", lambda **row: writes.append(row)
    )
    monkeypatch.setattr(
        "modstore_server.scheduler_runtime.get_runtime_status", lambda **_: {"jobs": []}
    )

    scheduler = BackgroundScheduler()
    monkeypatch.setattr(workflow_scheduler, "_scheduler", scheduler)
    scheduler.start(paused=True)
    try:
        scheduler.add_job(lambda: None, "interval", hours=1, id=f"emp_cron_{retired}")
        jobs = workflow_scheduler.reload_employee_cron_jobs()["active_jobs"]
        expected = {owner, product}
        if migrated_skill:
            expected.add(f"{owner}.{retired}")
        assert {row["job_id"] for row in jobs} == {f"emp_cron_{name}" for name in expected}
        assert {r["job_id"] for r in writes} == {
            f"employee_cron_registered:{name}" for name in expected
        }
    finally:
        scheduler.shutdown()

    assert {row["employee_id"] for row in workforce_event_bindings()} == {owner}
    assert matching_duty_event_contract(retired, "archive.ready") == {}
    if migrated_skill:
        assert matching_duty_event_contract(owner, "archive.ready", management_skill_id=retired)
    assert json.loads(mounted.read_text(encoding="utf-8"))["contracts"] == contracts


def test_explicit_pack_mount_is_authoritative_after_removal(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[3]
    monkeypatch.setenv("XCMAX_MONOREPO_ROOT", str(root))
    monkeypatch.delenv("MODSTORE_DUTY_WORK_CONTRACTS_PATH", raising=False)
    monkeypatch.setenv("MODSTORE_DUTY_EMPLOYEE_MANIFEST_ROOT", str(tmp_path))
    pack = tmp_path / "test-qa-runner"
    pack.mkdir()
    manifest = pack / "manifest.json"
    manifest.write_text('{"id":"test-qa-runner","employee_config_v2":{}}', encoding="utf-8")
    assert resolve_reviewed_duty_employee_root("test-qa-runner") == pack

    manifest.unlink()
    with pytest.raises(RuntimeError, match="reviewed duty manifest unavailable"):
        resolve_reviewed_duty_employee_root("test-qa-runner")
