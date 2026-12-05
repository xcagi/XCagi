"""Agent runtime with real approvals and a tenant-scoped local test identity."""

from types import SimpleNamespace

import pytest

from app.application.agent_orchestrator import AgentOrchestrator, run_repository
from app.application.agent_orchestrator.run_repository import InMemoryAgentRunRepository
from app.application.agent_orchestrator.tool_executor import AgentToolExecutor
from app.application.workflow.workflow_types import PlanGraph, WorkflowNode
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture
def agent_setup(tmp_path, monkeypatch, trusted_actor):
    actor = trusted_actor(user_id=7, tenant_id=9, role="admin", tier="admin")

    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "model_usage_ledger.json"))
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "audit")
    monkeypatch.delenv("MODEL_USAGE_WALLET_REQUIRED", raising=False)
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "idempotency.sqlite3"))
    monkeypatch.setenv("XCAGI_COMPUTER_USE_ENABLED", "1")
    monkeypatch.setenv("XCAGI_COMPUTER_USE_USER_ID", "7")
    monkeypatch.setenv("XCAGI_COMPUTER_USE_TENANT_ID", "9")
    monkeypatch.setenv("XCAGI_MCP_ENABLED", "0")
    monkeypatch.delenv("XCAGI_AGENT_TOOL_HARD_TIMEOUT_REQUIRED", raising=False)
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(
        "app.application.workflow.tool_profile.resolve_tool_execution_profile",
        lambda *_args, **_kwargs: "pro_default",
    )
    repository = InMemoryAgentRunRepository()
    monkeypatch.setattr(run_repository, "get_agent_run_repository", lambda: repository)
    # The host, approvals and in-memory test repository share this interpreter.
    executor = SimpleNamespace(execute=AgentToolExecutor().execute)
    agent = AgentOrchestrator(repository=repository, tool_executor=executor)
    return agent, repository, actor.context


def request_desktop_effect(agent, actor_context, params):
    """Submit the original physical action and return while it awaits host approval."""
    plan = PlanGraph(
        plan_id=params["request_id"],
        intent="computer_use",
        nodes=[
            WorkflowNode(
                node_id="desktop_effect",
                tool_id="desktop_automation",
                action="computer_execute",
                params=params,
                risk="high",
                idempotent=False,
            )
        ],
    )
    waiting = agent.start_run_from_plan(
        user_id=str(actor_context["user_id"]),
        message="Run approved desktop test",
        plan=plan,
        runtime_context=actor_context,
    )
    assert waiting.status == "waiting_user" and not waiting.tool_calls
    return waiting
