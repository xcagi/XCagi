"""Intermediate files are projected from verified original child receipts."""
from __future__ import annotations

from copy import deepcopy

import pytest

from app.application.agent_orchestrator.run_models import AgentArtifact, AgentRun
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest
from app.infrastructure.xiaox.receipts import intermediate_artifacts


def _fixture():
    parent = AgentRun(user_id="7", message="multi-step", run_id="parent", status="running")
    child = AgentRun(
        user_id="7",
        message="file",
        run_id="child",
        status="completed",
        metadata={"runtime_context": {"parent_run_id": parent.run_id}},
    )
    digest = "a" * 64
    artifact = AgentArtifact(
        artifact_id="file1",
        artifact_type="file",
        name="report.xlsx",
        uri="/api/agent/runs/child/artifacts/file1",
        metadata={"sha256": digest},
    )
    child.artifacts.append(artifact)
    call = {"tool_id": "excel", "action": "export", "params": {}}
    row = {
        **call,
        "state": "completed",
        "child_run_id": child.run_id,
        "child_task_id": "task1",
        "fingerprint": canonical_digest(call),
        "receipt": {
            "run_id": child.run_id,
            "task_id": "task1",
            "status": "completed",
            "success": True,
            "verified": True,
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
                                    "run_id": child.run_id,
                                    "artifact_id": artifact.artifact_id,
                                    "sha256": digest,
                                },
                            }
                        ],
                    }
                ],
            },
            "artifacts": [artifact.to_dict()],
        },
    }
    parent.metadata["xiaox_runtime"] = {"calls": {"one": deepcopy(row), "alias": deepcopy(row)}}
    return parent, child


def test_running_parent_exposes_only_one_verified_child_file():
    parent, child = _fixture()
    read = {child.run_id: child}.get
    files = intermediate_artifacts(parent, read)
    assert len(files) == 1
    assert files[0]["run_id"] == child.run_id
    assert files[0]["metadata"]["sha256"] == "a" * 64
    assert parent.status == "running"
    assert not parent.final_output


@pytest.mark.parametrize("reverse", [False, True])
def test_failed_task_keeps_other_files_when_two_receipts_disagree(reverse):
    parent, child = _fixture()
    parent.status = "failed"
    first, alias = parent.metadata["xiaox_runtime"]["calls"].values()
    sibling = deepcopy(child.artifacts[0])
    sibling.artifact_id = "file2"
    sibling.uri = f"/api/agent/runs/{child.run_id}/artifacts/file2"
    sibling.name = "second.xlsx"
    child.artifacts.append(sibling)
    original = first["receipt"]
    original["artifacts"].append(sibling.to_dict())
    checks = original["verification"]["steps"][0]["checks"]
    extra_check = deepcopy(checks[0])
    extra_check["evidence"]["artifact_id"] = sibling.artifact_id
    checks.append(extra_check)
    other = alias["receipt"]
    other["artifacts"][0]["metadata"]["sha256"] = "b" * 64
    other["verification"]["steps"][0]["checks"][0]["evidence"]["sha256"] = "b" * 64
    parent.metadata["xiaox_runtime"]["calls"] = (
        {"alias": alias, "first": first} if reverse else {"first": first, "alias": alias}
    )
    files = intermediate_artifacts(parent, {child.run_id: child}.get)
    assert [file["artifact_id"] for file in files] == ["file2"]


@pytest.mark.parametrize("level", ["summary", "step"])
def test_future_verifier_protocol_cannot_release_intermediate_files(level):
    parent, child = _fixture()
    for row in parent.metadata["xiaox_runtime"]["calls"].values():
        report = row["receipt"]["verification"]
        target = report if level == "summary" else report["steps"][0]
        target["protocol"] = "xcagi.result-verification.v2"
    assert intermediate_artifacts(parent, {child.run_id: child}.get) == []


def test_foreign_child_unverified_receipt_and_changed_digest_are_withheld():
    parent, child = _fixture()
    read = {child.run_id: child}.get
    child.user_id = "8"
    assert intermediate_artifacts(parent, read) == []
    child.user_id = "7"
    child.metadata["runtime_context"]["parent_run_id"] = "foreign"
    assert intermediate_artifacts(parent, read) == []
    child.metadata["runtime_context"]["parent_run_id"] = parent.run_id
    child.artifacts[0].metadata["sha256"] = "b" * 64
    assert intermediate_artifacts(parent, read) == []
    child.artifacts[0].metadata["sha256"] = "a" * 64
    for row in parent.metadata["xiaox_runtime"]["calls"].values():
        row["receipt"]["verified"] = False
    assert intermediate_artifacts(parent, read) == []


def test_queued_history_replays_partial_files_only_in_original_scope(monkeypatch):
    import json
    from types import SimpleNamespace

    from app.application.ai_chat.conversation_history import restore_runtime_history_files
    from app.application.ai_chat.dialogue_memory import conversation_key
    from app.domain.conversation.client_metadata import strip_client_recall_binding

    parent, child = _fixture()
    context = {
        "local_user_id": 7,
        "tenant_id": "12",
        "mod_id": "office",
        "session_id": "original",
        "_conversation_revision": 2,
    }
    parent.metadata.update(runtime_type="xiaox", runtime_context=context.copy())
    child.metadata["runtime_context"]["tenant_id"] = "12"
    key = canonical_digest({"turn_id": "turn", "owner": "7"})
    parent.metadata["_xiaox_queued_request"] = {"request_key": key}
    parent.metadata["runtime_requests"] = {key: {"turn_id": "turn", "state": "queued"}}
    repository = SimpleNamespace(get={parent.run_id: parent, child.run_id: child}.get)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.run_repository.get_agent_run_repository",
        lambda: repository,
    )
    binding = {"run_id": parent.run_id, "turn_id": "turn", "conversation_id": "original"}
    metadata = {
        "business_harness": {
            **binding,
            "recall_bound": True,
            "queued_reply": True,
            "conversation_key": conversation_key(context),
        },
        "summary": {**binding, "status": "queued", "action": "runtime_reply"},
        "ui": {"intermediateArtifacts": [{"uri": "forged"}]},
    }
    original = {
        "role": "assistant",
        "content": "原任务仍在执行",
        "metadata": json.dumps(metadata),
    }
    assert "intermediateArtifacts" not in json.loads(
        strip_client_recall_binding(original["metadata"])
    )["ui"]

    def replay(scope):
        page = {"messages": [deepcopy(original)]}
        restore_runtime_history_files(page, scope)
        row = page["messages"][0]
        assert row["content"] == original["content"]
        restored = json.loads(row["metadata"])
        assert restored["summary"]["status"] == "queued"
        assert "outputArtifacts" not in restored["ui"]
        return restored["ui"].get("intermediateArtifacts", [])

    assert replay(context) == intermediate_artifacts(parent, repository.get)
    assert len(replay(context)) == 1
    assert replay({**context, "tenant_id": "13"}) == []
    assert replay({**context, "_conversation_revision": 3}) == []
    parent.metadata["_xiaox_queued_request"]["request_key"] = "new-turn"
    assert replay(context) == []
