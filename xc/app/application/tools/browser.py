"""Playwright adapter using the existing Agent authority, ledger and artifact store."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import tempfile
import time
from collections import Counter
from pathlib import Path

from pydantic import ValidationError

from app.application.tools.surface_authority import require_surface_authority
from app.domain.browser_contract import UnsupportedDownloadCount, parse_browser_plan
from app.domain.browser_policy import canonical_origin
from app.domain.browser_receipt import download_display_name, mark_delivery_incomplete
from app.utils.operational_errors import RECOVERABLE_ERRORS

MAX_ARTIFACT_BYTES = 25 * 1024 * 1024


class _UploadArtifactUnavailable(Exception):
    """The original upload could not be read before browser execution started."""


def allowed_origins(tenant_id: str) -> frozenset[str]:
    """Operator policy is per tenant, never supplied by the model or webpage."""
    policy = json.loads(os.environ.get("XCAGI_BROWSER_ALLOWED_ORIGINS", "{}"))
    raw = policy.get(tenant_id, []) if isinstance(policy, dict) else []
    if not isinstance(raw, list) or not raw:
        raise ValueError("browser sites are not configured for this tenant")
    return frozenset(canonical_origin(item, configured=True) for item in raw)


def _uploads(plan: dict, owner_id: int, tenant_id: str) -> None:
    from app.application.agent_orchestrator.artifact_files import (
        artifact_path,
        read_verified_run_file,
    )
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository

    total = 0
    for step in plan.get("steps", []):
        if step["action"] != "upload":
            continue
        files = []
        for reference in step["files"]:
            run = get_agent_run_repository().get(reference["run_id"])
            context = run.metadata.get("runtime_context", {}) if run else {}
            if (
                run is None
                or str(context.get("user_id") or "") != str(owner_id)
                or str(context.get("tenant_id") or "") != tenant_id
            ):
                raise PermissionError("upload artifact belongs to another account or tenant")
            artifact = next(
                (a for a in run.artifacts if a.artifact_id == reference["artifact_id"]), None
            )
            if artifact is None or artifact.artifact_type != "file":
                raise ValueError("upload artifact is not available")
            if (
                artifact_path(run.run_id, artifact.artifact_id).stat().st_size
                > MAX_ARTIFACT_BYTES - total
            ):
                raise ValueError("browser upload limit exceeded")
            content = read_verified_run_file(run.run_id, artifact.to_dict())
            total += len(content)
            if total > MAX_ARTIFACT_BYTES:
                raise ValueError("browser upload limit exceeded")
            files.append(
                {"name": artifact.name, "mime_type": artifact.mime_type, "buffer": content}
            )
        step["files"] = files


def _persist_artifacts(
    result: dict,
    root: Path,
    run_id: str,
    owner_id: int,
    tenant_id: str,
    binding: dict | None = None,
    *,
    expected_download_steps: dict[int, str] | None = None,
    direct_attachment: bool = False,
) -> None:
    from app.application.agent_orchestrator.artifact_files import (
        RUN_FILE_MIME_TYPES,
        read_verified_run_file,
        store_run_file,
    )

    persisted: list[dict] = []
    binding = binding or {}

    def store(content: bytes, name: str) -> dict:
        artifact = store_run_file(
            run_id, content, name=name, owner_user_id=owner_id, tenant_id=tenant_id
        )
        artifact["metadata"].update(
            run_id=run_id,
            owner_user_id=str(owner_id),
            tenant_id=tenant_id,
            step_id=binding.get("step_id"),
            call_id=binding.get("call_id"),
            params_sha256=binding.get("input_sha256"),
        )
        return artifact

    expected_download_steps = expected_download_steps or {}
    unsaved = []
    # Only this host's verified storage readback can attest delivered downloads.
    result.pop("downloads", None)
    total_bytes = 0
    artifacts = result.pop("artifacts", [])
    events = [item["download"] for item in artifacts if item.get("download") is not None]
    # Decide attribution before publishing any file, including the first event.
    # Multiple observations for a single approved action have no confirmed winner.
    ambiguous_single = (direct_attachment or len(expected_download_steps) == 1) and len(events) > 1
    events_per_step = Counter(
        event["step_index"]
        for event in events
        if isinstance(event, dict) and type(event.get("step_index")) is int
    )
    for item in artifacts:
        evidence: dict = {"name": Path(item["name"]).name, "status": "not_saved"}
        error_code = "browser_artifact_invalid"
        try:
            download = item.get("download")
            if download is not None and ambiguous_single:
                raise ValueError("ambiguous download events for one approved action")
            if direct_attachment:
                if not isinstance(download, dict) or download.get("source") != "direct_attachment":
                    raise ValueError("expected a direct navigation attachment")
                evidence["download"] = {
                    "source": "direct_attachment",
                    "display_name": download_display_name(
                        download.get("display_name"), evidence["name"]
                    ),
                }
            elif download is not None:
                steps = result.get("steps", [])
                index = download.get("step_index") if isinstance(download, dict) else None
                if (
                    type(index) is not int
                    or not 0 <= index < len(steps)
                    or steps[index].get("index") != index
                    or steps[index].get("action") != "download"
                    or download.get("tab") != steps[index].get("tab", "main")
                    or index not in expected_download_steps
                    or expected_download_steps[index] != download.get("tab")
                    or events_per_step[index] != 1
                ):
                    raise ValueError("download event does not match its original step")
                evidence["download"] = {
                    "step_index": index,
                    "tab": steps[index].get("tab", "main"),
                    "display_name": download_display_name(
                        download.get("display_name"), evidence["name"]
                    ),
                }
            path = Path(item["path"])
            if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
                raise ValueError("browser artifact is outside its task directory")
            size = item.get("size")
            if (
                type(size) is not int
                or not 0 < size <= MAX_ARTIFACT_BYTES - total_bytes
                or not path.is_file()
                or path.stat().st_size != size
                or path.name != item["name"]
            ):
                raise ValueError("browser artifact size or name is invalid")
            content = path.read_bytes()
            if len(content) != size or hashlib.sha256(content).hexdigest() != item["sha256"]:
                raise ValueError("browser artifact checksum mismatch")
            total_bytes += size
            evidence.update(sha256=item["sha256"], size_bytes=len(content))
            if Path(item["name"]).suffix.lower() not in RUN_FILE_MIME_TYPES:
                error_code = "browser_artifact_format_unsupported"
                raise ValueError("unsupported run file format")
            error_code = "browser_artifact_storage_failed"
            artifact = store(content, item["name"])
            if download is not None and read_verified_run_file(run_id, artifact) != content:
                raise ValueError("stored attachment readback mismatch")
            if download is not None:
                # One content-addressed artifact can belong to several download actions.
                if not any(a["artifact_id"] == artifact["artifact_id"] for a in persisted):
                    persisted.append(artifact)
                result.setdefault("downloads", []).append(
                    {
                        **evidence["download"],
                        "artifact_id": artifact["artifact_id"],
                        "sha256": item["sha256"],
                        "size_bytes": len(content),
                    }
                )
            else:
                persisted.append(artifact)
        except RECOVERABLE_ERRORS:
            unsaved.append({**evidence, "error_code": error_code})
    if direct_attachment and result.get("success") and len(result.get("downloads", [])) != 1:
        mark_delivery_incomplete(result, "browser_attachment_unconfirmed")
    if (
        not direct_attachment
        and result.get("success")
        and sorted((d["step_index"], d["tab"]) for d in result.get("downloads", []))
        != sorted(expected_download_steps.items())
    ):
        mark_delivery_incomplete(result, "browser_attachment_unconfirmed")
    result["artifacts"] = persisted
    if unsaved:
        result["unsaved_artifacts"] = unsaved
        mark_delivery_incomplete(result, "browser_artifact_persistence_failed")
    if direct_attachment and not result.get("success"):
        result["verified"] = False
    # An attachment failure must not discard evidence of completed browser effects.
    receipt = {k: v for k, v in result.items() if k not in {"artifacts", "snapshot"}}
    from app.domain.browser_receipt import evidence_hash

    receipt.update(run_id=run_id, artifacts=persisted, binding=binding)
    if "snapshot" in result:
        receipt["snapshot_sha256"] = evidence_hash(result["snapshot"])
    try:
        persisted.append(
            store(
                json.dumps(receipt, ensure_ascii=False, allow_nan=False).encode(),
                "browser-receipt.json",
            )
        )
    except RECOVERABLE_ERRORS:
        mark_delivery_incomplete(result, "browser_receipt_persistence_failed")
        if direct_attachment:
            result["verified"] = False


def execute_browser(action: str, params: dict, context: dict) -> dict:
    if action not in {"observe", "execute"}:
        return {"success": False, "error_code": "browser_action_unknown"}
    try:
        request = parse_browser_plan(action, params)
        actor, run = require_surface_authority(
            "browser", action, params, context, approval_required=action == "execute"
        )
        origins = allowed_origins(str(context["tenant_id"]))
        from app.application.tool_execution_deadline import remaining_invocation_seconds
        from app.infrastructure.browser.runtime import execute_browser_plan

        plan = request.model_dump(exclude_none=True)
        plan["observe"] = action == "observe"
        try:
            _uploads(plan, int(actor.id), str(context["tenant_id"]))
        except PermissionError:
            raise
        except OSError as exc:
            raise _UploadArtifactUnavailable from exc
    except _UploadArtifactUnavailable:
        return {
            "success": False,
            "error_code": "browser_upload_artifact_unavailable",
            "execution_status": "not_started",
            "retryable": False,
            "message": "原上传附件或其存储暂时无法读取，本次浏览器操作未执行；请核对并补齐附件后重新发起。",
        }
    except UnsupportedDownloadCount as exc:
        return {
            "success": False,
            "error_code": "browser_multi_download_unsupported",
            "execution_status": "not_started",
            "retryable": False,
            "message": str(exc),
        }
    except (ValidationError, ValueError, PermissionError, ImportError):
        return {
            "success": False,
            "error_code": "browser_not_authorized_or_configured",
            "execution_status": "not_started",
            "retryable": False,
            "message": "浏览器任务的参数、身份、审批或站点配置未通过校验，未执行。",
        }

    def recheck_upload(index: int) -> None:
        step = request.steps[index].model_dump(exclude_none=True)
        tenant_id = str(context["tenant_id"])
        if canonical_origin(step["chooser_origin"], configured=True) not in allowed_origins(
            tenant_id
        ):
            raise PermissionError("upload destination is no longer approved")
        _uploads({"steps": [step]}, int(actor.id), tenant_id)
        if step["files"] != plan["steps"][index]["files"]:
            raise PermissionError("upload artifact changed after approval")

    def recheck_authority() -> None:
        require_surface_authority(
            "browser", action, params, context, approval_required=action == "execute"
        )

    try:
        budget = remaining_invocation_seconds(120.0)
        if budget <= 0:
            raise TimeoutError("browser deadline expired")
        with tempfile.TemporaryDirectory(prefix="xcagi-browser-") as temporary:
            root = Path(temporary)
            result = asyncio.run(
                execute_browser_plan(
                    plan,
                    artifact_dir=root,
                    allowed_origins=origins,
                    deadline_monotonic=time.monotonic() + budget,
                    executable_path=os.environ.get("XCAGI_BROWSER_EXECUTABLE") or None,
                    before_action=recheck_authority,
                    **(
                        {"recheck_upload": recheck_upload}
                        if any("chooser_origin" in step for step in plan.get("steps", []))
                        else {}
                    ),
                )
            )
            from app.application.agent_orchestrator.verification_surface import (
                execution_surface_binding,
            )

            if plan.get("direct_attachment") and result["success"]:
                recheck_authority()
            _persist_artifacts(
                result,
                root,
                run.run_id,
                int(actor.id),
                str(context["tenant_id"]),
                execution_surface_binding(run, params, context),
                direct_attachment=plan.get("direct_attachment") is True,
                expected_download_steps={
                    index: step.get("tab", "main")
                    for index, step in enumerate(plan.get("steps", []))
                    if step["action"] == "download"
                },
            )
        return {**result, "run_id": run.run_id, "untrusted_page_content": True}
    except RECOVERABLE_ERRORS:
        return {
            "success": False,
            "error_code": "browser_execution_or_receipt_failed",
            "run_id": run.run_id,
            "outcome": "unknown",
            "retryable": False,
            "reconciliation_required": True,
            "message": "浏览器执行或产物回执未确认，必须核对原任务后再继续。",
        }
