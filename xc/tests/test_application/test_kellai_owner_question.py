"""Original clarification, real persisted approval and isolated channel reads."""

from contextlib import nullcontext
from copy import deepcopy

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.application import kellai_binding_app_service as binding
from app.application.agent_orchestrator import (
    AgentOrchestrator,
    run_repository,
    task_execution_repository,
)
from app.application.agent_orchestrator.result_verification import (
    bind_execution_receipt,
    freeze_verification_contract,
)
from app.application.agent_orchestrator.run_models import ToolCall
from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
from app.application.agent_orchestrator.task_execution_sql_repository import (
    SQLAlchemyTaskExecutionRepository,
)
from app.application.agent_orchestrator.tool_spec import get_tool_action_spec
from app.application.tools import kellai
from app.application.workflow.clarification_node import build_clarify_node
from app.application.workflow.workflow_types import PlanGraph, WorkflowNode
from app.fastapi_routes.domains.agent import agent_routes
from tests.test_routes.test_agent_routes import _client
from tests.test_services import test_kellai_tools as channel
from tests.test_services.test_kellai_tools import (
    approved as approved,
)
from tests.test_services.test_kellai_tools import (
    authorized as authorized,
)
from tests.test_services.test_kellai_tools import (
    kellai_keyring as kellai_keyring,
)
from tests.test_services.test_kellai_tools import (
    trusted_actor as trusted_actor,
)


@pytest.mark.parametrize("authorized", [["customer.edit", "tool.kellai.send"]], indirect=True)
def test_owner_reply_uses_original_question_and_publishes_to_its_queue_once(
    authorized, monkeypatch, tmp_path, request
):
    engine = create_engine(f"sqlite:///{tmp_path / 'owner-questions.sqlite'}")
    factory = sessionmaker(bind=engine)
    repo = SQLAlchemyAgentRunRepository(session_factory=factory)
    queue = SQLAlchemyTaskExecutionRepository(session_factory=factory)
    monkeypatch.setattr(agent_routes, "get_agent_run_repository", lambda: repo)
    monkeypatch.setattr(
        "app.fastapi_routes.domains.agent.route_support.get_agent_run_repository", lambda: repo
    )
    monkeypatch.setattr(
        "app.fastapi_routes.domains.agent.route_support.get_task_execution_repository",
        lambda: queue,
    )
    monkeypatch.setattr(agent_routes, "get_task_execution_repository", lambda: queue)
    monkeypatch.setattr(agent_routes, "notify_agent_task_dispatcher", lambda: None)
    monkeypatch.setattr(task_execution_repository, "get_task_execution_repository", lambda: queue)
    owner = {
        "user_id": str(authorized.user_id),
        "tenant_id": str(authorized.tenant_id),
        "life_id": "life-fixture",
        "owner_binding_id": "bound-fixture",
        "connection_id": "connection-fixture",
        "customer_id": 7,
        "channel_type": "chatwoot",
        "contact_id": channel.PARAMS["contact_id"],
        "provider_contact_id": "37",
    }
    monkeypatch.setattr(
        binding, "owner_contact_for", lambda context: deepcopy(owner), raising=False
    )
    monkeypatch.setattr(
        binding,
        "current_owner_contact",
        lambda context, expected=None: nullcontext(deepcopy(owner)),
        raising=False,
    )
    plan = PlanGraph(
        plan_id="input",
        intent="create",
        nodes=[
            build_clarify_node(
                "请提供客户",
                ambient={
                    "target_node_id": "create",
                    "clarification": {
                        "reason": "missing_required",
                        "missing_fields": ["unit_name"],
                    },
                },
            ),
            WorkflowNode(node_id="create", tool_id="customers", action="create", params={}),
        ],
    )
    run = AgentOrchestrator(repository=repo).start_run_from_plan(
        user_id=str(authorized.user_id),
        message="新增客户",
        plan=plan,
        runtime_context=authorized.context,
    )
    client = _client(
        str(authorized.user_id),
        tenant_id=str(authorized.tenant_id),
        actor=authorized,
    )
    client._transport.raise_server_exceptions = True
    url = f"/api/agent/runs/{run.run_id}/clarification"
    ask = {"step_id": run.steps[0].step_id, "prepare_kellai_question": True}
    response = client.post(url, json=ask)
    assert response.status_code == 200, response.text
    proposal = response.json()
    assert (proposal["tool_id"], proposal["action"]) == ("kellai", "send")
    assert proposal["params"]["content"].startswith("请提供客户\n提问编号 ")
    monkeypatch.setattr(channel, "PARAMS", proposal["params"])
    _, sent, step, context = request.getfixturevalue("approved")
    repo.save(sent)
    monkeypatch.setattr(run_repository, "get_agent_run_repository", lambda: repo)
    calls = []
    channel._mock_transport(monkeypatch, channel._provider(sent, context, "delivered", calls))
    output = kellai.execute_kellai("send", step.params, context)
    assert output["request_id"] == kellai.delivery_request_id(sent.run_id, step.step_id), output
    call = ToolCall(
        step_id=step.step_id,
        node_id=step.node_id,
        tool_id=step.tool_id,
        action=step.action,
        params=deepcopy(step.params),
        output=output,
    )
    freeze_verification_contract(sent, step, call, get_tool_action_spec("kellai", "send"), context)
    bind_execution_receipt(call)
    sent.tool_calls = [call]
    repo.save(sent)
    request_id = output["request_id"]
    receipt = {
        **kellai.delivery_origin(sent),
        "source": "chatwoot_api",
        "direction": "inbound",
        "request_id": request_id,
        "channel_type": "chatwoot",
        "provider_message_id": "532",
        "reply_to_provider_message_id": "provider-1",
        "contact_id": owner["contact_id"],
        "provider_contact_id": "37",
        "content": "客户甲",
    }
    monkeypatch.setattr(binding, "read_owner_reply", lambda *_: deepcopy(receipt), raising=False)
    source = {"send_run_id": sent.run_id, "send_step_id": step.step_id, "provider_message_id": 532}
    answer = {"step_id": ask["step_id"], "kellai_reply": source}
    snapshot = repo.get(run.run_id).to_dict()
    writes = sum(body is not None for _, body in calls)
    assert writes == 1
    for key, value in [
        ("provider_contact_id", "38"),
        ("reply_to_provider_message_id", "old"),
        ("approval_id", "old"),
        ("task_id", "other"),
        ("direction", "outbound"),
        ("contact_id", "other"),
        ("request_id", "other"),
        ("provider_message_id", "533"),
    ]:
        with monkeypatch.context() as mutation:
            mutation.setitem(receipt, key, value)
            assert client.post(url, json=answer).status_code == 400
            assert repo.get(run.run_id).to_dict() == snapshot
    assert (
        client.post(url, json={**answer, "parameters": {"unit_name": "forged"}}).status_code == 400
    )
    with monkeypatch.context() as mutation:
        mutation.setitem(owner, "owner_binding_id", "new-binding")
        assert client.post(url, json=answer).status_code == 400
    with monkeypatch.context() as mutation:

        def revoked(*args):
            raise binding.KellaiAuthorizationError("revoked")

        mutation.setattr(binding, "current_owner_contact", revoked)
        assert client.post(url, json=answer).status_code == 403
    assert repo.get(run.run_id).to_dict() == snapshot
    assert queue.get(run.run_id) is None
    for action in ("pause", "cancel"):
        command = repo.request_task_control(run.run_id, action, requested_by=run.user_id)
        retried = kellai.execute_kellai("send", step.params, context)
        assert retried["error_code"] == "approval_required"
        assert sum(body is not None for _, body in calls) == writes
        assert client.post(url, json=answer).status_code == 409
        assert repo.get(run.run_id).to_dict() == snapshot
        assert queue.get(run.run_id) is None
        repo.mark_task_control(command.command_id, "superseded")
    before_scan = repo.get(run.run_id)
    with_cursor = deepcopy(before_scan)
    with_cursor.metadata["kellai_owner_reply_cursor"] = {"request_id": request_id, "after_id": 321}
    assert repo.save_if_unchanged(with_cursor, before_scan)
    response = client.post(url, json=answer)
    assert response.status_code == 202, response.text
    updated = repo.get(run.run_id)
    assert "kellai_owner_reply_cursor" not in updated.metadata
    assert updated.steps[1].params == {"unit_name": "客户甲"}
    assert updated.steps[1].status == "pending" and not updated.tool_calls
    assert updated.metadata["dispatch"]["approved_step_id"] == ""
    events = [e for e in updated.events if e.event_type == "step.owner_reply_verified"]
    assert len(events) == 1 and events[0].data["request_id"] == request_id
    assert queue.get(run.run_id).state == "queued"
    assert client.post(url, json=answer).status_code == 400
    assert repo.get(run.run_id).to_dict() == updated.to_dict()
    assert sum(body is not None for _, body in calls) == writes
    engine.dispose()
