"""Real approved Agent -> spawned Chromium -> durable owned receipt, then replay.

The existing authority fixtures create SQLite sessions, approvals and artifacts.
Only the synthetic website is a test boundary; the spawned executor is unmodified.
"""

from __future__ import annotations

import hashlib
import json
import time

import pytest

from app.application.agent_orchestrator import artifact_files
from app.application.agent_orchestrator import business_write_guard as guard
from app.application.agent_orchestrator.result_verification import (
    bind_execution_receipt,
    freeze_verification_contract,
    verify_step_result,
)
from app.application.agent_orchestrator.run_models import ToolCall
from app.application.agent_orchestrator.tool_executor import AgentToolExecutor
from app.application.agent_orchestrator.tool_spec import get_tool_action_spec
from tests.fixtures.browser_runtime import (
    browser_executable as browser_executable,
)
from tests.fixtures.browser_runtime import (
    playwright_runtime as playwright_runtime,
)
from tests.fixtures.browser_runtime import (
    website as website,
)
from tests.fixtures.computer_use_runtime import (
    agent_setup as agent_setup,
)
from tests.fixtures.computer_use_runtime import (
    request_desktop_effect,
)
from tests.fixtures.computer_use_runtime import (
    trusted_actor as trusted_actor,
)
from tests.test_application.test_surface_worker import (
    _claim,
)
from tests.test_application.test_surface_worker import (
    harness as _harness,
)
from tests.test_application.test_surface_worker import (
    sessions as _sessions,
)
from tests.test_application.test_surface_worker import (
    surface as _surface,
)

harness, sessions, surface = _harness, _sessions, _surface


def test_approved_agent_spawns_real_browser_and_reuses_durable_receipt(
    surface, sessions, website, browser_executable, monkeypatch
):
    origin, state = website
    monkeypatch.setenv("XCAGI_BROWSER_ALLOWED_ORIGINS", json.dumps({"7": [origin]}))
    if browser_executable:
        monkeypatch.setenv("XCAGI_BROWSER_EXECUTABLE", browser_executable)
    else:
        monkeypatch.delenv("XCAGI_BROWSER_EXECUTABLE", raising=False)
    reference = surface.upload(content=b"approved browser evidence")
    verification = {
        "kind": "text",
        "locator": {"selector": "#receipt"},
        "expected": "receipt-1:Approved agent",
    }
    run, step, context = surface.task(
        params={
            "url": origin,
            "steps": [
                {"action": "fill", "locator": {"label": "Name"}, "value": "Approved agent"},
                {"action": "select", "locator": {"label": "Plan"}, "value": "pro"},
                {"action": "check", "locator": {"label": "Accept"}, "value": True},
                {
                    "action": "upload",
                    "locator": {"label": "Evidence"},
                    "files": [reference],
                },
                {
                    "action": "click",
                    "locator": {"role": "button", "name": "Submit"},
                    "verify": [verification],
                },
                {"action": "download", "locator": {"role": "link", "name": "Download report"}},
            ],
            "verify": [verification],
        }
    )
    result = _execute_and_verify(surface, sessions, run, step, context)
    expected = {
        "name": "Approved agent",
        "plan": "pro",
        "accepted": True,
        "filename": "evidence.txt",
    }
    assert state["submissions"] == [expected]  # A second process must not submit again.
    assert all(item["status"] == "completed" for item in result["steps"])
    artifacts = {item["name"]: item for item in result["artifacts"]}
    assert len(artifacts) == 2 and "browser-receipt.json" in artifacts
    for item in artifacts.values():
        content = artifact_files.read_verified_run_file(run.run_id, item)
        assert item["metadata"]["sha256"] == hashlib.sha256(content).hexdigest()
        assert item["metadata"]["owner_user_id"] == "71"
        assert item["metadata"]["tenant_id"] == "7"
        document = json.loads(content)
        if item["name"] == "browser-receipt.json":
            assert document["run_id"] == run.run_id and document["verified"] is True
        else:
            assert document == expected


def test_native_observation_query_preserves_owned_receipt(
    surface, sessions, website, browser_executable, monkeypatch
):
    from app.domain.browser_receipt import evidence_hash

    origin, state = website
    monkeypatch.setenv("XCAGI_BROWSER_ALLOWED_ORIGINS", json.dumps({"7": [origin]}))
    monkeypatch.setenv("XCAGI_BROWSER_EXECUTABLE", browser_executable)
    query = "cafe\u0301 order-42"
    run, step, context = surface.task(
        "observe", approved=False, params={"url": origin + "/long-observation", "query": query}
    )
    execution = _claim(sessions, run)
    with guard.worker_claim_scope(surface.repository, execution, "surface-worker"):
        result = AgentToolExecutor().execute_with_deadline(
            step, runtime_context=context, deadline_monotonic=time.monotonic() + 60
        )
    assert result.get("success") is True, result
    assert result["verified"] is False and result["untrusted_page_content"] is True
    assert result["run_id"] == run.run_id
    assert result["snapshot_match_count"] == 1 and not result["truncated"]
    assert "ORDER-42 Café" in result["snapshot"]
    assert result["form_values_redacted"] and not state["submissions"]
    (receipt,) = [item for item in result["artifacts"] if item["name"] == "browser-receipt.json"]
    assert receipt["metadata"]["owner_user_id"] == "71" and receipt["metadata"]["tenant_id"] == "7"
    body = artifact_files.read_verified_run_file(run.run_id, receipt)
    saved = json.loads(body)
    assert saved["run_id"] == run.run_id and saved["outcome"] == "observed"
    assert saved["snapshot_scope"] == "redacted_body_aria_snapshot"
    assert saved["snapshot_match_count"] == 1
    assert saved["snapshot_sha256"] == evidence_hash(result["snapshot"])
    assert "query" not in saved and "snapshot" not in saved
    assert query.encode() not in body and b"synthetic-secret" not in body
    assert surface.calls == []


def _execute_and_verify(surface, sessions, run, step, context):
    call = ToolCall(
        step_id=step.step_id,
        node_id=step.node_id,
        tool_id=step.tool_id,
        action=step.action,
        params=step.params,
        metadata={"idempotency_key": context["idempotency_key"]},
    )
    run.tool_calls.append(call)
    freeze_verification_contract(
        run, step, call, get_tool_action_spec(step.tool_id, step.action), context
    )
    surface.repository.save(run)
    execution = _claim(sessions, run)
    with guard.worker_claim_scope(surface.repository, execution, "surface-worker"):
        result = AgentToolExecutor().execute_with_deadline(
            step, runtime_context=context, deadline_monotonic=time.monotonic() + 60
        )
        assert result.get("success") is True and result["verified"] is True, result
        replay = AgentToolExecutor().execute_with_deadline(
            step, runtime_context=context, deadline_monotonic=time.monotonic() + 60
        )
    assert replay.get("success") is True and replay["verified"] is True, replay
    step.output = call.output = result
    bind_execution_receipt(call)
    for _ in range(2):
        report = verify_step_result(run=run, step=step, call=call, context=context)
        assert report["accepted"] is True, report
        assert report["checks"][-1]["evidence"]["business_effect_verified"] is False
    assert result["run_id"] == replay["run_id"] == run.run_id
    assert result["artifacts"] == replay["artifacts"]
    assert surface.calls == []  # The parent's mocked runtime never supplied the receipt.
    return result


def test_direct_attachment_is_bound_to_approved_run_and_read_back(
    surface, sessions, website, browser_executable, monkeypatch
):
    origin, state = website
    monkeypatch.setenv("XCAGI_BROWSER_ALLOWED_ORIGINS", json.dumps({"7": [origin]}))
    if browser_executable:
        monkeypatch.setenv("XCAGI_BROWSER_EXECUTABLE", browser_executable)
    path = "/named-a?synthetic_signature=must-not-appear"
    run, step, context = surface.task(params={"url": origin + path, "direct_attachment": True})
    result = _execute_and_verify(surface, sessions, run, step, context)
    assert state["requests"].count(path) == 1
    attachment, receipt = result["artifacts"]
    content = artifact_files.read_verified_run_file(run.run_id, attachment)
    assert content == b"same report"
    assert attachment["metadata"]["call_id"] == run.tool_calls[-1].call_id
    assert attachment["metadata"]["step_id"] == step.step_id
    assert attachment["metadata"]["tenant_id"] == "7"
    saved = artifact_files.read_verified_run_file(run.run_id, receipt)
    assert b"must-not-appear" not in saved
    assert result["downloads"] == [
        {
            "source": "direct_attachment",
            "display_name": "report-a.txt",
            "artifact_id": attachment["artifact_id"],
            "size_bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }
    ]
    assert json.loads(saved)["downloads"] == result["downloads"]


@pytest.mark.parametrize("expected", [True, False])
def test_approved_computer_browser_checks_real_control(
    website, browser_executable, agent_setup, monkeypatch, expected
):
    from app.application.computer_use import ComputerUseService
    from app.domain.browser_receipt import evidence_hash

    origin, state = website
    monkeypatch.setenv("XCAGI_COMPUTER_USE_ALLOWED_ORIGINS", json.dumps([origin]))
    if browser_executable:
        monkeypatch.setenv("XCAGI_COMPUTER_USE_BROWSER_EXECUTABLE", browser_executable)
    agent, _, actor = agent_setup
    target = {"label": "Accept"}
    params = {
        "request_id": "checked-control",
        "target": "browser",
        "steps": [
            {"action": "navigate", "url": origin},
            {"action": "check", "target": target, "checked": not expected},
            {"action": "check", "target": target, "checked": expected},
            {"action": "click", "target": {"role": "button", "name": "Submit"}},
        ],
        "verification": {
            "kind": "checked",
            "target": {"label": "Recorded selection"},
            "expected": expected,
        },
    }
    waiting = request_desktop_effect(agent, actor, params)
    assert state["submissions"] == []
    completed = agent.continue_run(
        waiting.run_id, approved_by="reviewer", approved_step_id=waiting.steps[0].step_id
    )
    assert completed.status == "completed", completed.error
    call = completed.tool_calls[0]
    contract = call.metadata["verification_contract"]["surface_acceptance"]
    assert contract["assertion"]["kind"] == "checked"
    assert contract["assertion"]["expected"] is expected
    assert call.metadata["verification"]["accepted"] is True

    original = ComputerUseService().invoke(
        "computer_result", {"request_id": "checked-control"}, actor
    )
    receipt = original["verification"]
    assert receipt["assertion_sha256"] == evidence_hash(contract["assertion"])
    assert receipt["observed_sha256"] == receipt["expected_sha256"] == evidence_hash(expected)
    assert contract["frozen_at"] <= receipt["observed_at"]
    assert [row["accepted"] for row in state["submissions"]] == [expected]


def _work_order_steps(locator_key, value_key):
    return [
        {"action": "hover", locator_key: {"role": "button", "name": "Work orders"}},
        {"action": "click", locator_key: {"role": "button", "name": "Open work list"}},
        {"action": "dblclick", locator_key: {"role": "cell", "name": "Draft"}},
        {"action": "fill", locator_key: {"label": "Status"}, value_key: "Reviewed"},
        {"action": "click", locator_key: {"role": "button", "name": "Save work order"}},
    ]


def test_approved_computer_edits_work_order(website, browser_executable, agent_setup, monkeypatch):
    from app.application.computer_use import ComputerUseService
    from app.domain.browser_receipt import evidence_hash

    origin, state = website
    monkeypatch.setenv("XCAGI_COMPUTER_USE_ALLOWED_ORIGINS", json.dumps([origin]))
    if browser_executable:
        monkeypatch.setenv("XCAGI_COMPUTER_USE_BROWSER_EXECUTABLE", browser_executable)
    agent, _, actor = agent_setup
    params = {
        "request_id": "work-order-edit",
        "target": "browser",
        "steps": [
            {"action": "navigate", "url": origin + "/work-orders"},
            *_work_order_steps("target", "text"),
        ],
        "verification": {
            "kind": "text",
            "target": {"selector": "#receipt"},
            "expected": "WO-42: Reviewed",
        },
    }
    waiting = request_desktop_effect(agent, actor, params)
    assert state["requests"] == []
    completed = agent.continue_run(
        waiting.run_id, approved_by="reviewer", approved_step_id=waiting.steps[0].step_id
    )
    assert completed.status == "completed", completed.error
    assert completed.tool_calls[0].metadata["verification"]["accepted"] is True
    original = ComputerUseService().invoke(
        "computer_result", {"request_id": params["request_id"]}, actor
    )
    receipt = original["verification"]
    assert receipt["assertion_sha256"] == evidence_hash(params["verification"])
    assert (
        receipt["observed_sha256"] == receipt["expected_sha256"] == evidence_hash("WO-42: Reviewed")
    )
    assert state["submissions"] == [{"order": "WO-42", "status": "Reviewed"}]
    assert state["requests"].count("/work-orders/WO-42") == 1


def test_approved_browser_edits_work_order(
    surface, sessions, website, browser_executable, monkeypatch
):
    origin, state = website
    monkeypatch.setenv("XCAGI_BROWSER_ALLOWED_ORIGINS", json.dumps({"7": [origin]}))
    if browser_executable:
        monkeypatch.setenv("XCAGI_BROWSER_EXECUTABLE", browser_executable)
    run, step, context = surface.task(
        params={
            "url": origin + "/work-orders",
            "steps": _work_order_steps("locator", "value"),
            "verify": [
                {"kind": "text", "locator": {"selector": "#receipt"}, "expected": "WO-42: Reviewed"}
            ],
        }
    )
    result = _execute_and_verify(surface, sessions, run, step, context)
    assert result["verification"][0]["status"] == "passed"
    assert state["submissions"] == [{"order": "WO-42", "status": "Reviewed"}]
    assert state["requests"].count("/work-orders/WO-42") == 1
