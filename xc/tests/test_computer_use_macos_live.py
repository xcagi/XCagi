"""Launch the built-in TextEdit profile through Agent approval on a clean macOS runner."""

import os
import subprocess
import sys
import time
from unittest.mock import patch

import pytest

from app.application.agent_orchestrator import task_execution_repository
from app.application.agent_orchestrator.verification_recovery import reverify_run
from app.application.computer_use import ComputerUseService
from app.application.workflow.workflow_types import PlanGraph, WorkflowNode
from app.desktop_automation.drivers import MacDriver
from tests.fixtures.computer_use_runtime import agent_setup as agent_setup
from tests.fixtures.computer_use_runtime import trusted_actor as trusted_actor

pytestmark = pytest.mark.skipif(
    os.environ.get("XCAGI_COMPUTER_USE_MACOS_LIVE") != "1",
    reason="requires an explicitly enabled macOS session with TextEdit closed",
)


def textedit_pids():
    probe = subprocess.run(
        ["/usr/bin/pgrep", "-x", "TextEdit"], capture_output=True, text=True, timeout=10
    )
    assert probe.returncode in (0, 1), probe.stderr
    return {int(pid) for pid in probe.stdout.split()}


def test_approved_launch_starts_textedit_once_and_reads_its_process(agent_setup, monkeypatch):
    assert sys.platform == "darwin" and MacDriver().is_available()
    assert not textedit_pids(), "TextEdit must be closed before the test starts"
    agent, repository, actor = agent_setup
    queue = task_execution_repository.InMemoryTaskExecutionRepository(run_repository=repository)
    monkeypatch.setattr(task_execution_repository, "get_task_execution_repository", lambda: queue)
    monkeypatch.setenv("XCAGI_COMPUTER_USE_ENABLED", "0")
    service = ComputerUseService()
    params = {"app_id": "textedit"}
    before = service.invoke("app_status", params, actor)
    assert before["success"] and before["running"] is False, before
    plan = PlanGraph(
        plan_id="launch-textedit",
        intent="desktop_app",
        nodes=[
            WorkflowNode(
                node_id="launch",
                tool_id="desktop_automation",
                action="open_app",
                params=params,
                risk="medium",
                idempotent=False,
            )
        ],
    )
    # Count every launch while forwarding it to the unmodified system driver.
    with patch.object(
        MacDriver, "open_app", autospec=True, side_effect=MacDriver.open_app
    ) as launch:
        waiting = agent.start_run_from_plan(
            user_id=str(actor["user_id"]), message="打开文本编辑", plan=plan, runtime_context=actor
        )
        assert waiting.status == "waiting_user" and not waiting.tool_calls
        launch.assert_not_called()
        assert not textedit_pids()
        step_id = waiting.steps[0].step_id
        result = agent.continue_run(
            waiting.run_id, approved_by="reviewer", approved_step_id=step_id
        )
        assert result.steps[0].output["launch_accepted"] is True
        if result.status == "blocked":
            deadline = time.monotonic() + 15
            while True:
                verification = result.tool_calls[0].metadata["verification"]
                if verification["accepted"]:
                    break
                assert verification["code"] == "result_surface_postcondition_unmet", verification
                assert time.monotonic() < deadline, verification
                time.sleep(0.25)
                result = reverify_run(repository, waiting.run_id, runtime_context=actor)
        else:
            assert result.status == "completed", result.to_dict()
        assert result.tool_calls[0].metadata["verification"]["accepted"] is True
        pids = textedit_pids()
        assert len(pids) == 1
        after = service.invoke("app_status", params, actor)
        assert after["success"] and after["running"] is True, after
        assert after["mac_bundle_id"] == "com.apple.TextEdit"
        replay = agent.continue_run(
            waiting.run_id, approved_by="reviewer", approved_step_id=step_id
        )
        assert replay.status == result.status and replay.run_id == waiting.run_id
        launch.assert_called_once()
        assert launch.call_args.args[1] == "com.apple.TextEdit"
        assert textedit_pids() == pids
