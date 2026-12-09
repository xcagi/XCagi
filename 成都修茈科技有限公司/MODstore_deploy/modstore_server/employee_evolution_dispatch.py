"""Retain approved evolution candidates for the management host's curator skill."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import zipfile
from pathlib import Path
from typing import Any, cast
from uuid import NAMESPACE_URL, uuid5

from modman.archive_import import MAX_FILES, MAX_MANIFEST_BYTES
from modman.manifest_util import validate_manifest_dict
from modstore_server.customer_service_tools import json_dumps, json_loads
from modstore_server.models import (
    EmployeeEvolutionRecord,
    EmployeeExecutionMetric,
    EmployeeSuggestion,
    User,
    get_session_factory,
)
from modstore_server.operational_errors import RECOVERABLE_ERRORS
from modstore_server.retort_evolution import run_lock

_CURATOR = "employee-pack-curator"
_SIGNATURE_MEMBER = "META-INF/signature.json"
_MAX_ARTIFACT_BYTES = 32 * 1024 * 1024
_CANDIDATE_DENIAL_CODES = (
    "employee_pack_source_integrity_failed",
    "invalid_employee_pack_archive",
    "employee_pack_identity_mismatch",
    "invalid_prompt_change",
    "employee_pack_baseline_changed",
    "employee_pack_prompt_shape_unsupported",
    "employee_pack_structured_prompt_changed",
    "invalid_candidate_manifest",
    "curator_management_contract_unavailable",
    "installed_pack_archive_unavailable",
    "candidate_archive_readback_failed",
)


class CuratorCandidateDenied(ValueError):
    """Safe, stable failure reason for an approved application's inputs."""


def _candidate_archive(
    source: Path, expected_sha: str, record: EmployeeEvolutionRecord
) -> tuple[bytes, dict]:
    from modstore_server.employee_runtime import parse_employee_config_v2

    with source.open("rb") as handle:
        original = handle.read(_MAX_ARTIFACT_BYTES + 1)
    if len(original) > _MAX_ARTIFACT_BYTES or hashlib.sha256(original).hexdigest() != expected_sha:
        raise CuratorCandidateDenied("employee_pack_source_integrity_failed")
    entry = f"{record.employee_id}/manifest.json"
    with zipfile.ZipFile(io.BytesIO(original)) as current:
        names = current.namelist()
        if (
            len(names) != len(set(names))
            or len(names) > MAX_FILES
            or sum(info.file_size for info in current.infolist()) > _MAX_ARTIFACT_BYTES
            or [
                name
                for name in names
                if name == "manifest.json"
                or name.count("/") == 1
                and name.endswith("/manifest.json")
            ]
            != [entry]
            or current.getinfo(entry).file_size > MAX_MANIFEST_BYTES
        ):
            raise CuratorCandidateDenied("invalid_employee_pack_archive")
        manifest = json.loads(current.read(entry))
        if not isinstance(manifest, dict) or manifest.get("id") != record.employee_id:
            raise CuratorCandidateDenied("employee_pack_identity_mismatch")
        cognition = manifest.get("employee_config_v2", {}).get("cognition", {})
        agent = cognition.get("agent")
        legacy = not isinstance(agent, dict)
        prompt_field = cognition if legacy else agent
        before, after = str(record.prompt_before or ""), str(record.prompt_after or "")
        if not before or not after or before == after:
            raise CuratorCandidateDenied("invalid_prompt_change")
        normalized = str(
            parse_employee_config_v2(manifest)
            .get("cognition", {})
            .get("agent", {})
            .get("system_prompt")
            or ""
        ).strip()
        if normalized[:30000] != before:
            raise CuratorCandidateDenied("employee_pack_baseline_changed")
        raw_prompt = str(prompt_field.get("system_prompt") or "").strip()
        if raw_prompt and not normalized.endswith(raw_prompt):
            raise CuratorCandidateDenied("employee_pack_prompt_shape_unsupported")
        prefix = normalized[: -len(raw_prompt)] if raw_prompt else ""
        if prefix and not after.startswith(prefix):
            raise CuratorCandidateDenied("employee_pack_structured_prompt_changed")
        if legacy:
            translated = parse_employee_config_v2(manifest).get("cognition", {})
            cognition.clear()
            cognition.update(translated)
            prompt_field = cognition["agent"]
        prompt_field["system_prompt"] = after[len(prefix) :]
        result_prompt = str(
            parse_employee_config_v2(manifest)
            .get("cognition", {})
            .get("agent", {})
            .get("system_prompt")
            or ""
        ).strip()
        if result_prompt != after:
            raise CuratorCandidateDenied("employee_pack_prompt_shape_unsupported")
        if validate_manifest_dict(manifest):
            raise CuratorCandidateDenied("invalid_candidate_manifest")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as staged:
            for member in current.infolist():
                # A previous signature covers the old manifest. Signing remains
                # part of the official release path.
                if member.filename.casefold() == _SIGNATURE_MEMBER.casefold():
                    continue
                # Copy each member without extracting paths or invoking archive code.
                staged.writestr(
                    member,
                    (
                        json_dumps(manifest).encode()
                        if member.filename == entry
                        else current.read(member)
                    ),
                )
    return buffer.getvalue(), manifest


def curator_dispatch_target() -> dict[str, str]:
    from modstore_server.duty_roster import MANAGEMENT_SKILL_OWNERS, is_planned_duty_employee_id

    owner = MANAGEMENT_SKILL_OWNERS.get(_CURATOR)
    if not owner or not is_planned_duty_employee_id(owner):
        raise CuratorCandidateDenied("curator_management_contract_unavailable")
    return {"employee_id": owner, "management_skill_id": _CURATOR}


def _receipt_id(suggestion_id: int) -> str:
    return str(uuid5(NAMESPACE_URL, f"xcmax:employee-evolution:{suggestion_id}"))


def _handoff_fields(suggestion, record, source_pack: dict, manifest: dict, digest: str) -> dict:
    from modstore_server.services.employee import handoff_digest

    target = curator_dispatch_target()
    source = {
        "kind": "employee_evolution",
        "suggestion_id": suggestion.id,
        "evolution_record_id": record.id,
        "approved_by_user_id": suggestion.approved_by_user_id,
        "approved_at": suggestion.approved_at.isoformat(),
        "original_target_employee_ids": json_loads(suggestion.target_employee_ids_json, []),
        "original_dispatch_refs": json_loads(suggestion.created_task_ids_json, []),
        "employee_id": record.employee_id,
        "source_sha256": source_pack["sha256"],
        "candidate_sha256": digest,
        "prompt_change_sha256": handoff_digest(
            {"prompt_before": record.prompt_before, "prompt_after": record.prompt_after}
        ),
    }
    task_id = f"employee-evolution-{suggestion.id}-{digest}"
    return {
        "ok": False,
        "status": "awaiting_host",
        "code": "management_dispatch_required",
        "suggestion_id": suggestion.id,
        "management_endpoint": "/api/agent/tasks",
        **target,
        "task_id": task_id,
        "source_record": source,
        "candidate_sha256": digest,
        "artifact_ref": f"retort-evidence/{_receipt_id(suggestion.id)}/{digest}.json",
        "signature_status": "awaiting_release_signature",
        "business_input_status": "review_source_before_submit",
        "host_task_fields": {
            "task_id": task_id,
            "tool_id": "employee",
            "action": "execute",
            "params": {
                "employee_id": target["employee_id"],
                "task": f"只读审计员工 {record.employee_id} 的获批进化候选包",
                "input": {
                    "management_skill_id": target["management_skill_id"],
                    "action": "audit_manifest",
                    "manifest": manifest,
                    "registry_record": {
                        "id": source_pack["pack_id"],
                        "version": source_pack["version"],
                    },
                    "management_source_ref": source,
                },
            },
            # This is a reviewable request, never a host actor or approval grant.
            "runtime_context": {"source": "admin_employee_workspace"},
        },
    }


def _pending_curator_handoff(suggestion, record, receipt: Any) -> dict[str, Any]:
    from modstore_server.infrastructure.private_asset_storage import require_private_directory
    from modstore_server.integrations.repository_packages import load_repository_module

    unverified = {"ok": False, "error": "curator_handoff_unverified"}
    if not isinstance(receipt, dict):
        return unverified
    digest = receipt.get("candidate_sha256")
    runtime = os.environ.get("MODSTORE_RUNTIME_DIR")
    if (
        not isinstance(digest, str)
        or len(digest) != 64
        or any(c not in "0123456789abcdef" for c in digest)
        or not runtime
        or receipt.get("artifact_ref")
        != f"retort-evidence/{_receipt_id(suggestion.id)}/{digest}.json"
    ):
        return unverified
    try:
        private = load_repository_module("retort_engine.secure_artifacts")
        artifact = private.read_private_json(
            require_private_directory(Path(runtime) / receipt["artifact_ref"]), allow_legacy=False
        )
        original = json.loads(base64.b64decode(artifact["files"]["receipt.json"]))
        candidate = base64.b64decode(artifact["files"]["candidate.xcemp"])
        with zipfile.ZipFile(io.BytesIO(candidate)) as package:
            manifest = json.loads(package.read(f"{record.employee_id}/manifest.json"))
        expected = _handoff_fields(suggestion, record, original["source_pack"], manifest, digest)
        if (
            artifact["artifact_digest"] != digest
            or hashlib.sha256(candidate).hexdigest() != digest
            or original["handoff"] != expected
            or receipt != {k: v for k, v in expected.items() if k != "host_task_fields"}
        ):
            return unverified
        return expected
    except RECOVERABLE_ERRORS:
        return unverified


def completed_curator_receipt(db, suggestion: EmployeeSuggestion) -> dict[str, Any]:
    from modstore_server.infrastructure.private_asset_storage import require_private_directory
    from modstore_server.integrations.repository_packages import load_repository_module

    payload = json_loads(cast(str | None, suggestion.payload_json), {})
    receipt = payload.get("curator_execution") if isinstance(payload, dict) else None
    unverified = {"ok": False, "error": "curator_receipt_unverified"}
    if not isinstance(receipt, dict):
        return unverified
    metric_id, digest = receipt.get("metric_id"), receipt.get("candidate_sha256")
    if (
        type(metric_id) is not int
        or json_loads(cast(str | None, suggestion.created_task_ids_json), []) != [metric_id]
        or not isinstance(digest, str)
        or len(digest) != 64
        or any(c not in "0123456789abcdef" for c in digest)
        or receipt.get("signature_status") != "awaiting_release_signature"
    ):
        return unverified
    metric = db.get(EmployeeExecutionMetric, metric_id)
    if (
        metric is None
        or metric.status != "success"
        or metric.employee_id != _CURATOR
        or metric.user_id != suggestion.approved_by_user_id
        or metric.task != f"employee-evolution:{suggestion.id}"
    ):
        return unverified
    path = f"retort-evidence/{_receipt_id(cast(int, suggestion.id))}/{digest}.json"
    runtime = os.environ.get("MODSTORE_RUNTIME_DIR")
    if not runtime or receipt.get("artifact_ref") != path:
        return unverified
    try:
        private = load_repository_module("retort_engine.secure_artifacts")
        artifact = private.read_private_json(
            require_private_directory(Path(runtime) / path), allow_legacy=False
        )
        original = json.loads(base64.b64decode(artifact["files"]["receipt.json"]))
        candidate = base64.b64decode(artifact["files"]["candidate.xcemp"])
        if (
            artifact["artifact_digest"] != digest
            or original["suggestion_id"] != suggestion.id
            or original["actor_user_id"] != metric.user_id
            or hashlib.sha256(candidate).hexdigest() != digest
        ):
            return unverified
    except RECOVERABLE_ERRORS:
        return unverified
    return {
        "ok": True,
        "suggestion_id": suggestion.id,
        "status": "done",
        "metric_id": metric_id,
        "candidate_sha256": digest,
        "artifact_ref": path,
        "signature_status": "awaiting_release_signature",
    }


def execute_approved_evolution(suggestion_id: int, *, prepare: bool = True) -> dict[str, Any]:
    """Prepare a private candidate; its formal curator runs only in the host's task."""
    from modstore_server.catalog_store import market_archive_path
    from modstore_server.employee_runtime import load_employee_pack_resolved
    from modstore_server.retort_github_workspace import _retain_artifact_files

    receipt_id = _receipt_id(suggestion_id)
    with run_lock(receipt_id), get_session_factory()() as db:
        suggestion = db.get(EmployeeSuggestion, suggestion_id, with_for_update=True)
        actor = (
            db.get(User, suggestion.approved_by_user_id)
            if suggestion and suggestion.approved_by_user_id
            else None
        )
        if (
            suggestion is None
            or suggestion.kind != "employee_evolution"
            or suggestion.source_employee_id != "evolution-engine"
            or suggestion.approved_at is None
            or actor is None
            or not actor.is_admin
            or actor.deleted_at is not None
            or suggestion.status not in {"approved", "dispatched", "awaiting_host", "done"}
        ):
            return {"ok": False, "error": "curator_approval_required"}
        if suggestion.status == "done":
            if not prepare:
                return {"ok": False, "error": "curator_handoff_not_pending"}
            return completed_curator_receipt(db, suggestion)
        target = curator_dispatch_target()
        record = (
            db.query(EmployeeEvolutionRecord)
            .filter(EmployeeEvolutionRecord.created_suggestion_id == suggestion_id)
            .one_or_none()
        )
        payload = json_loads(cast(str | None, suggestion.payload_json), {})
        targets = json_loads(cast(str | None, suggestion.target_employee_ids_json), [])
        if targets != [_CURATOR] and (
            targets != [target["employee_id"]]
            or not isinstance(payload, dict)
            or payload.get("management_skill_id") != _CURATOR
        ):
            return {"ok": False, "error": "curator_approval_required"}
        if isinstance(payload, dict) and payload.get("management_skill_id") not in (None, _CURATOR):
            return {"ok": False, "error": "curator_approval_required"}
        if (
            record is None
            or not isinstance(payload, dict)
            or payload.get("employee_id") != record.employee_id
            or payload.get("prompt_before") != record.prompt_before
            or payload.get("prompt_after") != record.prompt_after
        ):
            return {"ok": False, "error": "evolution_record_mismatch"}
        if suggestion.status == "awaiting_host":
            return _pending_curator_handoff(suggestion, record, payload.get("curator_handoff"))
        if not prepare:
            return {"ok": False, "error": "curator_handoff_not_pending"}
        if "curator_handoff" in payload:
            return {"ok": False, "error": "curator_handoff_unverified"}
        try:
            pack = load_employee_pack_resolved(db, record.employee_id, user_id=actor.id)
            archive = market_archive_path(pack["stored_filename"], pack.get("sha256"))
            if (
                pack["pack_id"] != record.employee_id
                or archive is None
                or archive.suffix.lower() != ".xcemp"
            ):
                raise CuratorCandidateDenied("installed_pack_archive_unavailable")
            candidate, manifest = _candidate_archive(archive, pack["sha256"], record)
            artifact_sha = hashlib.sha256(candidate).hexdigest()
            source_pack = {key: pack[key] for key in ("pack_id", "version", "sha256")}
            handoff = _handoff_fields(suggestion, record, source_pack, manifest, artifact_sha)
            try:
                with zipfile.ZipFile(io.BytesIO(candidate)) as package:
                    readback = json.loads(
                        package.read(f"{record.employee_id}/manifest.json").decode("utf-8")
                    )
                if readback != manifest:
                    raise CuratorCandidateDenied("candidate_archive_readback_failed")
            except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise CuratorCandidateDenied("candidate_archive_readback_failed") from exc
            reference = _retain_artifact_files(
                receipt_id,
                artifact_sha,
                {
                    "candidate.xcemp": candidate,
                    "receipt.json": json_dumps(
                        {"source_pack": source_pack, "handoff": handoff}
                    ).encode("utf-8"),
                },
            )
            if reference != handoff["artifact_ref"]:
                raise CuratorCandidateDenied("candidate_archive_readback_failed")
        except RECOVERABLE_ERRORS as exc:
            error = "curator_candidate_not_verified"
            if isinstance(exc, CuratorCandidateDenied):
                # Select a public constant; exception text never becomes API data.
                error = next(
                    (code for code in _CANDIDATE_DENIAL_CODES if exc.args == (code,)), error
                )
            return {"ok": False, "error": error}

        receipt = {key: value for key, value in handoff.items() if key != "host_task_fields"}
        suggestion.payload_json = json_dumps({**payload, "curator_handoff": receipt})
        suggestion.status = "awaiting_host"
        db.commit()
        return handoff
