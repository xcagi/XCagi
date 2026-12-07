"""Read admitted attachments and independently verified child file receipts for goal reviews."""
from __future__ import annotations

import re
from typing import Any

from app.domain.task_lifecycle.attachment_coverage import aggregate_attachment_windows
from app.domain.task_lifecycle.goal_review_models import reviews_at_delivery
from app.domain.task_lifecycle.results import (
    execution_result_error,
    execution_result_outcome_unknown,
    verification_supports_business_completion,
)


def _verified_evidence(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        row["evidence_id"]: row
        for row in snapshot["evidence"]
        if not row.get("published_draft") and row["state"] == "completed"
        and row["receipt"].get("status") == "completed"
        and row["receipt"].get("success") is True
        and row["receipt"].get("verified") is True
        and verification_supports_business_completion(row["receipt"].get("verification"))
        and not execution_result_outcome_unknown(row["receipt"], include_execution=True)
        and not execution_result_error(row["receipt"])
    }


def _file_source(data: dict[str, Any], *, origin: str) -> dict[str, Any] | None:
    name, text, sha256, coverage = (data.get(key) for key in ("name", "text", "sha256", "coverage"))
    if (
        isinstance(name, str)
        and isinstance(text, str)
        and (text.strip() or (isinstance(coverage, dict) and "parsed_sha256" in coverage and text))
        and isinstance(sha256, str)
        and re.fullmatch(r"[0-9a-f]{64}", sha256)
        and isinstance(coverage, dict)
        and type(coverage.get("truncated")) is bool
        and coverage.get("method") != "ocr_unverified"
    ):
        return {
            "name": name,
            "sha256": sha256,
            "origin": origin,
            "text": text,
            "coverage": coverage,
        }
    return None


def runtime_file_evidence(
    contract: dict[str, Any],
    snapshot: dict[str, Any],
) -> dict[str, dict[str, Any]] | None:
    """Only already admitted bytes or independently checked child readback can prove a claim."""
    request = contract["request"]
    sources: dict[str, dict[str, Any]] = {}
    upload_ids: set[str] = set()
    attachment_windows: dict[str, dict[str, dict[str, Any]]] = {}
    for item in request.get("attachments") or []:
        if item.get("source") != "owned_elt_upload":
            continue
        metadata, preview = item.get("metadata") or {}, item.get("preview") or {}
        if reviews_at_delivery(contract) and item.get("goal_source"):
            preview = item["goal_source"]
        upload_id = metadata.get("upload_id")
        if isinstance(upload_id, str) and upload_id:
            upload_ids.add(upload_id)
            if source := _file_source(
                {**preview, "name": item.get("name"), "sha256": metadata.get("sha256")},
                origin="original_request.attachments",
            ):
                sources[upload_id] = source
    for catalogue in request.get("context_evidence") or []:
        if catalogue.get("source") != "conversation_uploads":
            continue
        entries = {item["upload_id"]: item for item in catalogue.get("entries") or []}
        upload_ids.update(entries)
        reads = catalogue.get("verified_reads")
        if reads is None:
            reads = [catalogue.get("verified_read")]
        elif (
            not isinstance(reads, list)
            or not 2 <= len(reads) <= 4
            or [read.get("upload_id") for read in reads if isinstance(read, dict)] != list(entries)
            or len({entry["source_run_id"] for entry in entries.values()}) != 1
        ):
            continue
        for read in reads:
            if not isinstance(read, dict):
                continue
            origin = entries.get(read.get("upload_id")) or {}
            if origin and origin["source_run_id"] == read.get("source_run_id"):
                if source := _file_source(read, origin="conversation_uploads"):
                    sources[read["upload_id"]] = source
    if not upload_ids:
        return None
    verified = _verified_evidence(snapshot)
    verified_files = {
        artifact.get("uri")
        for row in verified.values()
        if row["read_only"] is False
        for artifact in row["receipt"].get("artifacts") or []
        if isinstance(artifact, dict) and artifact.get("artifact_type") == "file"
    }
    for identity, row in verified.items():
        calls = row["receipt"].get("tool_calls") or []
        params = row.get("params") or {}
        input_data = params.get("input") if isinstance(params, dict) else None
        revision = row["receipt"].get("plan_revision") or {}
        if revision.get("version"):
            from app.domain.task_lifecycle.agent_runtime_results import revised_reader_calls

            calls = revised_reader_calls(row, calls, params, input_data, revision, verified_files)
        if row["read_only"] is not True or len(calls) != 1:
            continue
        call = calls[0]
        output = call.get("output") if isinstance(call, dict) else None
        data = output.get("data") if isinstance(output, dict) else None
        if (
            (row.get("tool_id"), row.get("action")) == ("employee", "execute")
            and params.get("employee_id") == "excel-full-read-employee"
            and isinstance(input_data, dict)
            and input_data.get("file_path") in verified_files
            and isinstance(data, dict)
            and isinstance(readback := data.get("readback"), dict)
        ):
            proof = (call.get("metadata") or {}).get("verification") or {}
            checks = proof.get("checks") or []
            artifacts = [
                artifact
                for artifact in row["receipt"].get("artifacts") or []
                if isinstance(artifact, dict)
                and artifact.get("metadata", {}).get("sha256") == readback.get("sha256")
                and any(
                    check.get("source") == "run_artifact"
                    and check.get("status") == "passed"
                    and (check.get("evidence") or {}).get("sha256") == readback.get("sha256")
                    and (check.get("evidence") or {}).get("artifact_id")
                    == artifact.get("artifact_id")
                    for check in checks
                    if isinstance(check, dict)
                )
            ]
            if len(artifacts) == 1:
                if source := _file_source(readback, origin="verified_workbook_readback"):
                    sources[identity] = source
        upload_id = (row.get("params") or {}).get("upload_id")
        if not isinstance(upload_id, str) or upload_id not in upload_ids:
            continue
        if not isinstance(data, dict) or data.get("upload_id") != upload_id:
            continue
        proof = (call.get("metadata") or {}).get("verification") or {}
        if proof.get("status") != "verified" or not any(
            check.get("source") == "owned_attachment"
            and check.get("status") == "passed"
            and check.get("evidence")
            == {key: data.get(key) for key in ("upload_id", "sha256", "coverage")}
            for check in proof.get("checks") or []
        ):
            continue
        if source := _file_source(data, origin="evidence"):
            sources[identity] = source
            if (
                (row.get("tool_id"), row.get("action"))
                == ("conversation_history", "read_attachment")
                and "parsed_sha256" in source["coverage"]
            ):
                attachment_windows.setdefault(upload_id, {})[identity] = source
    for upload_id, windows in attachment_windows.items():
        if aggregate := aggregate_attachment_windows(windows):
            original = sources.get(upload_id)
            if original is None or original["sha256"] == aggregate["sha256"]:
                sources[upload_id] = aggregate
    return sources
