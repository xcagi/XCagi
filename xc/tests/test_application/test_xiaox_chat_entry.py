"""Fixed chat admission preserves historical work and continuation identities."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.application.agent_runtime import chat
from app.infrastructure.xiaox.policy import RuntimePolicyError


@pytest.fixture
def entry(monkeypatch):
    execute = Mock(return_value={"ok": True, "run_id": "parent", "exit_status": "reply_completed"})
    monkeypatch.setattr("app.application.agent_runtime.gateway.run_runtime_task", execute)
    service = SimpleNamespace(_pending_workflows={}, _hydrate_pending_workflow=Mock())

    def invoke(context=None):
        return chat.run_runtime_chat(
            user_id="owner",
            message="补充原任务",
            context=context or {},
            file_context={},
        )

    return invoke, execute, service


def test_new_chat_uses_fixed_executor_and_host_goal_admission(entry):
    invoke, execute, service = entry
    assert invoke({"session_id": "original"})["runtime"] == "xiaox"
    execute.assert_called_once()
    assert execute.call_args.kwargs["completion_mode"] == "auto"
    assert "external_mcp.probe" not in execute.call_args.kwargs["system_prompt"]
    assert "admit_goal" not in execute.call_args.kwargs
    assert "settings" not in execute.call_args.kwargs


@pytest.mark.parametrize("text", ["你好", "接着办", "怎么在本周交付？", "改个办法核实剩下的资料"])
def test_xiaox_never_classifies_text_before_agent_admission(entry, monkeypatch, text):
    _, execute, _ = entry
    history = [{"role": "user", "content": "前一轮的范围保持不变"}]
    monkeypatch.setattr(chat, "xiaox_admin", lambda _: True)
    monkeypatch.setattr(chat, "_is_small_talk", Mock(side_effect=AssertionError("pre-classified")))
    chat.run_runtime_chat(user_id="owner", message=text, context={"_chat_history_messages": history}, file_context={})
    execute.assert_called_once()
    args = execute.call_args.kwargs
    assert args["task"] == text and args["history"] == history
    assert args["completion_mode"] == "auto" and args["start_queued"]
    assert all(name in args["system_prompt"] for name in (
        "internet_search.query", "external_mcp.discover", "external_mcp.probe", "external_mcp.read", "external_mcp.document", "source_run_id",
    ))


def test_new_chat_is_queued_while_a_resume_keeps_its_binding(entry):
    invoke, execute, _ = entry
    invoke({"session_id": "original"})
    assert execute.call_args.kwargs["start_queued"] is True
    invoke({"session_id": "original", "agent_runtime_run_id": "parent"})
    assert execute.call_args.kwargs["start_queued"] is False


def test_queued_result_keeps_the_run_pointer_for_event_following(entry):
    invoke, execute, _ = entry
    execute.return_value = {
        "ok": False,
        "run_id": "parent",
        "execution_state": "queued",
        "resume_required": True,
        "output": "任务已受理，正在等待后台执行。",
    }
    payload = invoke({"session_id": "original"})
    assert payload["execution_state"] == "queued"
    assert payload["response"] == "任务已受理，正在等待后台执行。"
    assert payload["requires_confirmation"] is False
    assert payload["runtime_context_update"] == {
        "agent_runtime_run_id": "parent",
        "conversation_id": "original",
        "status": "queued",
    }


def test_resume_after_executor_disconnect_keeps_uncertain_receipt(entry):
    invoke, execute, _ = entry
    execute.return_value = {
        "ok": False,
        "error_code": "runtime_unavailable",
        "failure_stage": "runtime_execution",
        "failure_kind": "transient",
        "execution_state": "unknown",
        "reconciliation_required": True,
        "run_id": "parent",
    }
    reply = invoke({"session_id": "original", "agent_runtime_run_id": "parent"})
    assert reply["execution_state"] == reply["data"]["execution_state"] == "unknown"
    assert reply["runtime_context_update"]["status"] == "reconciliation_required"
    assert reply["requires_reconciliation"] and "execution_started" not in reply
    assert "执行阶段" in reply["response"] and "请勿重复提交" in reply["response"]
    assert reply["run_id"] == "parent"
    execute.assert_called_once()


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"failure_stage": ["unexpected"]}, "本轮执行未完成"),
        ({"failure_kind": "unrecognized"}, "服务异常"),
        ({"failure_kind": "permission"}, "访问被拒绝"),
        ({"pending_approval": True}, "任务已进入审批"),
        ({"needs_user_input": True}, "本轮执行未完成"),
        ({"error": "已有明确说明"}, "已有明确说明"),
        ({"business_completed": True}, "本轮执行未完成"),
        ({"verified_operations": True}, "本轮执行未完成"),
        ({"business_receipts": [{"read_only": True}]}, "本轮执行未完成"),
    ],
)
def test_gateway_diagnostic_preserves_specific_receipts_and_controls(changes, expected):
    result = {
        "ok": False,
        "error_code": "runtime_unavailable",
        "failure_stage": "runtime_storage",
        "failure_kind": "transient",
        "failure_reason": "PRIVATE host details",
        **changes,
    }
    reply = chat.runtime_chat_payload(result)
    assert expected in reply["response"]
    assert reply["response"] == reply["message"] == reply["data"]["text"]
    assert "PRIVATE" not in str(reply)
    assert "execution_started" not in reply


def test_retired_pending_plan_cannot_select_another_executor(entry):
    invoke, execute, service = entry
    service._pending_workflows["owner"] = {"runtime_context": {"session_id": "original"}}
    assert invoke({"session_id": "original"})["runtime"] == "xiaox"
    execute.assert_called_once()
    service._hydrate_pending_workflow.assert_not_called()


def test_explicit_continuation_is_not_silently_replanned_after_switch_off(entry):
    invoke, execute, _ = entry
    execute.return_value = {"ok": False, "run_id": "parent", "exit_status": "runtime_not_selected"}
    reply = invoke({"agent_runtime_run_id": "parent", "session_id": "original"})
    assert reply["success"] is False
    assert reply["data"]["error_code"] == "runtime_not_selected"
    assert execute.call_args.kwargs["run_id"] == "parent"
    assert execute.call_args.kwargs["answer_to_waiting_input"] is True
    assert reply["execution_state"] == "blocked"
    assert reply["runtime_context_update"]["agent_runtime_run_id"] == "parent"
    assert reply["runtime_context_update"]["status"] == "waiting_user"
    assert reply["needs_user_input"] is False


def test_invalid_qualification_never_falls_back_or_creates_an_approval(entry):
    invoke, execute, _ = entry
    execute.side_effect = RuntimePolicyError("qualification missing")
    reply = invoke({"session_id": "original"})
    assert reply["success"] is False
    assert reply["data"]["error_code"] == "runtime_not_qualified"
    assert reply["requires_confirmation"] is False


@pytest.mark.parametrize(
    "code",
    [
        "runtime_login_required",
        "runtime_account_model_required",
        "runtime_configuration_required",
        "runtime_qualification_unavailable",
        "runtime_storage_invalid",
    ],
)
@pytest.mark.parametrize("resume", [False, True])
def test_setup_failure_keeps_safe_specific_error_and_original_run(entry, code, resume):
    from app.application.agent_runtime.configuration import (
        RuntimeSetupError,
        public_runtime_failure,
    )

    invoke, execute, _ = entry
    original = RuntimeSetupError(code, "PRIVATE diagnostic must never reach the chat")
    execute.side_effect = original
    context = {"session_id": "original"}
    if resume:
        context["agent_runtime_run_id"] = "original-run"
    reply = invoke(context)
    assert reply["success"] is False
    assert reply["execution_state"] == "blocked"
    assert reply["data"]["error_code"] == code
    assert reply["response"] == public_runtime_failure(original)["message"]
    assert "PRIVATE diagnostic" not in str(reply)
    assert reply["requires_confirmation"] is False
    assert reply["data"]["failure_stage"] == "runtime_setup"
    assert reply["runtime_context_update"]["agent_runtime_run_id"] == (
        "original-run" if resume else None
    )
    assert execute.call_count == 1


def test_waiting_input_and_terminal_receipts_update_same_conversation(entry):
    invoke, execute, _ = entry
    execute.return_value = {
        "ok": False,
        "run_id": "parent",
        "execution_state": "waiting_user",
        "needs_user_input": True,
        "output": "请提供日期",
    }
    waiting = invoke({"session_id": "original"})
    assert waiting["needs_user_input"] is True
    assert waiting["requires_confirmation"] is False
    assert waiting["runtime_context_update"] == {
        "agent_runtime_run_id": "parent",
        "conversation_id": "original",
        "status": "waiting_user",
    }
    execute.return_value = {"ok": True, "run_id": "parent", "execution_state": "completed"}
    terminal = invoke({"session_id": "original", "agent_runtime_run_id": "parent"})
    assert terminal["runtime_context_update"]["agent_runtime_run_id"] is None
    assert terminal["business_completed"] is False


def test_approval_card_targets_frozen_child_not_coordinator():
    card = {"run_id": "child", "agent_run_id": "child", "kind": "approval_pending"}
    result = {
        "run_id": "parent",
        "pending_approval": True,
        "execution_state": "waiting_user",
        "business_receipts": [{"receipt": {"pending_approval": True, "approval_card": card}}],
    }
    payload = chat.runtime_chat_payload(result, conversation_id="original")
    assert payload["run_id"] == "parent"
    assert payload["runtime_context_update"]["agent_runtime_run_id"] == "parent"
    assert payload["data"]["action"] == "approval_pending"
    assert payload["data"]["data"]["approval_card"]["run_id"] == "child"
    result["business_receipts"] = []
    assert "data" not in chat.runtime_chat_payload(result)["data"]


@pytest.mark.parametrize("mode", ["auto", "business", "reply"])
def test_unverified_candidate_is_not_streamed_but_progress_is(monkeypatch, mode):
    delta, note, tool, activity = Mock(), Mock(), Mock(), Mock()
    monkeypatch.setattr("app.infrastructure.chat_stream_lifetime.publish_stream_delta", delta)
    monkeypatch.setattr("app.infrastructure.chat_stream_lifetime.publish_stream_note", note)
    monkeypatch.setattr("app.infrastructure.chat_stream_lifetime.publish_stream_tool_record", tool)
    monkeypatch.setattr(
        "app.infrastructure.chat_stream_lifetime.publish_stream_model_activity", activity
    )
    chat.stream_runtime_event(
        {
            "method": "item/agentMessage/delta",
            "runtime_goal_mode": mode,
            "payload": {"delta": "private-candidate"},
        }
    )
    delta.assert_not_called()
    chat.stream_runtime_event(
        {
            "method": "item/started",
            "payload": {"item": {"type": "mcpToolCall"}},
        }
    )
    tool.assert_called_once_with(
        {
            "phase": "progress",
            "node_id": "",
            "tool_id": "",
            "action": "",
            "label": "正在通过授权工具处理任务…",
        }
    )
    note.assert_not_called()
    chat.stream_runtime_event(
        {"method": "turn/started", "payload": {"turn": {"status": "inProgress"}}}
    )
    activity.assert_called_once()


@pytest.mark.parametrize(
    "result_state",
    [
        {"execution_state": "unknown"},
        {"execution_state": "unknown", "reconciliation_required": True},
        {"execution_state": "blocked", "exit_status": "reconciliation_required"},
        {
            "execution_state": "waiting_user",
            "resume_required": True,
            "reconciliation_required": True,
        },
    ],
)
def test_reconciliation_preserves_receipt_without_a_continuation(result_state):
    result = chat.runtime_chat_payload(
        {
            "run_id": "original",
            **result_state,
        },
        conversation_id="session",
    )
    assert result["run_id"] == result["data"]["run_id"] == "original"
    assert result["requires_reconciliation"] is True
    assert result["runtime_context_update"] == {
        "agent_runtime_run_id": None,
        "status": "reconciliation_required",
        "conversation_id": "session",
    }
    assert result["success"] is False


def test_incomplete_retryable_goal_keeps_chat_on_original_task():
    result = chat.runtime_chat_payload(
        {
            "run_id": "original",
            "execution_state": "blocked",
            "exit_status": "goal_verification_required",
            "retryable": True,
        },
        conversation_id="session",
    )
    assert result["runtime_context_update"]["agent_runtime_run_id"] == "original"
    assert result["runtime_context_update"]["status"] == "waiting_user"
    assert result["needs_user_input"] is False


@pytest.mark.parametrize(("stored", "requested", "effective"), [
    ("execute", None, None), ("execute", "execute", "execute"),
    ("execute", "plan", "plan"), ("plan", None, "plan"),
])
def test_bound_followup_does_not_invent_a_mode_change(stored, requested, effective):
    from app.application.ai_chat.dialogue_memory import apply_turn_execution_mode
    from app.domain.task_lifecycle.execution_mode import CONTEXT_KEY

    context = {"agent_runtime_run_id": "original"}
    if requested:
        context[CONTEXT_KEY] = requested
    data = {"execution_mode": stored}
    apply_turn_execution_mode(data, context, "")
    assert context.get(CONTEXT_KEY) == effective
    assert data["execution_mode"] == (requested or stored)


def test_no_retired_planner_compatibility_entry_is_exposed():
    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.ai_chat_app_service import AIChatApplicationService

    assert not hasattr(AIChatApplicationService, "_try_handle_dynamic_workflow")
    assert not hasattr(AgentOrchestrator, "start_run")


@pytest.mark.parametrize(
    "state,run_id,continuation_status",
    [
        ("waiting_user", "parent", "waiting_user"),
        ("waiting_approval", "parent", "waiting_approval"),
        ("queued", "parent", "queued"),
        ("completed", None, "completed"),
        ("unknown", None, "reconciliation_required"),
    ],
)
def test_server_history_retains_continuation_and_terminal_clear(
    monkeypatch, state, run_id, continuation_status
):
    from app.application.ai_chat.conversation_history import persist_chat_turn

    monkeypatch.setattr(
        "app.application.ai_chat.active_conversation.remember_active_conversation", Mock()
    )
    store = SimpleNamespace(save_turn=Mock(return_value=[1, 2]))
    payload = chat.runtime_chat_payload(
        {
            "run_id": "parent",
            "execution_state": state,
            "output": "reply",
            "ok": state == "completed",
        },
        conversation_id="original",
    )
    result = persist_chat_turn(
        "owner", "question", {"local_user_id": 71, "session_id": "original"}, payload, store=store
    )
    assert result["status"] == "saved"
    metadata = json.loads(store.save_turn.call_args.kwargs["messages"][1]["metadata"])
    assert metadata["summary"]["run_id"] == "parent"
    assert metadata["ui"]["runtimeContinuation"] == {
        "runId": run_id,
        "status": continuation_status,
        "sessionId": "original",
    }


def test_verified_child_download_survives_chat_history_and_legacy_replay(monkeypatch):
    from app.application.ai_chat.conversation_history import (
        persist_chat_turn,
        restore_runtime_history_files,
    )
    from app.domain.conversation.client_metadata import strip_client_recall_binding
    from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest

    context = {
        "local_user_id": 71,
        "tenant_id": "12",
        "mod_id": "office",
        "session_id": "original",
        "turn_id": "turn",
        "_conversation_revision": 4,
    }
    artifact = {
        "artifact_type": "file",
        "name": "报表.xlsx",
        "artifact_id": "xlsx-1",
        "uri": "/api/agent/runs/child/artifacts/xlsx-1",
        "metadata": {"sha256": "c" * 64},
    }
    operation = {"tool_id": "employee", "action": "execute", "params": {}}
    child = {
        "run_id": "child",
        "task_id": "child-task",
        "status": "completed",
        "success": True,
        "verified": True,
        "artifacts": [artifact],
        "verification": {
            "accepted": True,
            "status": "verified",
            "steps": [
                {
                    "accepted": True,
                    "status": "verified",
                    "checks": [
                        {
                            "source": "run_artifact",
                            "status": "passed",
                            "evidence": {
                                "run_id": "child",
                                "artifact_id": "xlsx-1",
                                "sha256": "c" * 64,
                            },
                        }
                    ],
                }
            ],
        },
    }
    result = {
        "run_id": "parent",
        "ok": True,
        "execution_state": "completed",
        "output": "报表.xlsx",
        "business_receipts": [
            {
                **operation,
                "fingerprint": canonical_digest(operation),
                "state": "completed",
                "child_run_id": "child",
                "child_task_id": "child-task",
                "receipt": child,
            }
        ],
    }
    expected = [{**artifact, "run_id": "child"}]
    payload = chat.runtime_chat_payload(result, conversation_id="original")
    assert payload["data"]["output_artifacts"] == expected
    monkeypatch.setattr(
        "app.application.ai_chat.active_conversation.remember_active_conversation", Mock()
    )
    store = SimpleNamespace(save_turn=Mock(return_value=[1, 2]))
    assert persist_chat_turn("71", "生成", context, payload, store=store)["status"] == "saved"
    metadata = json.loads(store.save_turn.call_args.kwargs["messages"][1]["metadata"])
    assert metadata["ui"]["outputArtifacts"] == expected
    assert (
        "outputArtifacts" not in json.loads(strip_client_recall_binding(json.dumps(metadata)))["ui"]
    )

    metadata["ui"].pop("outputArtifacts")
    original = json.dumps(metadata)
    archive = SimpleNamespace(
        status="completed",
        events=[],
        user_id="71",
        metadata={
            "runtime_type": "xiaox",
            "runtime_context": context,
            "runtime_requests": {
                canonical_digest({"turn_id": "turn", "owner": "71"}): {
                    "state": "returned",
                    "turn_id": "turn",
                    "result": result,
                }
            },
        },
    )
    repository = SimpleNamespace(get=Mock(return_value=archive))
    monkeypatch.setattr(
        "app.application.agent_orchestrator.run_repository.get_agent_run_repository",
        lambda: repository,
    )
    page = {"messages": [{"role": "assistant", "metadata": original}]}
    restore_runtime_history_files(page, {**context, "tenant_id": "34"})
    assert page["messages"][0]["metadata"] == original
    restore_runtime_history_files(page, context)
    assert json.loads(page["messages"][0]["metadata"])["ui"]["outputArtifacts"] == expected
    child["verified"] = False
    assert "output_artifacts" not in chat.runtime_chat_payload(result)["data"]


def test_reconfiguration_resumes_original_run_without_new_dispatch(entry):
    from app.application.agent_runtime.configuration import RuntimeSetupError

    invoke, execute, _ = entry
    context = {"session_id": "original", "agent_runtime_run_id": "run-existing"}
    execute.side_effect = RuntimeSetupError(
        "runtime_configuration_required", "private route configuration"
    )
    failed = invoke(context)
    assert failed["success"] is False
    assert failed["data"]["error_code"] == "runtime_configuration_required"
    assert failed["runtime_context_update"]["agent_runtime_run_id"] == "run-existing"
    execute.side_effect = None
    execute.return_value = {
        "ok": True,
        "run_id": "run-existing",
        "execution_state": "completed",
        "output": "原任务已核对",
    }
    resumed = invoke(context)
    assert resumed["success"] is True
    assert resumed["run_id"] == "run-existing"
    assert resumed["runtime_context_update"]["conversation_id"] == "original"
    assert resumed["runtime_context_update"]["agent_runtime_run_id"] is None
    assert [call.kwargs["run_id"] for call in execute.call_args_list] == [
        "run-existing",
        "run-existing",
    ]
    assert all(call.kwargs["answer_to_waiting_input"] for call in execute.call_args_list)


def test_stream_progress_and_setup_failure_never_emit_unverified_draft(monkeypatch, entry):
    from app.application.agent_runtime.configuration import RuntimeSetupError

    deltas = Mock()
    notes = Mock()
    tools = Mock()
    monkeypatch.setattr("app.infrastructure.chat_stream_lifetime.publish_stream_delta", deltas)
    monkeypatch.setattr("app.infrastructure.chat_stream_lifetime.publish_stream_note", notes)
    monkeypatch.setattr("app.infrastructure.chat_stream_lifetime.publish_stream_tool_record", tools)
    invoke, execute, _ = entry
    execute.side_effect = RuntimeSetupError("runtime_account_model_required", "private key")
    failed = invoke({"session_id": "original", "agent_runtime_run_id": "existing"})
    assert failed["data"]["error_code"] == "runtime_account_model_required"
    assert failed["execution_state"] == "blocked"
    chat.stream_runtime_event(
        {
            "method": "item/agentMessage/delta",
            "runtime_goal_mode": "reply",
            "payload": {"delta": "not-yet-verified"},
        }
    )
    deltas.assert_not_called()
    chat.stream_runtime_event(
        {
            "method": "item/started",
            "payload": {"item": {"type": "mcpToolCall"}},
        }
    )
    tools.assert_called_once()
    notes.assert_not_called()


@pytest.mark.parametrize(
    "setup_code",
    ["runtime_configuration_required", "runtime_account_model_required"],
)
@pytest.mark.parametrize("resume", [False, True])
def test_json_and_sse_done_share_actionable_setup_error_contract(entry, setup_code, resume):
    """Exercise the real stream serializer with the exact synchronous chat result."""
    from app.application.agent_runtime.configuration import RuntimeSetupError
    from app.application.ai_chat.compat.helpers import _sse_event_line

    invoke, execute, _service = entry
    execute.side_effect = RuntimeSetupError(setup_code, "PRIVATE backend credentials")
    context = {"session_id": "original-session"}
    if resume:
        context["agent_runtime_run_id"] = "same-old-run"
    ordinary = invoke(context)

    assert ordinary["success"] is False
    assert ordinary["execution_state"] == "blocked"
    assert ordinary["data"]["error_code"] == setup_code
    assert ordinary["runtime_context_update"]["conversation_id"] == "original-session"

    # Online streaming uses 'done' with the same response object, not an
    # unrelated synthetic success or a partially emitted model narrative.
    serialized = _sse_event_line({"type": "done", "result": ordinary})
    events = [
        json.loads(line.partition(":")[2].strip())
        for line in serialized.decode("utf-8").splitlines()
        if line.startswith("data:")
    ]
    assert len(events) == 1
    done = events[0]
    assert done["type"] == "done"
    assert done["result"]["success"] is False
    assert done["result"]["data"]["error_code"] == setup_code
    assert done["result"]["runtime_context_update"]["agent_runtime_run_id"] == (
        "same-old-run" if resume else None
    )
    assert "PRIVATE" not in serialized.decode("utf-8")

    execute.side_effect = None
    execute.return_value = {
        "ok": True,
        "run_id": "same-old-run" if resume else "new-run",
        "execution_state": "completed",
        "output": "原任务已恢复",
    }
    recovered = invoke(context)
    assert recovered["success"] is True
    assert recovered["runtime_context_update"]["conversation_id"] == "original-session"
    if resume:
        assert execute.call_args.kwargs["run_id"] == "same-old-run"


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("model_request_timeout", "模型请求超时"),
        ("model_call_budget_exhausted", "模型调用次数已达到上限"),
        ("react_no_progress_exhausted", "没有新的已核验进展"),
        ("goal_verification_required", "尚未全部通过核验"),
    ],
)
def test_generic_chat_failure_reports_safe_specific_reason(code, expected):
    from app.application.agent_runtime.gateway import public_runtime_result

    result = {
        "ok": False,
        "run_id": "original-run",
        "execution_state": "blocked",
        "exit_status": "failed",
        "failure_kind": code,
        "failure_reason": "PRIVATE raw diagnostic",
        "output": "本轮运行尚未完成，未确认任务完成。",
        "retryable": False,
    }
    # Immediate and queued delivery use the same public projection.
    for receipt in (result, public_runtime_result(result)):
        payload = chat.runtime_chat_payload(receipt, conversation_id="original-session")
        assert expected in payload["response"]
        assert payload["response"] == payload["message"] == payload["data"]["text"]
        assert payload["run_id"] == "original-run"
        assert payload["execution_state"] == "blocked"
        assert payload["success"] is False
        assert payload["retryable"] is False
        assert "PRIVATE" not in json.dumps(payload, ensure_ascii=False)


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"ok": True, "execution_state": "completed"}, "本轮执行未完成"),
        ({"pending_approval": True}, "任务已进入审批"),
        ({"reconciliation_required": True}, "本次执行结果尚需核对"),
        ({"reconciliation_required": True, "native_failure_code": "runtime_budget_exhausted"}, "本轮执行超时"),
        ({"needs_user_input": True}, "本轮执行未完成"),
        ({"business_receipts": [{"receipt": {"success": True}}]}, "本轮执行未完成"),
        ({"verified_operations": True}, "本轮执行未完成"),
        ({"failure_kind": "PRIVATE unknown code"}, "本轮执行未完成"),
        ({"output": "已有明确的安全说明"}, "已有明确的安全说明"),
    ],
)
def test_chat_failure_copy_preserves_authoritative_control_and_specific_text(overrides, expected):
    result = {
        "ok": False,
        "run_id": "original-run",
        "execution_state": "blocked",
        "failure_kind": "model_request_timeout",
        "output": "本轮执行未完成",
        **overrides,
    }
    assert expected in chat.runtime_chat_payload(result)["response"]


@pytest.mark.parametrize(
    ("message", "expected"),
    [("你好", True), ("你好，帮我查询客户", False), ("不要生成发货单", False)],
)
def test_runtime_social_admission_uses_formal_intent_entry(monkeypatch, message, expected):
    from app.domain.shared_services import intent_service

    recognize = Mock(wraps=intent_service.recognize_intents)
    monkeypatch.setattr(intent_service, "recognize_intents", recognize)

    assert chat._is_small_talk(message) is expected
    recognize.assert_called_once_with(message)


def test_runtime_social_admission_preserves_history_when_recognition_fails(monkeypatch):
    from app.domain.shared_services import intent_service

    recognize = Mock(side_effect=OSError("intent configuration unavailable"))
    monkeypatch.setattr(intent_service, "_recognize_intents_impl", recognize)

    assert chat._is_small_talk("你好") is False
    recognize.assert_called_once_with("你好")


@pytest.mark.parametrize("directory", ["app", "mods", "mods_admin"])
def test_production_rule_pipeline_is_private_to_intent_service(directory):
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    pipeline = "app.domain.shared_services.intent_recognition_pipeline"
    facade = root / "app/domain/shared_services/intent_service.py"
    violations = []
    source_root = root / directory
    assert source_root.is_dir()
    for path in source_root.rglob("*.py"):
        if path == facade:
            continue
        source = path.read_text(encoding="utf-8")
        if "intent_recognition_pipeline" not in source:
            continue
        for node in ast.walk(ast.parse(source, filename=str(path))):
            if (
                isinstance(node, ast.ImportFrom)
                and (
                    node.module == pipeline
                    or (node.module or "").endswith("intent_recognition_pipeline")
                    or any(alias.name == "intent_recognition_pipeline" for alias in node.names)
                )
                or isinstance(node, ast.Import)
                and any(alias.name == pipeline for alias in node.names)
            ):
                violations.append(f"{path.relative_to(root)}:{node.lineno}")
    assert not violations, violations


def test_chat_database_diagnostics_are_redacted_without_changing_execution_facts():
    from app.application.agent_runtime.runtime_error_surface import (
        redact_chat_database_errors,
    )

    raw = (
        "(psycopg2.errors.UndefinedColumn) column private_table.secret does not exist\n"
        "[SQL: SELECT private_table.secret FROM private_table]\n"
        "[parameters: {'user_id_1': 1}]"
    )
    payload = {
        "success": False,
        "message": raw,
        "data": {"error": raw, "execution_started": False, "run_id": "run-1"},
    }
    safe = redact_chat_database_errors(payload)
    assert safe["message"].startswith("CHAT_DATABASE_ERROR")
    assert safe["data"]["error"] == safe["message"]
    assert safe["data"]["execution_started"] is False
    assert safe["data"]["run_id"] == "run-1"
    assert "private_table" not in str(safe)
    assert "user_id_1" not in str(safe)
    assert redact_chat_database_errors("SELECT total FROM orders") == "SELECT total FROM orders"
    assert payload["message"] == raw


def test_chat_public_exception_message_does_not_expose_unexpected_exception():
    from sqlalchemy.exc import SQLAlchemyError

    from app.application.agent_runtime.runtime_error_surface import (
        chat_database_exception_message,
    )

    assert chat_database_exception_message(SQLAlchemyError("private database detail")).startswith(
        "CHAT_DATABASE_ERROR"
    )
    public = chat_database_exception_message(RuntimeError("private runtime credential"))
    assert public.startswith("CHAT_INTERNAL_ERROR")
    assert "credential" not in public


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("goal_verification_format_invalid", "核验结果格式无效"),
        ("goal_verification_timeout", "目标核验超时"),
        ("goal_verification_transport_error", "核验服务连接失败"),
        ("goal_verification_unavailable", "核验服务暂时不可用"),
        ("goal_verification_budget_exhausted", "核验预算已用尽"),
        ("goal_verification_context_exhausted", "核验内容超过上下文容量"),
    ],
)
def test_goal_review_failure_shows_safe_reason_on_original_chat(kind, reason):
    from app.application.agent_runtime.gateway import public_runtime_result

    generic = "本轮未通过完整性核验，原任务与回执已保留，请核对后重试。整体目标尚未核验完成。"
    result = {
        "ok": False,
        "run_id": "greeting",
        "execution_state": "blocked",
        "exit_status": "goal_verification_required",
        "failure_stage": "goal_verification",
        "failure_kind": kind,
        "failure_reason": "PRIVATE verification diagnostics",
        "verification_feedback": "PRIVATE original answer",
        "output": generic,
        "retryable": True,
    }
    for row in (result, public_runtime_result(result)):
        payload = chat.runtime_chat_payload(row)
        assert reason in payload["response"]
        assert payload["success"] is False
        assert payload["runtime_context_update"]["agent_runtime_run_id"] == "greeting"
        assert "PRIVATE" not in json.dumps(payload, ensure_ascii=False)
    for override in (
        {"failure_kind": "not_known"},
        {"verified_operations": True},
        {"business_receipts": [{"read_only": False}]},
        {"failure_stage": "model"},
    ):
        assert chat.runtime_chat_payload({**result, **override})["response"] == generic


def test_xiaox_media_display_requires_agent_choice_and_same_local_owner(monkeypatch, tmp_path):
    import base64

    from app.application import media_companion as media

    monkeypatch.setattr("app.infrastructure.auth.agent_mod_scope.primary_admin", lambda ctx: ctx.get("admin"))
    monkeypatch.setattr(media, "get_app_data_dir", lambda: str(tmp_path))
    context = {"_local_admin_request": True, "tenant_id": "t", "user_id": "a", "admin": True}
    context["_actor_authorization"] = {"market_authorization": {"session_owner_id": 41}}
    url = "data:video/mp4;base64," + base64.b64encode(b"\x00\x00\x00\x18ftypmp42").decode()
    assert media.save_videos_from_message([url], "保存视频", owner=media.media_owner(context))
    result = {"ok": True, "execution_state": "completed", "output": "![视频](local:video)"}

    def reply(ctx, message="发视频", **override):
        return chat.runtime_chat_payload({**result, **override}, context=ctx, message=message)["response"]

    assert url in reply(context)
    assert url not in reply({**context, "user_id": "b"})
    assert url not in reply({**context, "_actor_authorization": {"market_authorization": {"session_owner_id": 42}}})
    assert url not in reply({**context, "admin": False})
    assert url not in reply(context, "请解释视频格式")
    assert url not in reply(context, output="已经回答")
    assert url not in reply(context, execution_state="queued")
    assert not media.latest_video()


def _public_observation(action, data, *, params=None, old=False):
    from datetime import UTC, datetime, timedelta

    at = datetime.now(UTC) - timedelta(seconds=600 if old else 0)
    tool = "internet_search" if action == "query" else "external_mcp"
    return {
        "child_run_id": action, "generation": 1, "tool_id": tool, "action": action, "read_only": True,
        "state": "completed", "params": params or {},
        "receipt": {"verified": True, "success": True, "child_updated_at": at.isoformat(), "tool_calls": [{
            "tool_id": tool, "action": action, "status": "completed", "output": {"success": True, "data": data},
        }]},
    }


@pytest.mark.parametrize("expired", [False, True])
def test_followup_bound_to_public_probe_even_without_successful_read(monkeypatch, expired):
    from app.application.agent_runtime import conversation_attachments as history
    from app.application.tools.mcp.external_access import _query_issue

    origin = {"documentation": "https://docs.example.org/dev", "endpoint": "https://docs.example.org/mcp"}
    publication = _public_observation("query", {"sources": [{"url": origin["documentation"]}]}, old=True)

    def handshake(name, old=False):
        tool = {"name": name, "read_only": True, "query_field": "query", "defaults": {}, "contract": "a" * 64}
        return _public_observation("probe", dict(origin, source="anonymous_mcp", connected=True,
                                                 method="tools/list", tools=[tool]), old=old)

    probe = handshake("search", expired)
    blocked = {"tool_id": "external_mcp", "action": "read", "read_only": True, "state": "blocked",
               "params": {"query": "Invented"}}
    old_calls = {"query": publication, "probe": probe, "read": blocked}
    metadata = {"runtime_goal_contract": {"request": {}}}
    source = SimpleNamespace(user_id="1", run_id="prior", status="blocked", created_at=1,
                             message="Check default lock duration for public queues. password=Private",
                             metadata=dict(metadata, xiaox_runtime={"calls": old_calls}))
    monkeypatch.setattr(history, "_previous_task", lambda _: (source, [publication, probe]))
    evidence = history.previous_task_input({})
    assert "Private" not in str(evidence) and "Invented" not in str(evidence)
    calls = {}
    run = SimpleNamespace(user_id="1", created_at=2, message="Finish that task",
                          metadata=dict(metadata, runtime_context={}, _xiaox_input_data=evidence,
                                        xiaox_runtime={"generation": 1, "calls": calls}))
    params = dict(origin, source_run_id="prior", tool="search", query="queues lock duration")
    scope = history.linked_public_scope
    for change in ({"source_run_id": ""}, {"source_run_id": "older"}, {"tool": "other"},
                   {"documentation": "https://docs.example.org/news"}, {"endpoint": "https://docs.example.org/new"}):
        assert scope(run, {**params, **change}) == ([], "")
    if expired:
        assert scope(run, params) == ([], "")
        assert scope(run, dict(origin, source_run_id="prior")) == ([publication], "")
        calls["renewed"] = handshake("replacement")
        assert scope(run, params) == ([], "")
        params["tool"] = "replacement"
    prior, previous = scope(run, params)
    assert prior == ([] if expired else [probe]) and previous == source.message
    assert _query_issue(run.message, params["query"], previous) is None
    assert all(_query_issue(run.message, word, previous) for word in ("Private", "Invented", "queue"))
    calls["business"] = {"tool_id": "orders", "action": "query", "read_only": True}
    assert scope(run, params) == ([], "")
    old_calls["business"] = calls.pop("business")
    assert scope(run, params) == ([], "")
    old_calls.pop("business")
    evidence["previous_task"]["verified_steps"].pop()
    assert scope(run, params) == ([], "")


def test_followup_file_reference_is_bound_to_its_document_read(monkeypatch):
    from app.application.agent_runtime import conversation_attachments as history

    params = {"read_id": "verified-read", "file": "guide.html"}
    data = dict(params, tool="lookup", query="expiry", arguments={"query": "expiry"},
                source="public_document", retrieved_at="now", read_at="then", reader={"document_field": "file", "name": "read_docs", "contract": "a" * 64},
                document_arguments={"file": params["file"]}, query_field="query", defaults={}, content="Original excerpt")
    document = _public_observation("document", data, params=params)
    previous = SimpleNamespace(run_id="origin", status="completed", metadata={"xiaox_runtime": {}})
    monkeypatch.setattr(history, "_previous_task", lambda _: (previous, [document]))
    [step] = history.previous_task_input({})["previous_task"]["verified_steps"]
    assert "url" not in step and step["file"] == params["file"] and step["query"] == "expiry"
    for field in ("read_id", "file", "query", "document_arguments"):
        assert not history._public_data(_public_observation("document", {**data, field: "other"}, params=params))


def test_followup_keeps_matching_table_and_original_link_after_a_long_announcement(monkeypatch):
    from app.application.agent_runtime import conversation_attachments as history

    dated = {"title": "News", "url": "https://docs.example.org/news"}
    current = {"title": "Sensor intervals", "url": "https://docs.example.org/intervals"}
    alternate = {"title": "Cache intervals", "url": "https://docs.example.org/cache"}
    table = "Sensor intervals\n| Model | Outdoor | Indoor |\n|---|---|---|\n| Sensor | 17 minutes | 9 minutes |"
    content = ("News\n## 2021-04-09\nOutdoor sensor interval is 41 minutes.\n" + "Older details.\n" * 160
               + table + "\nSensor intervals\nOther units.\nCache intervals\nInvalidation after 42 minutes.")
    data = {"query": "sensor interval outdoor", "content": content, "arguments": {"query": "sensor interval outdoor"},
            "sources": [dated, current, alternate]}
    call = _public_observation("read", data, params={"query": data["query"]})
    previous = SimpleNamespace(run_id="origin", status="blocked", metadata={"xiaox_runtime": {}})
    monkeypatch.setattr(history, "_previous_task", lambda _: (previous, [call]))
    [step] = history.previous_task_input({})["previous_task"]["verified_steps"]
    assert step["truncated"] and step["content"] == table and step["content"] in content
    assert step["sources"] == [current, dated, alternate] and data["sources"][0] == dated
    assert step["child_run_id"] == call["child_run_id"] and not step.get("source_ambiguous")


@pytest.mark.parametrize("duplicate", [False, True])
def test_followup_marks_competing_or_unbound_sources_without_inventing_a_winner(duplicate):
    from app.application.agent_runtime.conversation_attachments import _followup_excerpt

    second = "Reference" if duplicate else "Manual"
    sources = [{"title": "Reference", "url": "https://docs.example.org/a"},
               {"title": second, "url": "https://docs.example.org/b"}]
    text = f"Reference\nSensor interval: 17 minutes\n{second}\nSensor interval: 29 minutes"
    step = {"query": "sensor interval", "sources": sources}
    _followup_excerpt(step, {"content": text}, 2200)
    assert step["source_ambiguous"] and step["content"] == text and step["sources"] == sources


def test_followup_prefers_newer_equal_matches_and_marks_disjoint_passages():
    from app.application.agent_runtime.conversation_attachments import _followup_excerpt

    old = "Bulletin\n## 2024-03-09\nSensor interval: 49 minutes\n" + "Details.\n" * 300
    latest = "Update\n## 2025-02-12\nSensor interval: 11 minutes"
    sources = [{"title": "Bulletin", "url": "https://docs.example.org/news"},
               {"title": "Update", "url": "https://docs.example.org/update"}]
    step = {"query": "sensor interval", "sources": sources}
    _followup_excerpt(step, {"content": old + latest}, 2200)
    assert step["content"] == latest and step["sources"][0] == sources[1]
    tie = {"query": "sensor interval", "sources": sources}
    _followup_excerpt(tie, {"content": old.replace("2024-03-09", "2025-02-12") + latest}, 2200)
    assert tie["source_ambiguous"] and "\n…\n" in tie["content"] and len(tie["content"]) <= 2200
    mixed = {"query": "sensor interval", "sources": sources}
    _followup_excerpt(mixed, {"content": old.replace("2024-03-09", "Notes") + latest}, 2200)
    assert mixed["source_ambiguous"] and all(t in mixed["content"] for t in ("49 minutes", "11 minutes"))
    page = {"query": None}
    _followup_excerpt(page, {"content": old}, 1600)
    assert page["truncated"] and page["content"] in old
