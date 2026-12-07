from __future__ import annotations

import copy
from typing import TYPE_CHECKING, Any

from app.application.agent_orchestrator.run_models import AgentRun, AgentStep, ToolCall, artifact_from_dict
from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest as canonical_hash
from app.domain.task_lifecycle.results import execution_result_envelopes


class ArtifactAttachmentMixin:
    """Attach tool artifacts to a run and maintain its artifact metadata."""

    if TYPE_CHECKING:
        _can_auto_execute: Any
        _ingest_artifact_to_dataset: Any

    def _attach_artifacts_from_payload(
        self,
        run: AgentRun,
        payload: dict[str, Any],
        *,
        source: str,
        extra_metadata: dict[str, Any] | None = None,
    ) -> None:
        artifacts = payload.get("artifacts")
        if artifacts is None:
            artifacts = payload.get("artifact")
        if isinstance(artifacts, dict):
            artifact_items = [artifacts]
        elif isinstance(artifacts, list):
            artifact_items = [item for item in artifacts if isinstance(item, dict)]
        else:
            artifact_items = []

        for item in artifact_items:
            artifact = artifact_from_dict(item)
            if not artifact.artifact_type:
                continue
            artifact.source = source if source == "plan.metadata" else artifact.source or source
            if extra_metadata:
                merged_metadata = dict(artifact.metadata or {})
                merged_metadata.update(extra_metadata)
                artifact.metadata = merged_metadata
            # Tools perform authorized writes themselves. Attaching their output
            # must neither repeat that write nor infer a new knowledge operation.
            artifact.metadata = {**artifact.metadata, "skip_dataset_ingest": True}
            run.artifacts.append(artifact)
            run.add_event(
                "artifact.attached",
                f"Artifact 已附加: {artifact.artifact_type}",
                {
                    "artifact_id": artifact.artifact_id,
                    "artifact_type": artifact.artifact_type,
                    "name": artifact.name,
                    "source": artifact.source,
                },
            )
        if artifact_items:
            self._refresh_artifact_metadata(run)

    def _ingest_confirmed_plan_artifacts(self, run: AgentRun) -> None:
        if run.status != "completed":
            return
        # Old persisted plans may still carry deferred ingestion markers. An
        # unrelated business approval must not grant knowledge-write authority.
        for artifact in run.artifacts:
            if artifact.metadata.get("dataset_ingest_pending_step_ids"):
                artifact.metadata.pop("dataset_ingest_pending_step_ids")
                artifact.metadata["skip_dataset_ingest"] = True

    @staticmethod
    def _refresh_artifact_metadata(run: AgentRun) -> None:
        run.metadata["artifact_count"] = len(run.artifacts)


def _declared_files(output: dict[str, Any]) -> list[dict[str, Any]]:
    files = []
    for envelope in execution_result_envelopes(output):
        for key in ("artifacts", "artifact"):
            declared = envelope.get(key)
            for item in declared if isinstance(declared, list) else [declared]:
                if isinstance(item, dict) and item.get("artifact_type") in {
                    "file",
                    "office_document",
                }:
                    files.append(item)
    return files


def _files_have_evidence(output: dict[str, Any], checks: list[dict[str, Any]]) -> bool:
    for artifact in _declared_files(output):
        metadata = artifact.get("metadata") or {}
        if (
            not isinstance(metadata, dict)
            or not artifact.get("artifact_id")
            or not metadata.get("sha256")
        ):
            return False
        if not any(
            isinstance(check, dict)
            and check.get("status") == "passed"
            and check.get("source") == "run_artifact"
            and isinstance(check.get("evidence"), dict)
            and check["evidence"].get("artifact_id") == artifact["artifact_id"]
            and check["evidence"].get("sha256") == metadata["sha256"]
            for check in checks
        ):
            return False
    return True


def restore_artifact_projection(run: AgentRun, step: AgentStep, call: ToolCall, attach_artifacts=None) -> None:
    """Attach remaining original artifacts after their caller has verified the outcome."""
    attach = attach_artifacts or ArtifactAttachmentMixin()._attach_artifacts_from_payload
    artifacts = call.output.get("artifacts", call.output.get("artifact"))
    items = (
        artifacts
        if isinstance(artifacts, list)
        else [artifacts]
        if isinstance(artifacts, dict)
        else []
    )
    known = {artifact.artifact_id for artifact in run.artifacts}
    pending = []
    for index, raw in enumerate(items):
        if not isinstance(raw, dict):
            continue
        item = copy.deepcopy(raw)
        if not item.get("artifact_id"):
            if item.get("artifact_type") in {"file", "office_document"}:
                continue
            item["artifact_id"] = "view_" + canonical_hash([call.call_id, index, item])[:32]
        if item["artifact_id"] not in known:
            pending.append(item)
            known.add(item["artifact_id"])
    if pending:
        attach(
            run,
            {"artifacts": pending},
            source=f"{step.tool_id}.{step.action}",
            extra_metadata={"step_id": step.step_id, "call_id": call.call_id},
        )
