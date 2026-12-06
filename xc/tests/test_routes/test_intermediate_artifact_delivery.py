"""Intermediate files are projected from verified original child receipts."""
from __future__ import annotations

from copy import deepcopy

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
