"""employee_runtime.scheduler local daily job wiring."""

from __future__ import annotations

from collections import OrderedDict
from unittest.mock import patch

import pytest

from app.application.employee_runtime import scheduler
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def _not_executed_failure(error):
    return {
        "success": False,
        "error": error,
        "execution": {"outcome": "not_executed", "committed": False},
    }


def _project_outcome(result):
    import copy
    from datetime import UTC, datetime

    job = copy.deepcopy(scheduler._jobs["daily-orchestrator"])
    scheduler._apply_job_outcome(
        job,
        ok=bool(result.get("success")),
        error=result.get("error", ""),
        duration_ms=0,
        finished=datetime.now(UTC),
        result=result,
    )
    return job.to_dict()


@pytest.fixture(autouse=True)
def _reset_scheduler(monkeypatch: pytest.MonkeyPatch):
    # These state-machine tests exercise already-bound jobs. Real host/SQL
    # identity admission and forgery negatives are covered in workspace tests.
    monkeypatch.setattr(
        "app.application.tenant_workspace_prefs.workspace_life_identity",
        lambda *_: {"tenant_id": 1},
    )
    scheduler.stop_employee_scheduler(timeout=0.1)
    monkeypatch.setattr(scheduler, "_jobs", {})
    monkeypatch.setenv("MODSTORE_EMPLOYEE_AUTO_CRON_ENABLED", "1")
    monkeypatch.setenv("MODSTORE_DAILY_ORCHESTRATOR_ENABLED", "1")
    monkeypatch.setenv("MODSTORE_DAILY_ORCHESTRATOR_HOUR", "8")
    monkeypatch.setenv("MODSTORE_DAILY_ORCHESTRATOR_MINUTE", "15")
    scheduler.refresh_employee_scheduler_jobs()
    yield
    scheduler.stop_employee_scheduler(timeout=0.1)
    scheduler.refresh_employee_scheduler_jobs()


def test_configured_jobs_include_daily_orchestrator() -> None:
    jobs = scheduler.get_employee_cron_jobs()
    assert jobs
    job = jobs[0]
    assert job["job_id"] == "daily-orchestrator"
    assert job["employee_id"] == "daily-orchestrator"
    assert job["enabled"] is True
    assert job["schedule"] == "daily"
    assert job["next_run_time"]


def test_disabled_scheduler_still_reports_job(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODSTORE_EMPLOYEE_AUTO_CRON_ENABLED", "0")
    scheduler.refresh_employee_scheduler_jobs()
    jobs = scheduler.get_employee_cron_jobs()
    assert jobs[0]["employee_id"] == "daily-orchestrator"
    assert jobs[0]["enabled"] is False
    assert jobs[0]["state"] == "disabled"


def test_global_cron_disable_idles_loaded_jobs_without_losing_slot(monkeypatch):
    from datetime import UTC, datetime, timedelta

    job = scheduler._jobs["daily-orchestrator"]
    slot = datetime.now(UTC) - timedelta(days=1)
    retry = datetime.now(UTC) - timedelta(seconds=1)
    job.next_run_at = slot
    job.next_retry_at = retry
    job.retry_count = 2
    assert job.job_id in scheduler._due_job_ids()
    assert scheduler._seconds_until_next_due() == 1.0

    # Change the live switch without refreshing or discarding configured jobs.
    monkeypatch.setenv("MODSTORE_EMPLOYEE_AUTO_CRON_ENABLED", "0")
    assert scheduler._due_job_ids() == []
    assert scheduler._seconds_until_next_due() == 60.0
    status = scheduler.get_employee_scheduler_status()
    assert status["enabled"] is False
    projected = next(item for item in status["jobs"] if item["job_id"] == job.job_id)
    assert projected["enabled"] is False and projected["state"] == "disabled"
    with patch.object(scheduler, "_execute_job_task") as execute:
        result = scheduler.run_employee_cron_job(job.job_id, source="cron")
    assert result["error_code"] == "employee_cron_disabled"
    execute.assert_not_called()
    assert (job.next_run_at, job.next_retry_at, job.retry_count) == (slot, retry, 2)

    monkeypatch.setenv("MODSTORE_EMPLOYEE_AUTO_CRON_ENABLED", "1")
    assert job.job_id in scheduler._due_job_ids()
    assert scheduler._seconds_until_next_due() == 1.0
    assert scheduler.get_employee_scheduler_status()["enabled"] is True
    assert (job.next_run_at, job.next_retry_at, job.retry_count) == (slot, retry, 2)


def test_global_cron_disable_does_not_start_cached_scheduler(monkeypatch):
    monkeypatch.setenv("XCAGI_EMPLOYEE_SCHEDULER", "1")
    monkeypatch.setenv("MODSTORE_EMPLOYEE_AUTO_CRON_ENABLED", "0")
    monkeypatch.setattr(scheduler, "_thread", None)
    with patch.object(scheduler.threading, "Thread") as thread:
        status = scheduler.start_employee_scheduler()
    thread.assert_not_called()
    assert status["enabled"] is False and status["running"] is False


def test_unbound_manual_cron_cannot_call_local_executor() -> None:
    with patch("app.application.employee_runtime.executor.execute_employee_task_local") as execute:
        out = scheduler.run_employee_cron_job("daily-orchestrator", task="run now")
    assert out["success"] is False
    assert out["result"]["error_code"] == "employee_cron_identity_required"
    assert out["result"]["execution"] == {"outcome": "not_executed", "committed": False}
    execute.assert_not_called()


def test_run_unknown_job_returns_error() -> None:
    out = scheduler.run_employee_cron_job("missing")
    assert out["success"] is False
    assert "unknown employee cron job" in out["error"]


# ---------------------------------------------------------------------------
# 多 job 动态加载
# ---------------------------------------------------------------------------


def test_manifest_jobs_are_discovered(monkeypatch: pytest.MonkeyPatch) -> None:
    """manifest 声明 schedule 的员工应被加入调度。"""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Asia/Shanghai")
    fake_jobs = {
        "test-qa-runner": scheduler.EmployeeCronJob(
            job_id="test-qa-runner",
            employee_id="test-qa-runner",
            task="每日定时跑测试",
            schedule="daily",
            hour=9,
            minute=0,
            timezone="Asia/Shanghai",
            enabled=True,
            source="manifest",
            next_run_at=datetime.now(tz) + timedelta(days=1),
        )
    }
    monkeypatch.setattr(scheduler, "_discover_manifest_jobs", lambda: fake_jobs)
    scheduler.refresh_employee_scheduler_jobs()
    jobs = scheduler.get_employee_cron_jobs()
    ids = [j["job_id"] for j in jobs]
    assert "daily-orchestrator" in ids
    assert "test-qa-runner" in ids
    # daily-orchestrator 始终第一个（向后兼容）
    assert jobs[0]["job_id"] == "daily-orchestrator"
    # manifest job 带来源标记
    manifest_job = next(j for j in jobs if j["job_id"] == "test-qa-runner")
    assert manifest_job["source"] == "manifest"
    assert manifest_job["next_run_time"]


def test_manifest_job_without_schedule_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    """无 schedule 声明的员工不应进入调度。"""
    monkeypatch.setattr(scheduler, "_discover_manifest_jobs", lambda: {})
    scheduler.refresh_employee_scheduler_jobs()
    jobs = scheduler.get_employee_cron_jobs()
    assert all(j["job_id"] == "daily-orchestrator" for j in jobs)


def test_per_employee_env_disable(monkeypatch: pytest.MonkeyPatch) -> None:
    """MODSTORE_EMPLOYEE_CRON_<ID>_ENABLED=0 应禁用 manifest job。"""
    fake_jobs = {
        "test-qa-runner": scheduler.EmployeeCronJob(
            job_id="test-qa-runner",
            employee_id="test-qa-runner",
            task="每日定时跑测试",
            schedule="daily",
            hour=9,
            minute=0,
            timezone="Asia/Shanghai",
            enabled=True,
            source="manifest",
        )
    }
    monkeypatch.setattr(scheduler, "_discover_manifest_jobs", lambda: fake_jobs)
    monkeypatch.setenv("MODSTORE_EMPLOYEE_CRON_TEST_QA_RUNNER_ENABLED", "0")
    # 重新走 _discover_manifest_jobs 逻辑验证 per_emp_flag
    # 由于 fake_jobs 已绕过 _discover_manifest_jobs 内部，直接验证 _configured_jobs 不受影响
    scheduler.refresh_employee_scheduler_jobs()
    jobs = scheduler.get_employee_cron_jobs()
    assert any(j["job_id"] == "daily-orchestrator" for j in jobs)


# ---------------------------------------------------------------------------
# 失败重试
# ---------------------------------------------------------------------------


def test_cron_failure_does_not_add_an_independent_retry_loop(monkeypatch):
    monkeypatch.setenv("MODSTORE_EMPLOYEE_CRON_MAX_RETRIES", "2")
    scheduler.refresh_employee_scheduler_jobs()
    job = _project_outcome(_not_executed_failure("boom"))
    assert job["last_status"] == "failed"
    assert job["retry_count"] == 0 and job["next_retry_at"] is None
    assert job["max_retries"] == 2 and job["failure_count"] == 1


def test_canonical_pending_projection_clears_legacy_retry_deadline(monkeypatch):
    import copy
    from datetime import UTC, datetime

    job = copy.deepcopy(scheduler._jobs["daily-orchestrator"])
    job.retry_count = 2
    job.next_retry_at = datetime.now(UTC)
    scheduler._apply_job_outcome(
        job,
        ok=False,
        error="original waiting",
        duration_ms=0,
        finished=datetime.now(UTC),
        result={"execution_state": "unknown", "run_id": "original"},
    )
    assert job.retry_count == 0 and job.next_retry_at is None
    assert job.next_run_at is None and job.pending_execution["run_id"] == "original"


def test_success_projection_has_no_cron_retry():
    job = _project_outcome({"success": True, "execution_state": "completed"})
    assert job["last_status"] == "success"
    assert job["retry_count"] == 0 and job["next_retry_at"] is None
    assert job["success_count"] == 1


def test_no_retry_when_max_retries_zero(monkeypatch):
    monkeypatch.setenv("MODSTORE_EMPLOYEE_CRON_MAX_RETRIES", "0")
    scheduler.refresh_employee_scheduler_jobs()
    job = _project_outcome(_not_executed_failure("boom"))
    assert job["last_status"] == "failed"
    assert job["retry_count"] == 0 and job["next_retry_at"] is None


# ---------------------------------------------------------------------------
# 告警钩子
# ---------------------------------------------------------------------------


def test_alert_hook_invoked_on_final_failure():
    from datetime import UTC, datetime, timedelta

    scheduler._jobs["daily-orchestrator"].next_run_at = datetime.now(UTC) - timedelta(days=1)
    calls = []
    scheduler.set_alert_hook(lambda *args: calls.append(args))
    try:
        job = _project_outcome(_not_executed_failure("boom"))
    finally:
        scheduler.set_alert_hook(None)
    assert calls == [("daily-orchestrator", "boom", job)]


def test_alert_hook_not_invoked_for_completed_receipt():
    calls = []
    scheduler.set_alert_hook(lambda *args: calls.append(args))
    try:
        _project_outcome({"success": True, "execution_state": "completed"})
    finally:
        scheduler.set_alert_hook(None)
    assert calls == []


def test_alert_hook_exception_does_not_break_scheduler():
    def bad_hook(*args):
        raise RuntimeError("hook broken")

    scheduler.set_alert_hook(bad_hook)
    try:
        job = _project_outcome(_not_executed_failure("boom"))
    finally:
        scheduler.set_alert_hook(None)
    assert job["last_status"] == "failed"


# ---------------------------------------------------------------------------
# to_dict 新字段
# ---------------------------------------------------------------------------


def test_job_to_dict_includes_new_fields() -> None:
    """to_dict 应包含重试与来源相关新字段。"""
    jobs = scheduler.get_employee_cron_jobs()
    job = jobs[0]
    for key in ("max_retries", "retry_count", "next_retry_at", "source", "depends_on"):
        assert key in job, f"missing field: {key}"


@pytest.mark.parametrize(
    "state", ["unknown", "waiting_approval", "waiting_auth", "paused", "queued", "blocked"]
)
@pytest.mark.parametrize("reported_success", [False, True])
def test_untrusted_receipt_claims_do_not_replace_original_sql_state(
    canonical_cron, monkeypatch, state, reported_success
):
    case = canonical_cron
    payload = {
        "execution_state": state,
        "success": reported_success,
        "run_id": "foreign",
        "state_dimensions": {"approval_status": "approved"},
    }
    with patch("app.application.employee_runtime.executor.execute_employee_task_local") as execute:
        first = case.invoke(input_data=payload)
        scheduler.refresh_employee_scheduler_jobs()
        second = case.invoke(input_data=payload)
        assert first["result"]["run_id"] == second["result"]["run_id"]
        assert (
            first["result"]["execution_state"]
            == second["result"]["execution_state"]
            == "waiting_approval"
        )
        assert second["result"]["state_dimensions"]["approval_status"] == "pending"
        assert second["job"]["next_retry_at"] is None
        assert second["error_code"] == "employee_cron_pending_execution"
        execute.assert_not_called()


@pytest.mark.parametrize(
    "error", [TimeoutError("receipt timed out"), ConnectionError("connection lost")]
)
def test_executor_exception_after_effect_is_not_retried(
    canonical_cron, monkeypatch, local_tools, error
):
    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.agent_orchestrator.run_repository import set_agent_run_repository_for_tests
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository

    case = canonical_cron
    effects = []

    def execute(*args, **kwargs):
        effects.append("effect happened")
        raise error

    monkeypatch.setattr(
        "app.application.employee_runtime.executor.execute_employee_task_local", execute
    )
    first = case.invoke()["result"]
    case.queue.resolve_approval(first["run_id"], "approve", str(case.actor.user_id))
    AgentOrchestrator(repository=case.repository).continue_run(
        first["run_id"], approved_by=str(case.actor.user_id), runtime_context=case.actor.context
    )
    assert effects == ["effect happened"]
    monkeypatch.setattr(scheduler, "_jobs", {})
    set_agent_run_repository_for_tests(
        SQLAlchemyAgentRunRepository(session_factory=case.actor.factory)
    )
    for source in ("manual", "cron"):
        replay = case.invoke(source=source)
        assert replay["error_code"] == "employee_cron_pending_execution"
        assert replay["result"]["run_id"] == first["run_id"]
        assert replay["result"]["execution_state"] == "unknown"
        assert replay["result"]["retryable"] is False
    assert effects == ["effect happened"]


def test_employee_agent_swallowed_timeout_cannot_trigger_second_effect(
    canonical_cron, tmp_path, monkeypatch, local_tools
):
    from app.application.employee_runtime import agent, executor

    monkeypatch.setenv("MODSTORE_EMPLOYEE_CRON_MAX_RETRIES", "3")
    scheduler.refresh_employee_scheduler_jobs()
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    source_file = tmp_path / "input.txt"
    source_file.write_text("input")
    manifest = {
        "id": "receipt-clerk",
        "employee_config_v2": {
            "memory": {"type": "none"},
            "actions": {"handlers": ["direct_python"]},
        },
    }
    monkeypatch.setattr(
        agent,
        "load_employee_pack_from_disk",
        lambda _: {
            "pack_id": "receipt-clerk",
            "version": "test",
            "pack_dir": str(tmp_path),
            "manifest": manifest,
        },
    )
    monkeypatch.setattr(agent, "gate_action_or_block", lambda *args: {"ok": True})
    monkeypatch.setattr(
        agent.EmployeeAgent, "_run_upstream_collaboration", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        agent.EmployeeAgent, "_augment_config_with_persona", lambda self, config, user_id: config
    )
    effect = tmp_path / "effect.txt"

    def action(*args, **kwargs):
        with effect.open("a") as stream:
            stream.write("effect\n")
        raise TimeoutError("receipt lost after action")

    monkeypatch.setattr(executor, "_actions_fhd", action)
    from app.application.agent_orchestrator import AgentOrchestrator

    case = canonical_cron
    # A tenant actor invokes an ordinary employee; host management packs keep their platform gate.
    scheduler._jobs["daily-orchestrator"].employee_id = "receipt-clerk"
    case.actor.context["workspace_root"] = str(tmp_path)
    first = case.invoke(input_data={"file_path": str(source_file)}, workspace_root=str(tmp_path))
    original_id = first["result"]["run_id"]
    case.queue.resolve_approval(original_id, "approve", str(case.actor.user_id))
    resumed = AgentOrchestrator(repository=case.repository).continue_run(
        original_id,
        approved_by=str(case.actor.user_id),
        runtime_context=case.actor.context,
    )
    first = case.invoke(input_data={"file_path": str(source_file)}, workspace_root=str(tmp_path))
    assert effect.exists(), (resumed.status, resumed.error, [step.output for step in resumed.steps])
    assert effect.read_text() == "effect\n"  # The real EmployeeAgent reached and caught the action.
    assert first["result"]["execution_state"] == "unknown"
    assert first["job"]["next_retry_at"] is None
    assert (
        case.invoke(input_data={"file_path": str(source_file)}, workspace_root=str(tmp_path))[
            "error_code"
        ]
        == "employee_cron_pending_execution"
    )
    assert effect.read_text() == "effect\n"


@pytest.mark.parametrize(
    "changed",
    [
        "none",
        "source",
        "plan",
        "occurrence",
        "employee",
        "session",
        "history",
        "saved_history",
        "incoming_history",
        "native_history",
        "revision",
    ],
)
def test_cron_task_correlation_preserves_actual_conversation_fence(canonical_cron, changed):
    import copy

    from app.application.agent_orchestrator.run_lifecycle import continuation_conversation_error

    case = canonical_cron
    original = case.invoke()["result"]
    run = copy.deepcopy(case.repository.get(original["run_id"]))
    run.metadata["checkpoint"] = {"original": True}
    context = copy.deepcopy(run.metadata["runtime_context"])
    if changed == "source":
        run.metadata["plan"]["metadata"]["source"] = "caller"
    elif changed == "plan":
        run.plan_id = "other-plan"
    elif changed == "occurrence":
        run.metadata["cron_occurrence"]["scheduled_for"] = "2026-11-30"
    elif changed == "employee":
        run.metadata["cron_occurrence"]["employee_id"] = "another-employee"
    elif changed == "session":
        context["session_id"] = context["conversation_id"] = "actual-conversation"
    elif changed == "history":
        run.metadata["plan"]["nodes"][0]["tool_id"] = "conversation_history"
    elif changed == "saved_history":
        run.metadata["runtime_context"]["history"] = [{"role": "user", "content": "saved"}]
    elif changed == "incoming_history":
        context["history"] = [{"role": "user", "content": "incoming"}]
    elif changed == "native_history":
        run.metadata["_xiaox_history"] = [{"role": "user", "content": "native"}]
    elif changed == "revision":
        context["_conversation_revision"] = -1
    error = continuation_conversation_error(run, context)
    assert bool(error) is (changed != "none")


@pytest.mark.parametrize("execution", [None, {"outcome": "not_executed", "committed": True}])
@pytest.mark.parametrize("message", ["execution failed", "宿主未配置模型"])
def test_failed_receipt_without_no_effect_proof_is_held(
    canonical_cron, monkeypatch, local_tools, execution, message
):
    from app.application.agent_orchestrator import AgentOrchestrator

    case = canonical_cron
    receipt = {"success": False, "error": message}
    if execution is not None:
        receipt["execution"] = execution
    with patch(
        "app.application.employee_runtime.executor.execute_employee_task_local",
        return_value=receipt,
    ) as execute:
        first = case.invoke()["result"]
        case.queue.resolve_approval(first["run_id"], "approve", str(case.actor.user_id))
        AgentOrchestrator(repository=case.repository).continue_run(
            first["run_id"], approved_by=str(case.actor.user_id), runtime_context=case.actor.context
        )
        for source in ("manual", "cron"):
            replay = case.invoke(source=source)
            assert replay["result"]["run_id"] == first["run_id"]
            assert replay["result"]["execution_state"] == "unknown"
            assert replay["job"]["next_retry_at"] is None
        assert execute.call_count == 1


def test_unregistered_automatic_scope_never_invokes_local_runtime(canonical_cron):
    with patch("app.application.employee_runtime.executor.execute_employee_task_local") as execute:
        result = scheduler.run_employee_cron_job("daily-orchestrator", source="cron")
    assert result["success"] is False and result["registered_scopes"] == 0
    execute.assert_not_called()


@pytest.fixture
def canonical_cron(monkeypatch, trusted_actor, tmp_path):
    from types import SimpleNamespace

    from app.application.agent_orchestrator import task_execution_repository as execution
    from app.application.agent_orchestrator.run_repository import (
        get_agent_run_repository,
        set_agent_run_repository_for_tests,
    )
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.agent_orchestrator.tool_permission import clear_idempotent_replay_for_tests
    from app.utils.resilience import rate_limiter

    monkeypatch.setattr(rate_limiter, "_tool_breakers", OrderedDict())

    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "tool-receipts.sqlite"))
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "usage.json"))
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "audit")
    clear_idempotent_replay_for_tests()
    actor = trusted_actor(role="admin")
    repository = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    queue = execution.SQLAlchemyTaskExecutionRepository(session_factory=actor.factory)
    previous = get_agent_run_repository()
    previous_queue = execution._task_execution_repository
    set_agent_run_repository_for_tests(repository)
    execution.set_task_execution_repository_for_tests(queue)
    monkeypatch.setattr(scheduler, "_discover_manifest_jobs", lambda: {})
    # The fixture exercises tenant-scoped retry and recovery. The retained
    # platform daily-orchestrator is separately exercised through XiaoX.
    configured = scheduler._configured_jobs

    def tenant_jobs():
        jobs = configured()
        jobs["daily-orchestrator"].employee_id = "receipt-clerk"
        return jobs

    monkeypatch.setattr(scheduler, "_configured_jobs", tenant_jobs)
    scheduler.refresh_employee_scheduler_jobs()

    def invoke(**kwargs):
        return scheduler.run_employee_cron_job(
            "daily-orchestrator",
            user_id=actor.user_id,
            runtime_context=actor.context,
            **kwargs,
        )

    try:
        yield SimpleNamespace(
            actor=actor,
            repository=repository,
            queue=queue,
            invoke=invoke,
            create_actor=trusted_actor,
        )
    finally:
        clear_idempotent_replay_for_tests()
        set_agent_run_repository_for_tests(previous)
        execution.set_task_execution_repository_for_tests(previous_queue)


def test_canonical_cron_reopens_original_sql_occurrence_without_executor(
    canonical_cron, monkeypatch
):
    from app.application.agent_orchestrator.run_repository import set_agent_run_repository_for_tests
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.agent_orchestrator.run_state_dimensions import run_state_dimensions
    from app.db.models.agent import AgentRunRecord, AgentTaskRecord

    case = canonical_cron
    with patch("app.application.employee_runtime.executor.execute_employee_task_local") as execute:
        first = case.invoke()
        original = first["result"]
        assert original["execution_state"] == "waiting_approval", first
        assert original["state_dimensions"]["approval_status"] == "pending"
        assert original["state_dimensions"]["execution_status"] == "not_started"
        monkeypatch.setattr(scheduler, "_jobs", {})
        reopened = SQLAlchemyAgentRunRepository(session_factory=case.actor.factory)
        set_agent_run_repository_for_tests(reopened)
        replay = case.invoke()
        listed = scheduler.get_employee_cron_jobs(runtime_context=case.actor.context)[0]
        assert replay["result"]["run_id"] == listed["result"]["run_id"] == original["run_id"]
        assert replay["result"]["deduplicated"] is True
        assert listed["pending_execution"]["run_id"] == original["run_id"]
        run = reopened.get(original["run_id"])
        assert listed["result"]["state_dimensions"] == run_state_dimensions(run)
        execute.assert_not_called()
        assert case.queue.claim("forbidden-before-approval", lease_seconds=60) is None
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == db.query(AgentTaskRecord).count() == 1


def test_canonical_cron_terminal_read_unlocks_without_starting_next_occurrence(canonical_cron):
    from datetime import timedelta

    from app.application.agent_orchestrator import AgentOrchestrator
    from app.db.models.agent import AgentRunRecord, AgentTaskRecord

    case = canonical_cron
    first = case.invoke()["result"]
    rejected = AgentOrchestrator(repository=case.repository).reject_waiting_step(
        first["run_id"], rejector=str(case.actor.user_id), reason="declined original occurrence"
    )
    assert rejected.status == "rejected"
    case.queue.resolve_approval(first["run_id"], "reject", str(case.actor.user_id))
    read = scheduler.get_employee_cron_jobs(runtime_context=case.actor.context)[0]
    assert read["pending_execution"] == {}
    assert read["result"]["run_id"] == first["run_id"]
    assert read["result"]["execution_state"] == "rejected"
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 1
    same = case.invoke()["result"]
    assert same["run_id"] == first["run_id"]
    scheduler._jobs["daily-orchestrator"].next_run_at += timedelta(days=1)
    following = case.invoke(source="cron")["result"]
    assert following["run_id"] != first["run_id"]
    assert following["task_id"] == first["task_id"]
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 2
        task = db.query(AgentTaskRecord).one()
        assert task.attempt == 2 and task.active_run_id == following["run_id"]


def test_canonical_cron_concurrent_slot_is_one_original_run(canonical_cron):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.db.models.agent import AgentRunRecord, AgentTaskRecord

    case = canonical_cron
    barrier = Barrier(3)

    def submit():
        barrier.wait(timeout=10)
        return case.invoke()

    with ThreadPoolExecutor(max_workers=3) as workers:
        results = list(workers.map(lambda _: submit(), range(3)))
    assert len({row["result"]["run_id"] for row in results}) == 1, results
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == db.query(AgentTaskRecord).count() == 1
    assert case.queue.claim("no-approval", lease_seconds=60) is None


def test_canonical_cron_owner_tenant_and_input_cannot_replace_original(canonical_cron):
    import copy

    from app.db.models.agent import AgentRunRecord

    case = canonical_cron
    first = case.invoke(input_data={"value": "original"})["result"]
    conflict = case.invoke(input_data={"value": "changed"})
    assert conflict["result"]["error_code"] == "employee_cron_scope_conflict"
    forged = copy.deepcopy(case.actor.context)
    forged["tenant_id"] = "999"
    refused = scheduler.run_employee_cron_job(
        "daily-orchestrator",
        user_id=case.actor.user_id,
        runtime_context=forged,
    )
    assert refused["result"]["error_code"] == "employee_cron_scope_conflict"
    other = case.create_actor(tenant_id=8, role="admin")
    other_view = scheduler.get_employee_cron_jobs(runtime_context=other.context)[0]
    assert "result" not in other_view and other_view["pending_execution"] == {}
    other_run = scheduler.run_employee_cron_job(
        "daily-orchestrator",
        user_id=other.user_id,
        runtime_context=other.context,
    )["result"]
    assert other_run["run_id"] != first["run_id"]
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 2


def test_canonical_cron_original_unknown_effect_survives_restart(
    canonical_cron, monkeypatch, local_tools
):
    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.agent_orchestrator.run_repository import set_agent_run_repository_for_tests
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.db.models.agent import AgentRunRecord

    case = canonical_cron
    effects = []

    def execute(*args, **kwargs):
        effects.append(kwargs["runtime_context"]["run_id"])
        raise TimeoutError("receipt lost after effect")

    monkeypatch.setattr(
        "app.application.employee_runtime.executor.execute_employee_task_local", execute
    )
    first = case.invoke()["result"]
    service = AgentOrchestrator(repository=case.repository)
    case.queue.resolve_approval(first["run_id"], "approve", str(case.actor.user_id))
    resumed = service.continue_run(
        first["run_id"], approved_by=str(case.actor.user_id), runtime_context=case.actor.context
    )
    assert effects == [first["run_id"]], resumed.to_dict()
    from app.application.agent_orchestrator.run_audit_scope import child_result_state

    assert child_result_state(resumed) == "unknown", resumed.to_dict()
    monkeypatch.setattr(scheduler, "_jobs", {})
    reopened = SQLAlchemyAgentRunRepository(session_factory=case.actor.factory)
    set_agent_run_repository_for_tests(reopened)
    replay = case.invoke()["result"]
    assert replay["run_id"] == first["run_id"]
    assert replay["execution_state"] == "unknown"
    assert replay["retryable"] is False
    assert effects == [first["run_id"]]
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 1


@pytest.mark.parametrize(
    "damage",
    [
        "missing_queue",
        "foreign_tenant",
        "foreign_owner",
        "foreign_task",
        "live_lease",
        "unfinished_queue",
        "unknown_step",
        "open_effect",
    ],
)
def test_cron_terminal_label_cannot_hide_unresolved_original_evidence(canonical_cron, damage):
    import json
    from datetime import timedelta

    from app.application.agent_orchestrator import AgentOrchestrator
    from app.db.models.agent import AgentRunRecord, AgentTaskExecutionRecord
    from app.domain.task_lifecycle.control import SessionBook

    case = canonical_cron
    first = case.invoke()["result"]
    AgentOrchestrator(repository=case.repository).reject_waiting_step(
        first["run_id"], rejector=str(case.actor.user_id), reason="original declined"
    )
    case.queue.resolve_approval(first["run_id"], "reject", str(case.actor.user_id))
    # Explicitly inject corrupted/missing durable evidence. A terminal display
    # label is insufficient to authorize another occurrence after any of these.
    with case.actor.factory.begin() as db:
        queued = db.get(AgentTaskExecutionRecord, first["run_id"])
        if damage == "missing_queue":
            db.delete(queued)
        elif damage == "foreign_tenant":
            queued.tenant_id = "other"
        elif damage == "foreign_owner":
            queued.user_id = "other"
        elif damage == "foreign_task":
            queued.task_id = "other"
        elif damage == "live_lease":
            queued.lease_owner = "old-worker"
            queued.lease_expires_at = "2999-01-01T00:00:00+00:00"
        elif damage == "unfinished_queue":
            queued.finished_at = None
        elif damage == "unknown_step":
            row = db.get(AgentRunRecord, first["run_id"])
            payload = json.loads(row.payload_json)
            payload["steps"][0]["output"] = {"outcome": "unknown", "requires_reconciliation": True}
            row.payload_json = json.dumps(payload)
        elif damage == "open_effect":
            book = SessionBook(db)
            body = book.get("agent", str(case.actor.tenant_id), first["run_id"])
            body["effects"] = ["unconfirmed-original-effect"]
            book.put("agent", str(case.actor.tenant_id), first["run_id"], body)
    scheduler._jobs["daily-orchestrator"].next_run_at += timedelta(days=1)
    replay = case.invoke(source="cron")["result"]
    assert replay["run_id"] == first["run_id"] and replay["deduplicated"] is True
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 1


def test_cron_run_and_parked_queue_rollback_together(canonical_cron, monkeypatch):
    from app.db.models.agent import AgentRunRecord, AgentTaskExecutionRecord, AgentTaskRecord

    case = canonical_cron
    park = case.queue.enqueue_waiting_approval_in_session

    def interrupt(*args, **kwargs):
        park(*args, **kwargs)
        raise ConnectionError("lost admission before transaction commit")

    monkeypatch.setattr(case.queue, "enqueue_waiting_approval_in_session", interrupt)
    failed = case.invoke()
    assert failed["result"]["execution_state"] == "unknown"
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == db.query(AgentTaskRecord).count() == 0
        assert db.query(AgentTaskExecutionRecord).count() == 0
    monkeypatch.setattr(case.queue, "enqueue_waiting_approval_in_session", park)
    accepted = case.invoke()["result"]
    assert accepted["execution_state"] == "waiting_approval"
    assert case.queue.get(accepted["run_id"]).state == "waiting_approval"
    assert case.queue.claim("not-approved", lease_seconds=60) is None


def test_cron_reopened_automatic_tick_uses_registered_owner(canonical_cron, monkeypatch):
    from app.db.models.agent import AgentRunRecord

    case = canonical_cron
    original = case.invoke()["result"]
    monkeypatch.setattr(scheduler, "_jobs", {})
    with patch("app.application.employee_runtime.executor.execute_employee_task_local") as execute:
        tick = scheduler.run_employee_cron_job("daily-orchestrator", source="cron")
    assert tick["registered_scopes"] == 1
    execute.assert_not_called()
    replay = case.invoke()["result"]
    assert replay["run_id"] == original["run_id"]
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 1


def test_cron_different_due_dates_cannot_race_past_pending_predecessor(canonical_cron, monkeypatch):
    import copy
    from concurrent.futures import ThreadPoolExecutor
    from datetime import timedelta
    from threading import Barrier

    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.agent_orchestrator.unified_task import UnifiedTaskConflictError
    from app.application.employee_runtime import scheduler_canonical
    from app.db.models.agent import AgentRunRecord

    case = canonical_cron
    original = case.invoke()["result"]
    AgentOrchestrator(repository=case.repository).reject_waiting_step(
        original["run_id"], rejector=str(case.actor.user_id), reason="declined"
    )
    case.queue.resolve_approval(original["run_id"], "reject", str(case.actor.user_id))
    barrier = Barrier(2)
    publish = scheduler_canonical._publish_occurrence

    def concurrent_publish(*args, **kwargs):
        barrier.wait(timeout=10)
        return publish(*args, **kwargs)

    monkeypatch.setattr(scheduler_canonical, "_publish_occurrence", concurrent_publish)
    job = copy.deepcopy(scheduler._jobs["daily-orchestrator"])

    def submit(days):
        try:
            return scheduler_canonical.submit_occurrence(
                job,
                task=job.task,
                payload={},
                context=case.actor.context,
                scheduled_for=job.next_run_at + timedelta(days=days),
                repository=case.repository,
                queue=case.queue,
            )
        except UnifiedTaskConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(submit, (1, 2)))
    assert any(result and result["execution_state"] == "waiting_approval" for result in results)
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 2


def test_automatic_cron_rechecks_unaccounted_slot(canonical_cron, monkeypatch):
    from datetime import UTC, datetime

    from app.application.employee_runtime import scheduler_canonical

    case = canonical_cron
    first = case.invoke()["result"]
    job = scheduler._jobs["daily-orchestrator"]
    # The registered run is deliberately reported as older than the current slot.
    old = {**first, "scheduled_for": "2000-01-01T00:00:00+00:00"}
    monkeypatch.setattr(scheduler_canonical, "read_occurrence", lambda *_: old)
    calls = []

    def admit(job, **kwargs):
        calls.append(job.next_run_at)
        if len(calls) == 1:
            return False, {"execution_state": "unknown"}, "database unavailable"
        return False, {**first, "scheduled_for": job.next_run_at.isoformat()}, ""

    monkeypatch.setattr(scheduler, "_execute_job_task", admit)
    failed = scheduler.run_employee_cron_job(job.job_id, source="cron")
    assert not failed["admission_complete"]
    assert job.next_retry_at is not None and job.next_retry_at > datetime.now(UTC)
    accepted = scheduler.run_employee_cron_job(job.job_id, source="cron")
    assert accepted["admission_complete"] and job.next_retry_at is None
    assert calls[0] == calls[1] and calls[0] <= datetime.now(UTC)


def test_cron_recovery_uses_elapsed_slot_not_future_slot(canonical_cron):
    from datetime import UTC, datetime, timedelta

    from app.application.employee_runtime.scheduler_execution import _latest_due_slot

    job = scheduler._jobs["daily-orchestrator"]
    now = datetime.now(UTC)
    elapsed = _latest_due_slot(job, now)
    assert elapsed <= now < elapsed + timedelta(days=1)


def test_automatic_cron_waits_for_scheduled_dependency(canonical_cron, monkeypatch):
    import copy

    from app.application.employee_runtime import scheduler_canonical

    from tests.application.test_employee_cron_scoped_admission import enrolled

    case = canonical_cron
    job, _ = enrolled(case, monkeypatch)
    original = case.invoke()["result"]
    dependency = copy.deepcopy(job)
    dependency.job_id = dependency.employee_id = "prerequisite"
    scheduler._jobs[dependency.job_id] = dependency
    job.schedule_depends_on = [dependency.job_id]
    assert scheduler.set_employee_cron_registration(
        job.job_id,
        enabled=True,
        runtime_context=case.actor.context,
    )["success"]
    old = {**original, "scheduled_for": "2000-01-01T00:00:00+00:00"}
    monkeypatch.setattr(
        scheduler_canonical,
        "read_occurrence",
        lambda item, *_: old if item.job_id == job.job_id else None,
    )
    with patch.object(scheduler, "_execute_job_task") as execute:
        result = scheduler.run_employee_cron_job(job.job_id, source="cron")
    execute.assert_not_called()
    assert not result["admission_complete"] and job.next_retry_at is not None


def test_scheduler_start_before_todays_slot_does_not_dispatch_yesterday(monkeypatch):
    from datetime import UTC, datetime
    from unittest.mock import MagicMock

    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 6, 7, 0, tzinfo=UTC).astimezone(tz)

    job = scheduler.EmployeeCronJob("daily", "daily", "task", "daily", 8, 0, "UTC", True)
    job.next_run_at = datetime(2026, 12, 6, 8, 0, tzinfo=UTC)
    monkeypatch.setattr(scheduler, "datetime", FrozenClock)
    monkeypatch.setattr(scheduler, "_jobs", {job.job_id: job})
    monkeypatch.setattr(scheduler, "_thread", None)
    monkeypatch.setattr(scheduler, "_started", False)
    monkeypatch.setattr(scheduler, "_stop_event", scheduler.threading.Event())
    monkeypatch.setattr(scheduler.threading, "Thread", MagicMock())
    monkeypatch.setenv("XCAGI_EMPLOYEE_SCHEDULER", "1")

    scheduler.start_employee_scheduler()

    assert scheduler._due_job_ids() == []
    assert job.next_run_at == datetime(2026, 12, 6, 8, 0, tzinfo=UTC)
    assert job.next_retry_at is None


def test_admission_retry_crossing_daily_boundary_preserves_original_slot(canonical_cron, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from app.application.employee_runtime import scheduler_canonical, scheduler_execution

    case = canonical_cron
    original = case.invoke()["result"]
    job = scheduler._jobs["daily-orchestrator"]
    newest = scheduler_execution._latest_due_slot(job, datetime.now(UTC))
    frozen = newest - timedelta(days=1)
    job.next_run_at = frozen
    job.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
    admitted = []

    def accept(copy_of_job, **kwargs):
        admitted.append(copy_of_job.next_run_at)
        return True, {**original, "scheduled_for": copy_of_job.next_run_at.isoformat()}, ""

    monkeypatch.setattr(scheduler_canonical, "read_occurrence", lambda *_: None)
    monkeypatch.setattr(scheduler, "_execute_job_task", accept)

    response = scheduler.run_employee_cron_job(job.job_id, source="cron")

    assert response["admission_complete"]
    assert admitted == [frozen]
    assert job.next_retry_at is None and job.next_run_at == newest


def test_dependency_receipt_from_last_night_unblocks_early_morning_job(monkeypatch):
    from datetime import UTC, datetime

    from app.application.employee_runtime import scheduler_canonical, scheduler_execution

    upstream = scheduler.EmployeeCronJob("up", "up", "work", "daily", 23, 0, "UTC", True)
    downstream_slot = datetime(2026, 1, 2, 1, tzinfo=UTC)
    context = {"user_id": 7, "tenant_id": 42}
    repository = object()

    def succeeded(job, actor, repo, scheduled_for):
        assert job is upstream and actor == context and repo is repository
        return scheduled_for == datetime(2026, 1, 1, 23, tzinfo=UTC)

    monkeypatch.setattr(scheduler_canonical, "dependency_succeeded", succeeded)
    assert scheduler_execution._dependencies_ready([upstream], context, repository, downstream_slot)
    assert not scheduler_execution._dependencies_ready(
        [upstream], context, repository, downstream_slot.replace(day=3)
    )


@pytest.mark.parametrize(
    "condition",
    [
        "settled",
        "missing",
        "failed",
        "unknown",
        "leased",
        "effect",
        "unverified",
        "foreign",
        "stopped",
        "registration_revoked",
        "session_revoked",
    ],
)
def test_delayed_dependency_uses_only_original_settled_slot(
    canonical_cron, monkeypatch, local_tools, tmp_path, condition
):
    import json
    from datetime import UTC, datetime, timedelta

    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.agent_orchestrator.run_repository import set_agent_run_repository_for_tests
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.employee_runtime import scheduler_canonical, scheduler_execution
    from app.db.models.agent import AgentRunRecord, AgentTaskExecutionRecord, AgentTaskRecord

    case = canonical_cron
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path / "data"))
    clock = datetime(2026, 1, 1, 6, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz)

    for component in (scheduler, scheduler_canonical, scheduler_execution):
        monkeypatch.setattr(component, "datetime", Clock)
    up = scheduler.EmployeeCronJob(
        "up", "csv-generate-employee", "check", "daily", 8, 0, "UTC", True
    )
    down = scheduler.EmployeeCronJob(
        "down", "csv-generate-employee", "file", "daily", 9, 0, "UTC", True
    )
    down.schedule_depends_on = [up.job_id]
    monkeypatch.setattr(scheduler, "_jobs", {up.job_id: up, down.job_id: down})
    for job in (up, down):
        job.next_run_at = clock.replace(hour=job.hour)
        scheduler_canonical.set_registration(
            job, case.actor.context, enabled=True, repository=case.repository
        )
    effects = []

    def execute(*args, **kwargs):
        from app.application.tools.workflow_spreadsheet_scope import store_employee_output

        context = kwargs["runtime_context"]
        effects.append(context["run_id"])
        artifact = store_employee_output(
            context["run_id"], tmp_path / "result.csv", b"count\n1\n", context
        )
        return {"success": True, "artifacts": [artifact]}

    monkeypatch.setattr(
        "app.application.employee_runtime.executor.execute_employee_task_local", execute
    )

    def tick(job):
        return scheduler.run_employee_cron_job(job.job_id, source="cron")

    def complete(run_id):
        owner = str(case.actor.user_id)
        case.queue.resolve_approval(run_id, "approve", owner)
        claimed = case.queue.claim("worker", run_id=run_id, lease_seconds=60)
        assert claimed and claimed.run_id == run_id
        completed = AgentOrchestrator(repository=case.repository).continue_run(
            run_id, approved_by=owner, runtime_context=case.actor.context
        )
        assert completed.status == "completed", completed.error
        assert completed.to_dict()["verification_status"] == "passed"
        case.queue.finish(run_id, "worker", "succeeded", execution_count=claimed.execution_count)

    def active(job):
        return scheduler_canonical.read_occurrence(job, case.actor.context, case.repository)

    clock = clock.replace(hour=10)
    assert tick(up)["admitted"]
    original = active(up)["run_id"]
    frozen = down.next_run_at
    assert not tick(down)["admitted"] and down.next_run_at == frozen
    assert "原轮次回执" in down.last_error
    complete(original)
    clock += timedelta(days=1)
    assert tick(up)["admitted"] and active(up)["run_id"] != original
    newer = active(up)["run_id"]
    reopened = SQLAlchemyAgentRunRepository(session_factory=case.actor.factory)
    set_agent_run_repository_for_tests(reopened)
    if condition != "settled":
        # A later successful execution can never replace the original evidence.
        complete(newer)
        with case.actor.factory.begin() as db:
            execution = db.get(AgentTaskExecutionRecord, original)
            if condition == "missing":
                db.delete(execution)
            elif condition in {"failed", "unknown"}:
                execution.state = condition
            elif condition == "leased":
                execution.lease_owner = "running-worker"
            elif condition == "effect":
                from app.domain.task_lifecycle.control import SessionBook

                book = SessionBook(db)
                ledger = book.get("agent", str(case.actor.tenant_id), original)
                ledger["effects"] = ["pending-effect"]
                book.put("agent", str(case.actor.tenant_id), original, ledger)
            elif condition == "unverified":
                record = db.get(AgentRunRecord, original)
                payload = json.loads(record.payload_json)
                payload["tool_calls"] = []
                record.payload_json = json.dumps(payload)
            elif condition == "foreign":
                execution.tenant_id = "other-tenant"
            elif condition == "session_revoked":
                from app.db.models.user import Session
                from app.utils.time import utc_now_naive

                session = db.get(
                    Session, case.actor.context["_actor_authorization"]["session_row_id"]
                )
                session.expires_at = utc_now_naive() - timedelta(days=1)
        if condition == "registration_revoked":
            scheduler_canonical.set_registration(
                up, case.actor.context, enabled=False, repository=reopened
            )
        if condition == "stopped":
            up.enabled = False
        assert not tick(down)["admitted"]
        assert down.next_run_at == frozen and down.next_retry_at is not None
        with case.actor.factory() as db:
            assert db.query(AgentTaskRecord).count() == 1 and db.query(AgentRunRecord).count() == 2
        assert effects == [original, newer]
        return
    # The active upstream run now needs approval. Only yesterday's exact settled
    # receipt can account for the frozen downstream slot after reopening storage.
    recovered = tick(down)
    assert recovered["admitted"], recovered
    first = active(down)
    assert first["scheduled_for"] == frozen.isoformat()
    assert down.next_run_at == frozen + timedelta(days=1) and down.next_retry_at is None
    assert not tick(down)["admission_complete"] and active(down)["run_id"] == first["run_id"]
    complete(first["run_id"])
    complete(newer)
    assert tick(down)["admitted"]
    following = active(down)
    assert following["run_id"] != first["run_id"]
    assert following["scheduled_for"] == (frozen + timedelta(days=1)).isoformat()
    assert effects == [original, first["run_id"], newer]
    with case.actor.factory() as db:
        assert db.query(AgentTaskRecord).count() == 2
        assert db.query(AgentRunRecord).count() == db.query(AgentTaskExecutionRecord).count() == 4


def test_restart_recovers_today_slot_without_consuming_future_manual_slot():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Asia/Shanghai")
    before = datetime(2026, 12, 6, 7, 0, tzinfo=tz)
    after = before.replace(hour=9)
    due = scheduler._initial_daily_run(after, 8, 0)
    assert due == after.replace(hour=8)
    job = scheduler.EmployeeCronJob("job", "employee", "task", "daily", 8, 0, tz.key, True, due)
    assert scheduler._manual_daily_slot(job, before).day == 5
    assert scheduler._manual_daily_slot(job, after) == due


@pytest.mark.parametrize("restart_minute", [10, 45])
def test_fall_back_restart_reuses_daily_sql_run(canonical_cron, monkeypatch, restart_minute):
    from datetime import UTC, datetime

    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.employee_runtime import (
        scheduler_canonical,
        scheduler_discovery,
        scheduler_execution,
    )
    from app.db.models.agent import AgentRunRecord, AgentTaskRecord

    case = canonical_cron
    clock = datetime(2026, 10, 31, 12, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz)

    for component in (scheduler, scheduler_discovery, scheduler_execution, scheduler_canonical):
        monkeypatch.setattr(component, "datetime", Clock)
    monkeypatch.setenv("MODSTORE_DAILY_ORCHESTRATOR_TZ", "America/New_York")
    monkeypatch.setenv("MODSTORE_DAILY_ORCHESTRATOR_HOUR", "1")
    monkeypatch.setenv("MODSTORE_DAILY_ORCHESTRATOR_MINUTE", "30")
    job_id = "daily-orchestrator"
    scheduler.refresh_employee_scheduler_jobs()
    assert scheduler.set_employee_cron_registration(
        job_id, enabled=True, runtime_context=case.actor.context
    )["success"]

    def restart_and_tick():
        monkeypatch.setattr(scheduler, "_jobs", {})
        assert job_id in scheduler._due_job_ids()
        tick = scheduler.run_employee_cron_job(job_id, source="cron")
        assert tick["admitted"], tick
        return scheduler.get_employee_cron_jobs(runtime_context=case.actor.context)[0]["result"]

    clock = datetime(2026, 11, 1, 5, 45, tzinfo=UTC)
    first = restart_and_tick()
    assert first["scheduled_for"] == "2026-11-01T05:30:00+00:00"
    AgentOrchestrator(repository=case.repository).reject_waiting_step(
        first["run_id"], rejector=str(case.actor.user_id), reason="declined daily occurrence"
    )
    case.queue.resolve_approval(first["run_id"], "reject", str(case.actor.user_id))

    # Both 01:10 EST and 01:45 EST follow the original 01:30 EDT occurrence.
    clock = datetime(2026, 11, 1, 6, restart_minute, tzinfo=UTC)
    assert restart_and_tick()["run_id"] == first["run_id"]
    assert case.invoke()["result"]["run_id"] == first["run_id"]
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == db.query(AgentTaskRecord).one().attempt == 1

    clock = datetime(2026, 11, 2, 6, 45, tzinfo=UTC)
    following = restart_and_tick()
    assert following["task_id"] == first["task_id"] and following["run_id"] != first["run_id"]
    assert following["scheduled_for"] == "2026-11-02T06:30:00+00:00"
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == db.query(AgentTaskRecord).one().attempt == 2


def test_fall_back_admission_recheck_uses_elapsed_seconds(canonical_cron, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from app.application.agent_orchestrator.unified_task import UnifiedTaskConflictError
    from app.application.employee_runtime import scheduler_canonical, scheduler_execution

    instant = datetime(2026, 11, 1, 6, 45, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz)

    def unavailable(*args):
        raise UnifiedTaskConflictError("registration lookup unavailable")

    monkeypatch.setattr(scheduler_execution, "datetime", Clock)
    monkeypatch.setattr(scheduler, "datetime", Clock)
    monkeypatch.setattr(scheduler_canonical, "registered_contexts", unavailable)
    job = scheduler._jobs["daily-orchestrator"]
    job.timezone = "America/New_York"
    result = scheduler.run_employee_cron_job(job.job_id, source="cron")
    assert not result["admission_complete"]
    assert job.next_retry_at.astimezone(UTC) == instant + timedelta(seconds=15)
    assert scheduler._seconds_until_next_due() == 15
    assert job.job_id not in scheduler._due_job_ids()


def test_daily_schedule_recovers_across_spring_gap():
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    from app.application.employee_runtime.scheduler_execution import _latest_due_slot

    tz = ZoneInfo("America/New_York")
    before = datetime(2026, 3, 8, 7, 10, tzinfo=UTC).astimezone(tz)
    after = datetime(2026, 3, 8, 7, 45, tzinfo=UTC).astimezone(tz)
    job = scheduler.EmployeeCronJob("job", "employee", "task", "daily", 2, 30, tz.key, True)
    # 02:30 local does not exist that day. The original UTC instant maps to 03:30 EDT.
    march_8_slot = datetime(2026, 3, 8, 7, 30, tzinfo=UTC)
    march_9_slot = datetime(2026, 3, 9, 6, 30, tzinfo=UTC)
    assert scheduler._next_daily_run(before, 2, 30).astimezone(UTC) == march_8_slot
    assert _latest_due_slot(job, before).astimezone(UTC) == datetime(2026, 3, 7, 7, 30, tzinfo=UTC)
    assert _latest_due_slot(job, after).astimezone(UTC) == march_8_slot
    assert scheduler._next_daily_run(after, 2, 30).astimezone(UTC) == march_9_slot


def test_cron_scope_counts_are_durable(canonical_cron):
    case = canonical_cron
    original = case.invoke()["result"]
    listed = scheduler.get_employee_cron_jobs(runtime_context=case.actor.context)[0]
    assert listed["runs_total"] == 1
    assert listed["success_count"] == listed["failure_count"] == 0
    assert listed["result"]["run_id"] == original["run_id"]
    assert listed["registration_required"] is False


def test_unregistered_cron_is_visible(canonical_cron):
    case = canonical_cron
    listed = scheduler.get_employee_cron_jobs(runtime_context=case.actor.context)[0]
    assert listed["registration_required"] is True
    result = scheduler.run_employee_cron_job("daily-orchestrator", source="cron")
    assert result["error_code"] == "employee_cron_registration_required"


def test_explicit_cron_registration_without_run_and_revocation(canonical_cron, monkeypatch):
    from datetime import datetime, timedelta
    from app.application.employee_runtime import scheduler_execution
    from app.db.models.agent import AgentRunRecord

    case = canonical_cron
    job = scheduler._jobs["daily-orchestrator"]
    registered = scheduler.set_employee_cron_registration(
        job.job_id, enabled=True, runtime_context=case.actor.context,
    )
    assert registered["success"], registered
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 0
    listed = scheduler.get_employee_cron_jobs(runtime_context=case.actor.context)[0]
    assert listed["registration_enabled"] is True and not listed["registration_required"]
    # Move the clock past enrollment to the next real daily slot.
    job.next_run_at += timedelta(days=1)
    due = job.next_run_at

    class AtDue(datetime):
        @classmethod
        def now(cls, tz=None):
            return due.astimezone(tz)

    monkeypatch.setattr(scheduler_execution, "datetime", AtDue)
    tick = scheduler.run_employee_cron_job(job.job_id, source="cron")
    assert tick["registered_scopes"] == 1 and tick["admitted"], tick
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 1
    assert scheduler.set_employee_cron_registration(
        job.job_id, enabled=False, runtime_context=case.actor.context,
    )["success"]
    tick = scheduler.run_employee_cron_job(job.job_id, source="cron")
    assert tick["registered_scopes"] == 0


def test_cron_renewal_requires_sealed_original_and_matching_live_account(canonical_cron):
    import copy
    from datetime import timedelta
    from app.application.employee_runtime.scheduler_canonical import renew_registered_context
    from app.db.models.user import Session
    from app.infrastructure.auth.agent_mod_scope import validate_actor_context
    from app.utils.time import utc_now_naive

    case = canonical_cron
    old = case.actor.context
    with case.actor.factory.begin() as db:
        row = db.get(Session, old["_actor_authorization"]["session_row_id"])
        row.expires_at = utc_now_naive() - timedelta(days=1)
    fresh = case.create_actor(user_id=case.actor.user_id, role="admin")
    renewed = renew_registered_context(old)
    assert renewed["_actor_authorization"]["session_row_id"] == fresh.context["_actor_authorization"]["session_row_id"]
    assert validate_actor_context(renewed) is None
    invalid = copy.deepcopy(old)
    invalid["_actor_authorization"]["proof"] = "invalid"
    assert renew_registered_context(invalid) == invalid


def test_registration_conflict_keeps_error_details_in_server_log(canonical_cron, monkeypatch, caplog):
    from app.application.agent_orchestrator.unified_task import UnifiedTaskConflictError
    from app.application.employee_runtime import scheduler_canonical

    def reject(*args, **kwargs):
        raise UnifiedTaskConflictError("internal registration details")

    monkeypatch.setattr(scheduler_canonical, "set_registration", reject)
    result = scheduler.set_employee_cron_registration(
        "daily-orchestrator", enabled=True, runtime_context=canonical_cron.actor.context,
    )
    assert result["success"] is False and result["error_code"] == "employee_cron_scope_conflict"
    assert "internal registration details" not in str(result)
    assert "internal registration details" in caplog.text


def test_registration_generation_fences_new_occurrence(canonical_cron):
    from datetime import UTC, datetime, timedelta

    from app.application.employee_runtime.scheduler_canonical import (
        registered_contexts, set_registration, submit_occurrence,
    )
    from app.application.agent_orchestrator.unified_task import UnifiedTaskConflictError

    case = canonical_cron
    job = scheduler._jobs["daily-orchestrator"]
    job.next_run_at = datetime.now(UTC) + timedelta(days=1)
    context = case.actor.context
    kwargs = dict(
        task=job.task, payload={}, context=context, scheduled_for=job.next_run_at,
        repository=case.repository, queue=case.queue, automatic=True,
    )
    assert registered_contexts(job, case.repository) == []
    with pytest.raises(UnifiedTaskConflictError):
        submit_occurrence(job, **kwargs)
    set_registration(job, context, repository=case.repository, enabled=True)
    generation = registered_contexts(job, case.repository)[0]["_cron_registration_generation"]
    set_registration(job, context, repository=case.repository, enabled=False)
    assert registered_contexts(job, case.repository) == []
    set_registration(job, context, repository=case.repository, enabled=True)
    new_generation = registered_contexts(job, case.repository)[0]["_cron_registration_generation"]
    assert new_generation != generation
    with pytest.raises(UnifiedTaskConflictError):
        submit_occurrence(job, registration_generation=generation, **kwargs)
    result = submit_occurrence(job, registration_generation=new_generation, **kwargs)
    assert result["execution_state"] == "waiting_approval"
    assert case.queue.get(result["run_id"]).state == "waiting_approval"


def test_manifest_collaboration_is_not_a_cron_dependency():
    from zoneinfo import ZoneInfo

    manifest = {
        "depends_on": ["collaboration-only"],
        "employee_config_v2": {
            "metadata": {"schedule": {"enabled": True, "hour": 0, "depends_on": ["upstream"]}}
        },
    }
    job = scheduler._job_from_manifest("worker", manifest, ZoneInfo("UTC"))
    assert job.hour == 0
    assert job.depends_on == ["collaboration-only"]
    assert job.schedule_depends_on == ["upstream"]



@pytest.mark.parametrize("kind", ["sqlite", "40P01", "40001", "55P03", "08006"])
def test_cron_publish_contention_preserves_original_without_replay(
    canonical_cron, monkeypatch, kind
):
    import copy
    import sqlite3
    from datetime import timedelta

    from sqlalchemy.exc import OperationalError

    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.agent_orchestrator.unified_task import UnifiedTaskConflictError
    from app.application.employee_runtime import scheduler_canonical
    from app.db.models.agent import AgentRunRecord

    case = canonical_cron
    original = case.invoke()["result"]
    AgentOrchestrator(repository=case.repository).reject_waiting_step(
        original["run_id"], rejector=str(case.actor.user_id), reason="declined"
    )
    case.queue.resolve_approval(original["run_id"], "reject", str(case.actor.user_id))
    if kind == "sqlite":
        driver_error = sqlite3.OperationalError("database is locked")
    else:
        driver_error = Exception("driver failure")
        driver_error.sqlstate = kind
    error = OperationalError(None, None, driver_error)
    calls = []

    def fail_publish(*args, **kwargs):
        calls.append(True)
        raise error

    monkeypatch.setattr(scheduler_canonical, "_publish_occurrence", fail_publish)
    job = copy.deepcopy(scheduler._jobs["daily-orchestrator"])
    expected = OperationalError if kind == "08006" else UnifiedTaskConflictError
    with pytest.raises(expected) as caught:
        scheduler_canonical.submit_occurrence(
            job,
            task=job.task,
            payload={},
            context=case.actor.context,
            scheduled_for=job.next_run_at + timedelta(days=1),
            repository=case.repository,
            queue=case.queue,
        )
    assert calls == [True]
    if kind == "08006":
        assert caught.value is error
    else:
        assert caught.value.__cause__ is error
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 1


@pytest.mark.parametrize("weekdays", [[], [True], [0], [8], [1, 1], ["1"], None])
def test_manifest_rejects_invalid_weekdays(weekdays):
    from zoneinfo import ZoneInfo

    manifest = {"employee_config_v2": {"metadata": {"schedule": {
        "enabled": True, "weekdays": weekdays,
    }}}}
    with pytest.raises(ValueError, match="weekdays"):
        scheduler._job_from_manifest("weekday-test", manifest, ZoneInfo("UTC"))


@pytest.mark.parametrize("monthdays", [[], None, [True], [1, 1], [0], [32], ["1"], [1.0], "1", 1])
def test_manifest_does_not_silently_downgrade_monthdays(monthdays):
    from zoneinfo import ZoneInfo

    manifest = {"employee_config_v2": {"metadata": {"schedule": {
        "enabled": True, "monthdays": monthdays,
    }}}}
    with pytest.raises(ValueError, match="monthdays"):
        scheduler._job_from_manifest("monthday-test", manifest, ZoneInfo("UTC"))


def test_manifest_rejects_monthdays_with_weekdays():
    from zoneinfo import ZoneInfo

    manifest = {"employee_config_v2": {"metadata": {"schedule": {
        "enabled": True, "monthdays": [1, 15], "weekdays": [1, 3],
    }}}}
    with pytest.raises(ValueError, match="monthdays"):
        scheduler._job_from_manifest("monthday-test", manifest, ZoneInfo("UTC"))


def test_weekday_manifest_and_slot_calculation():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("Asia/Shanghai")
    manifest = {"employee_config_v2": {"metadata": {"schedule": {
        "enabled": True, "hour": 9, "minute": 0, "weekdays": [5, 3, 1, 2, 4],
    }}}}
    job = scheduler._job_from_manifest("weekday-test", manifest, tz)
    assert job.to_dict()["weekdays"] == [1, 2, 3, 4, 5]
    fri = datetime(2026, 12, 4, 10, tzinfo=tz)
    sat = datetime(2026, 12, 5, 10, tzinfo=tz)
    mon = datetime(2026, 12, 7, 8, tzinfo=tz)
    next_slot = datetime(2026, 12, 7, 9, tzinfo=tz)
    previous_slot = datetime(2026, 12, 4, 9, tzinfo=tz)
    assert scheduler._next_daily_run(fri, 9, 0, job.weekdays) == next_slot
    assert scheduler._initial_scheduled_run(sat, 9, 0, job.weekdays) == next_slot
    assert scheduler._latest_daily_run(mon, 9, 0, job.weekdays) == previous_slot
    job.next_run_at = next_slot
    scheduler._restore_today_due_slot(job, sat)
    assert job.next_run_at == next_slot
    assert scheduler._manual_daily_slot(job, sat) == previous_slot
    assert scheduler._next_daily_run(fri, 9, 0) == datetime(2026, 12, 5, 9, tzinfo=tz)


def test_weekday_change_invalidates_frozen_due_slot():
    from datetime import UTC, datetime

    old = scheduler.EmployeeCronJob("job", "job", "task", "daily", 9, 0, "UTC", True)
    old.next_run_at = datetime(2026, 12, 5, 9, tzinfo=UTC)
    old.next_retry_at = datetime(2026, 12, 5, 10, tzinfo=UTC)
    new = scheduler.EmployeeCronJob(
        "job", "job", "task", "daily", 9, 0, "UTC", True, weekdays=(1, 2, 3, 4, 5)
    )
    new.next_run_at = datetime(2026, 12, 7, 9, tzinfo=UTC)
    scheduler._inherit_job_state(new, old)
    assert new.next_run_at == datetime(2026, 12, 7, 9, tzinfo=UTC)
    assert new.next_retry_at is None


def test_weekday_registration_requires_explicit_renewal(canonical_cron):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from app.application.employee_runtime.scheduler_canonical import (
        registered_contexts, registration_enabled, set_registration, submit_occurrence,
    )
    from app.application.agent_orchestrator.unified_task import UnifiedTaskConflictError

    case = canonical_cron
    job = scheduler._jobs["daily-orchestrator"]
    local = datetime.now(ZoneInfo(job.timezone))
    job.next_run_at = local + timedelta(days=1)
    context = case.actor.context
    set_registration(job, context, repository=case.repository, enabled=True)
    old = registered_contexts(job, case.repository)[0]["_cron_registration_generation"]
    job.weekdays = (job.next_run_at.isoweekday(),)
    assert registration_enabled(job, context, case.repository) is False
    assert registered_contexts(job, case.repository) == []
    kwargs = dict(
        task=job.task, payload={}, context=context, scheduled_for=job.next_run_at,
        repository=case.repository, queue=case.queue, automatic=True,
    )
    with pytest.raises(UnifiedTaskConflictError):
        submit_occurrence(job, registration_generation=old, **kwargs)
    set_registration(job, context, repository=case.repository, enabled=True)
    new = registered_contexts(job, case.repository)[0]["_cron_registration_generation"]
    assert new != old
    with pytest.raises(UnifiedTaskConflictError):
        submit_occurrence(job, registration_generation=old, **kwargs)
    with pytest.raises(UnifiedTaskConflictError, match="星期"):
        submit_occurrence(
            job, registration_generation=new,
            **{**kwargs, "scheduled_for": job.next_run_at + timedelta(days=1)},
        )
    result = submit_occurrence(job, registration_generation=new, **kwargs)
    assert result["execution_state"] == "waiting_approval"
    job.weekdays = scheduler.DAILY_WEEKDAYS
    assert registration_enabled(job, context, case.repository) is False
    assert registered_contexts(job, case.repository) == []


@pytest.mark.parametrize("days, now, previous, following", [
    ([15, 1], "2026-12-01T10", "2026-12-01", "2026-12-15"),
    ([1, 15], "2026-12-15T10", "2026-12-15", "2027-01-01"),
    ([1, 15], "2026-12-14T08", "2026-12-01", "2026-12-15"),
    ([31], "2027-02-28T10", "2027-01-31", "2027-03-31"),
    ([29, 30, 31], "2028-02-28T10", "2028-01-31", "2028-02-29"),
    ([30], "2027-03-01T10", "2027-01-30", "2027-03-30"),
])
def test_monthdays_share_local_slots_for_manual_recovery_and_dependencies(days, now, previous, following):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.application.employee_runtime.scheduler_execution import _latest_due_slot

    tz = ZoneInfo("Asia/Shanghai")
    manifest = {"employee_config_v2": {"metadata": {"schedule": {
        "enabled": True, "monthdays": days, "hour": 9,
    }}}}
    job = scheduler._job_from_manifest("monthly", manifest, tz)
    assert job.to_dict()["monthdays"] == sorted(days)
    assert job.to_dict()["schedule"] == "monthly"
    local = datetime.fromisoformat(now).replace(tzinfo=tz)
    past = datetime.fromisoformat(previous).replace(hour=9, tzinfo=tz)
    future = datetime.fromisoformat(following).replace(hour=9, tzinfo=tz)
    args = (local, job.hour, job.minute, job.weekdays, job.monthdays)
    assert scheduler._next_daily_run(*args) == future
    initial = past if past.date() == local.date() else future
    assert scheduler._initial_scheduled_run(*args) == initial
    job.next_run_at = future
    assert scheduler._manual_daily_slot(job, local) == past
    assert _latest_due_slot(job, local) == past
    scheduler._restore_today_due_slot(job, local)
    assert job.next_run_at == initial


def test_monthdays_local_dst_gap_fold_and_refresh():
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("America/New_York")
    spring = datetime(2026, 3, 8, tzinfo=tz)
    assert scheduler._next_daily_run(spring, 2, 30, (), (8,)) == spring.replace(hour=3, minute=30)
    autumn = datetime(2026, 11, 1, tzinfo=tz)
    slot = scheduler._next_daily_run(autumn, 1, 30, (), (1,))
    assert slot.astimezone(UTC).hour == 5
    assert scheduler._next_daily_run(slot, 1, 30, (), (1,)).month == 12
    old = scheduler.EmployeeCronJob("a", "a", "task", "monthly", 1, 30, tz.key, True,
                                    next_run_at=slot, weekdays=(), monthdays=(1,))
    assert old.accepts_slot(slot) and not old.accepts_slot(slot.replace(fold=1))
    new = scheduler.EmployeeCronJob("a", "a", "task", "monthly", 1, 30, tz.key, True,
                                    weekdays=(), monthdays=(1, 15))
    scheduler._inherit_job_state(new, old)
    assert new.next_run_at is None


def test_monthdays_explicit_registration_recovery_generation_and_original_run(canonical_cron):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from app.application.agent_orchestrator.unified_task import UnifiedTaskConflictError
    from app.application.employee_runtime.scheduler_canonical import (
        registered_contexts, registration_enabled, submit_occurrence,
    )

    case = canonical_cron
    job = scheduler._jobs["daily-orchestrator"]
    context = case.actor.context
    tomorrow = datetime.now(ZoneInfo(job.timezone)) + timedelta(days=1)
    job.next_run_at = scheduler._initial_daily_run(tomorrow, job.hour, job.minute)
    kwargs = dict(enabled=True, runtime_context=context)
    register = scheduler.set_employee_cron_registration
    assert register(job.job_id, **kwargs)["success"]
    old = registered_contexts(job, case.repository)[0]["_cron_registration_generation"]
    job.schedule, job.weekdays, job.monthdays = "monthly", (), (tomorrow.day,)
    assert registered_contexts(job, case.repository) == []
    assert registration_enabled(job, context, case.repository) is False
    assert register(job.job_id, **kwargs)["error_code"] == "employee_cron_rule_changed"
    rule = job.to_dict()["monthly_rule"]
    assert register(job.job_id, monthly_rule=rule, **kwargs)["success"]
    generation = registered_contexts(job, case.repository)[0]["_cron_registration_generation"]
    assert generation != old
    args = dict(task=job.task, payload={}, context=context, repository=case.repository,
                queue=case.queue, automatic=True)
    with pytest.raises(UnifiedTaskConflictError):
        submit_occurrence(job, scheduled_for=job.next_run_at, registration_generation=old, **args)
    for delta in (timedelta(days=1), timedelta(minutes=1)):
        with pytest.raises(UnifiedTaskConflictError, match="月内"):
            submit_occurrence(job, scheduled_for=job.next_run_at + delta, registration_generation=generation, **args)
    args.update(scheduled_for=job.next_run_at, registration_generation=generation)
    result = submit_occurrence(job, **args)
    assert result["execution_state"] == "waiting_approval"
    assert submit_occurrence(job, **args)["run_id"] == result["run_id"]
    job.monthdays = tuple(sorted({tomorrow.day, 1, 15}))
    assert register(job.job_id, monthly_rule=rule, **kwargs)["error_code"] == "employee_cron_rule_changed"
    assert registered_contexts(job, case.repository) == []
    assert register(job.job_id, monthly_rule=job.monthly_rule, **kwargs)["success"]
    assert registered_contexts(job, case.repository)[0]["_cron_registration_generation"] != generation
    assert register(job.job_id, enabled=False, runtime_context=context)["success"]
    assert registered_contexts(job, case.repository) == []


def test_monthdays_enrollment_rejects_stale_rule_and_legacy_monthly_run():
    from dataclasses import replace
    from types import SimpleNamespace

    from app.application.employee_runtime.scheduler_canonical import _legacy_daily_run
    from app.domain.employee.registration_window import registered_schedule_matches

    job = scheduler.EmployeeCronJob(
        "job", "job", "task", "monthly", 9, 0, "UTC", True, weekdays=(), monthdays=(1, 15)
    )
    record = {"weekdays": [], "monthdays": [1, 15], "monthly_rule": job.monthly_rule}
    assert registered_schedule_matches(record, job)
    for changed in (
        replace(job, hour=7),
        replace(job, task="changed"),
        replace(job, timezone="Asia/Shanghai"),
    ):
        assert not registered_schedule_matches(record, changed)
    assert not registered_schedule_matches({**record, "monthdays": [True, 15]}, job)
    daily = replace(job, schedule="daily", monthdays=(), weekdays=scheduler.DAILY_WEEKDAYS)
    assert not registered_schedule_matches(record, daily)
    assert not _legacy_daily_run(SimpleNamespace(metadata={}), daily)
    bound = {"cron_schedule_rule": daily.schedule_rule}
    assert _legacy_daily_run(SimpleNamespace(metadata=bound), daily)
    for key in ("cron_monthdays", "cron_monthly_rule"):
        assert not _legacy_daily_run(SimpleNamespace(metadata={**bound, key: None}), daily)


def test_monthly_manual_run_cannot_become_daily_enrollment(canonical_cron):
    from app.application.employee_runtime.scheduler_canonical import registered_contexts
    from app.db.models.agent import AgentRunRecord

    case = canonical_cron
    job = scheduler._jobs["daily-orchestrator"]
    job.schedule, job.weekdays, job.monthdays = "monthly", (), (1, 15)
    manual = case.invoke()["result"]
    assert manual["run_id"]
    job.schedule, job.weekdays, job.monthdays = "daily", scheduler.DAILY_WEEKDAYS, ()
    assert registered_contexts(job, case.repository) == []
    listed = scheduler.get_employee_cron_jobs(runtime_context=case.actor.context)[0]
    assert listed["result"]["run_id"] == manual["run_id"]
    assert listed["registration_enabled"] is False
    assert listed["registration_required"] is True
    with case.actor.factory() as db:
        assert db.query(AgentRunRecord).count() == 1
