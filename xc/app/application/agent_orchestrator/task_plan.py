"""Plan snapshot and approval staging for server-backed tasks."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from app.application.agent_orchestrator.run_models import AgentRun
from app.application.agent_orchestrator.task_models import AgentTask, TaskControlCommand
from app.application.workflow.workflow_types import PlanGraph, plan_to_dict


class UnifiedTaskPlanMixin:
    if TYPE_CHECKING:
        _repo: Any

        def start_run_from_plan(
            self,
            *,
            user_id: str,
            message: str,
            plan: PlanGraph,
            runtime_context: dict[str, Any] | None = None,
            auto_execute: bool = True,
            persist: bool = True,
            stage_approval: bool = False,
        ) -> AgentRun: ...

    def get_run(self, run_id: str) -> AgentRun | None:
        return cast("AgentRun | None", self._repo.get(run_id))

    def list_task_runs(self, *, user_id: str, task_id: str) -> list[AgentRun]:
        return cast("list[AgentRun]", self._repo.list_task_runs(user_id=user_id, task_id=task_id))

    def list_run_scopes(
        self, *, user_id: str, task_ids: set[str] | None = None
    ) -> dict[str, list[tuple[str, str, str]]]:
        return cast(
            "dict[str, list[tuple[str, str, str]]]",
            self._repo.list_run_scopes(user_id=user_id, task_ids=task_ids),
        )

    def recent_task_refs(
        self, *, user_id: str | None = None, tenant_id: str | None = None, limit: int = 200
    ) -> list[tuple[str, str, str]]:
        return cast(
            "list[tuple[str, str, str]]",
            self._repo.recent_task_refs(user_id=user_id, tenant_id=tenant_id, limit=limit),
        )

    def task_keys(self, *, user_id: str) -> set[tuple[str, str]]:
        return cast("set[tuple[str, str]]", self._repo.task_keys(user_id=user_id))

    def get_task(
        self,
        *,
        user_id: str,
        task_id: str,
        tenant_id: str | None = None,
    ) -> AgentTask | None:
        return cast(
            "AgentTask | None",
            self._repo.get_task(user_id=user_id, task_id=task_id, tenant_id=tenant_id),
        )

    def save_task(self, task: AgentTask) -> AgentTask:
        return cast("AgentTask", self._repo.save_task(task))

    def latest_task_control(self, run_id: str) -> TaskControlCommand | None:
        return cast("TaskControlCommand | None", self._repo.latest_task_control(run_id))

    def list_tasks(
        self,
        *,
        user_id: str,
        tenant_id: str | None = None,
        limit: int = 50,
        include_archived: bool = False,
        offset: int = 0,
    ) -> list[AgentTask]:
        return cast(
            "list[AgentTask]",
            self._repo.list_tasks(
                user_id=user_id,
                tenant_id=tenant_id,
                limit=limit,
                include_archived=include_archived,
                offset=offset,
            ),
        )

    def archive_task(
        self,
        *,
        user_id: str,
        task_id: str,
        tenant_id: str | None = None,
        expected_task: AgentTask | None = None,
    ) -> AgentTask | None:
        from app.application.agent_orchestrator.run_models import utc_now_iso

        return cast(
            "AgentTask | None",
            self._repo.archive_task(
                user_id=user_id,
                task_id=task_id,
                archived_at=utc_now_iso(),
                expected_task=expected_task,
                tenant_id=tenant_id,
            ),
        )

    def save_run(self, run: AgentRun) -> AgentRun:
        return cast("AgentRun", self._repo.save(run))

    def create_task_run(
        self, run: AgentRun, *, initial_only: bool = True, queue: Any = None
    ) -> tuple[AgentRun, bool]:
        return cast(
            "tuple[AgentRun, bool]",
            self._repo.create_task_run(run, initial_only=initial_only, queue=queue),
        )

    def start_task_from_plan(
        self,
        *,
        user_id: str,
        message: str,
        plan: PlanGraph,
        runtime_context: dict[str, Any] | None = None,
        persist: bool = True,
    ) -> AgentRun:
        """Create a durable task at a real approval checkpoint."""
        return self.start_run_from_plan(
            user_id=user_id,
            message=message,
            plan=plan,
            runtime_context=runtime_context,
            auto_execute=False,
            persist=persist,
            stage_approval=True,
        )

    @staticmethod
    def _stage_first_task_approval(
        run: AgentRun, plan: PlanGraph, runtime_context: dict[str, Any] | None
    ) -> None:
        if run.status != "queued":
            return
        step = next((item for item in run.steps if item.status == "pending"), None)
        if step is None:
            return
        from app.application.agent_orchestrator.run_repair import RunRepair

        approval_mode = str((runtime_context or {}).get("chat_approval_mode") or "").strip()
        if approval_mode in {"auto", "full"} and RunRepair.can_auto_execute(step, runtime_context):
            return
        step.status = "waiting_user"
        run.status = "waiting_user"
        run.metadata["task_model"] = {
            "version": 1,
            "execution": "agent_run",
            "approval": "required_before_first_tool",
            "evidence": "steps_tool_calls_events_artifacts",
        }
        run.metadata["provided_plan"] = plan_to_dict(plan)
        run.add_event(
            "task.approval_required",
            f"任务 {step.node_id} 等待审批",
            {
                "step_id": step.step_id,
                "node_id": step.node_id,
                "tool_id": step.tool_id,
                "action": step.action,
            },
        )


__all__ = ["UnifiedTaskPlanMixin"]
