"""Durable review checkpoints on the original SQL run and worker lease.

This adapter owns no executor, wallet or business queue. A resumed checkpoint
can only review the frozen candidate; the existing runtime owns compensation.
"""

from __future__ import annotations

import copy
import math
import time
from typing import Any

from xcagi_core import (
    REVIEW_ATTEMPT_LIMIT,
    goal_recovery,
    goal_report_intact,
    goal_report_matches,
    goal_review_active,
    goal_span_errors,
    response_terminal_status,
    review_outcome,
    verification_delay,
    verified_goal_receipt,
)

from app.application.agent_runtime.conversation_attachments import live_goal_file_evidence
from app.application.agent_runtime.goal_admission import (
    review_input_identity as review_input_identity,
)
from app.application.agent_runtime.goal_admission import (
    validate_saved_review_segments,
)
from app.application.agent_runtime.verification_budget import (
    JOB_KEY,
    VERIFIER_VERSION,
    verification_reserve,
)
from app.application.agent_runtime.verification_schedule import due_checkpoint, readable_clock
from app.domain.task_lifecycle.agent_runtime_contract import (
    GOAL_PROTOCOL,
    REPAIRABLE_GOAL_REVIEW_ERRORS,
    AgentRuntimeContractError,
    canonical_digest,
    goal_answers,
    goal_evidence_snapshot,
    goal_report_coverage,
    valid_compensation_review,
    validate_runtime_goal,
)
from app.domain.task_lifecycle.agent_runtime_results import (
    hierarchy_report_verified,
    hierarchy_review_state,
    receipt_settled_failure,
    receipt_state,
    receipt_verified,
    verified_receipt_artifacts,
)
from app.domain.task_lifecycle.goal_file_evidence import _verified_evidence
from app.domain.task_lifecycle.goal_review_models import (
    GoalReview,
    preserves_source_bindings,
    review_judgments,
)
from app.domain.task_lifecycle.verification_schedule import readable_review_source
from app.infrastructure.xiaox.binding import XiaoxBindingError


def _review_policy():
    return VERIFIER_VERSION, canonical_digest, verification_reserve


def report_intact(report: dict) -> bool:
    return goal_report_intact(report, canonical_digest)


def blocked_review(run, result):
    """Keep an unavailable review observable without granting a new execution."""
    job = run.metadata.get(JOB_KEY) or {}
    report = run.metadata.get("runtime_goal_verification") or {}
    if not (job.get("state") == result.get("verification_state") == result.get("execution_state") == "blocked"
            and result.get("run_id") == run.run_id and result.get("ok") is False
            and not any(result.get(k) for k in ("reconciliation_required", "pending_approval", "needs_user_input"))
            and job.get("report_digest") == report.get("report_digest")
            and goal_report_matches(job, report, VERIFIER_VERSION, canonical_digest) is True):
        return None
    code = job.get("error_code")
    if (code in {"goal_verification_invalid_gap", "goal_verification_format_invalid"}
            and result.get("exit_status") in {"goal_verification_required", code}
            and report.get("status") == "unavailable" and report.get("error_code") == code):
        return code
    if (job.get("terminal_code") == result.get("error_code") == "react_repair_budget_exhausted"
            and report.get("status") == "needs_work" and report.get("accepted") is False):
        from app.domain.task_lifecycle.runtime_read_failures import read_diagnostics, read_rows

        rows = result.get("business_receipts") or []
        if rows == read_rows(run.metadata.get("xiaox_runtime") or {}) and read_diagnostics(rows):
            return job["terminal_code"]  # Observe only. The queue must not reopen a repair slot.
    return None


def terminal_stream_response(stream: Any) -> dict[str, Any]:
    """Collect one Responses stream and normalize mid-stream transport failures."""
    import httpx
    from openai import APIError, APITimeoutError

    # The SDK wraps read errors, but closing after [DONE] can raise directly.
    timeouts: tuple[type[Exception], ...] = (httpx.TimeoutException,)
    errors: tuple[type[Exception], ...] = (httpx.HTTPError,)
    try:
        import httpx2
    except ImportError:
        pass
    else:
        timeouts += (httpx2.TimeoutException,)
        errors += (httpx2.HTTPError,)

    # Drain through close before accepting a single model terminal, even on long reviews.
    terminal = None
    conflicting = False
    try:
        with stream:
            for event in stream:
                if expected := response_terminal_status(event.type):
                    response = event.response
                    if terminal is not None or response is None or response.status != expected:
                        conflicting = True
                    terminal = response
    except timeouts as exc:
        raise APITimeoutError(request=stream.response.request) from exc
    except errors as exc:
        raise APIError(
            "Verification stream interrupted", request=stream.response.request, body=None
        ) from exc
    if terminal is not None and not conflicting:
        payload: dict[str, Any] = terminal.model_dump()
        return payload
    raise APIError(
        "Verification stream ended without a unique matching terminal response",
        request=stream.response.request,
        body=None,
    )


def verbatim_blocks(text: str) -> list[str]:
    lines = text.splitlines(keepends=True)
    stride = max(1, math.ceil(len(lines) / 128))
    blocks = []
    for start in range(0, len(lines), stride):
        block = "".join(lines[start : start + stride]).strip()
        for offset in range(0, len(block), 4000):
            if bounded := block[offset : offset + 4000].strip():
                blocks.append(bounded)
    return blocks


def file_citation_catalogue(
    file_evidence: dict[str, dict[str, Any]],
) -> tuple[
    dict[str, dict[str, Any]],
    dict[str, tuple[str, str]],
]:
    documents = {}
    sources: dict[str, tuple[str, str]] = {}
    # Whole-source citations can replace duplicate window text on the model wire.
    # Keep individual receipts in the deterministic catalogue for old citations.
    aggregated = {
        identity
        for source in file_evidence.values()
        if source["origin"] == "verified_attachment_segments"
        for identity in source["coverage"]["aggregated_from"]
    }
    for identity, source in file_evidence.items():
        if identity in aggregated:
            continue
        blocks = {}
        for block in verbatim_blocks(source["text"]):
            block_id = f"s{len(sources) + 1}"
            sources[block_id] = (identity, block)
            blocks[block_id] = block
        documents[identity] = {key: value for key, value in source.items() if key != "text"}
        documents[identity]["blocks"] = blocks
    return documents, sources


def resolve_file_citations(
    review: dict[str, Any],
    sources: dict[str, tuple[str, str]],
    responses: dict[str, str],
) -> None:
    for goal in review["goals"]:
        if "file_citations" in goal:
            for cite in goal["file_citations"]:
                identity, source = sources[cite.pop("source_block_id")]
                cite.update(
                    evidence_id=identity,
                    source_excerpt=source,
                    response_excerpt=responses[cite.pop("response_block_id")],
                )


def goal_review_client(config: Any, timeout: float) -> Any:
    from openai import DefaultHttpxClient, OpenAI

    return OpenAI(
        api_key=config.provider_token,
        base_url=config.provider_url,
        max_retries=0,
        timeout=timeout,
        http_client=DefaultHttpxClient(trust_env=False, follow_redirects=False),
    )


def invoke_goal_inventory(binding: Any, config: Any) -> None:
    """Use the same read-only reviewer and original execution envelope before the SDK."""
    from app.application.agent_runtime.goal_admission import (
        INVENTORY_HEADER,
        INVENTORY_KEY,
        inventory_request_context,
    )
    from app.application.agent_runtime.verification_budget import phase_deadline

    job = binding.run.metadata[INVENTORY_KEY]
    inventory_request_context(binding.run, binding.metadata, job["request"], job["job_id"])
    seconds = min(
        float(config.turn_timeout_seconds),
        phase_deadline(binding.run, binding.metadata) - time.time(),
        90.0,
    )
    capacity = int(config.context_window) - int(config.auto_compact_token_limit or 0)
    if not math.isfinite(seconds) or seconds <= 0 or capacity < 512:
        raise AgentRuntimeContractError(
            "goal_inventory_unavailable", "原任务剩余预算不足以完整冻结义务清单"
        )
    with goal_review_client(config, seconds) as client:
        client.responses.create(
            model=config.model,
            **copy.deepcopy(job["request"]),
            max_output_tokens=min(capacity, 8192),
            timeout=seconds,
            extra_headers={INVENTORY_HEADER: job["job_id"]},
        )
    # Only advance_goal_inventory may accept the gateway's settled SQL original.


def current_review_inputs(
    binding: Any,
    contract: dict[str, Any],
    snapshot: dict[str, Any],
    rows: list[dict[str, Any]],
    output: str,
    *,
    hierarchy_digest: str | None = None,
) -> bool:
    try:
        hierarchy = hierarchy_review_state(binding.run.metadata, rows)
        return (
            (hierarchy.get("hierarchy_digest") if hierarchy is not None else None)
            == hierarchy_digest
            and validate_runtime_goal(binding.run) == contract["digest"]
            and snapshot
            == goal_evidence_snapshot(contract, rows, output, goal_answers(binding.run))
        )
    except AgentRuntimeContractError:
        return False


_SOURCE_FIELDS = ["goal_id", "source_id", "source"]


def _evidence_repairs(review, defects, snapshot=None):
    """Limit a correction to the exact defective bindings, never a different receipt or judgment."""
    from app.domain.task_lifecycle.runtime_read_failures import (
        _declined_read,
        terminal_read_failure,
    )

    targets = {}
    verified = _verified_evidence(snapshot) if snapshot else {}
    rows = {row["evidence_id"]: row for row in snapshot["evidence"]} if snapshot else {}
    for error in defects:
        for goal in review["goals"]:
            key = goal["goal_id"]
            if goal["status"] != "satisfied":
                continue
            prefix = f"目标 {key} 的公开查询范围、实发参数、时点或原文与答复引文无法对应。"
            if goal["kind"] == "read" and error.startswith(tuple(
                prefix + reason for reason in ("缺少引文，", "原文摘录，", "答复摘录，")
            )):
                targets[key] = "read_citations"
                break
            if goal["kind"] == "constraint" and error.startswith(f"约束 {key} 的核验无效。"):
                ids = set(goal["evidence_ids"]) - {"response"}
                rejected = ids - verified.keys()
                if snapshot and (
                    not rejected or not ids & verified.keys()
                    or any(rows.get(k, {}).get("read_only") is not True for k in ids)
                ):
                    return {}
                if snapshot:
                    for k in rejected:
                        row = dict(rows[k], child_run_id=k, child_task_id=rows[k]["task_id"])
                        if not (_declined_read(row) or row["state"] == "failed" and terminal_read_failure([row])):
                            return {}
                targets[key] = "evidence_ids"
                break
        else:
            return {}
    return targets


def _span_repair(review, defects, batch):
    """A missing reference is repairable only for an unambiguous, already verbatim goal."""
    expected = {s["span_id"]: (s["source_id"], s["text"]) for s in batch}
    if goal_span_errors(expected, GoalReview.model_validate(review).goals) != defects:
        return False
    covered = set()
    for goal in review["goals"]:
        matches = [key for key, (source, text) in expected.items()
                   if source == goal["source_id"] and goal["source"] in text]
        if len(matches) != 1:
            return False
        covered.update(matches)
    return covered == expected.keys()


def review_repair_fields(review, defects, snapshot=None, *, source_batch=None):
    if source_batch and defects and _span_repair(review, defects, source_batch):
        if snapshot is not None:
            verified = _verified_evidence(snapshot)
            if not verified or any(row["read_only"] is not True for row in snapshot["evidence"]):
                return []
        return ["source_span_ids"]
    if defects and all(error.startswith(REPAIRABLE_GOAL_REVIEW_ERRORS) for error in defects):
        return _SOURCE_FIELDS.copy()
    return sorted(set(_evidence_repairs(review, defects, snapshot).values()))


def preserves_review(context, review, snapshot, sources):
    previous, wire = context["review"], context["wire"]
    if wire["allowed_fields"] == _SOURCE_FIELDS:
        return (review_judgments(review) == review_judgments(previous)
                and preserves_source_bindings(previous, review, sources))
    if wire["allowed_fields"] == ["source_span_ids"]:
        targets = {goal["goal_id"]: "source_span_ids" for goal in previous["goals"]}
    else:
        targets = _evidence_repairs(previous, wire["errors"], snapshot)
    if not targets or len(previous["goals"]) != len(review["goals"]):
        return False
    expected = copy.deepcopy(previous)
    for old, new in zip(expected["goals"], review["goals"], strict=True):
        field = targets.get(old["goal_id"])
        if not field:
            continue
        if field not in new:
            return False
        if field == "evidence_ids":
            # A constraint can discard only failed reads. Keep every verified ID.
            keep = set(old[field]) & (_verified_evidence(snapshot).keys() | {"response"})
            if set(new[field]) != keep or len(new[field]) != len(keep):
                return False
        old[field] = new[field]
    return expected == review


def review_repair_checkpoint(
    input_identity: dict[str, Any], review: dict[str, Any], wire: dict[str, Any], *, source_batch=None
) -> dict[str, Any]:
    """Bind the original judgment and correction prompt before the second request."""
    context = copy.deepcopy(
        {
            "input": input_identity,
            "verifier_version": VERIFIER_VERSION,
            "review": review,
            "wire": wire,
            **({"batch_digest": canonical_digest(source_batch)} if source_batch is not None else {}),
        }
    )
    return {**context, "digest": canonical_digest(context)}


def restore_review_repair(
    run: Any, replay_response: dict[str, Any] | None, input_identity: dict[str, Any], *, source_batch=None
) -> dict[str, Any] | None:
    """A replay keeps the same restrictions as its original metered correction."""
    job = run.metadata.get(JOB_KEY) or {}
    contexts = [
        source["review_repair"]
        for source in (job, replay_response or {})
        if source.get("review_repair") is not None
    ]
    if not contexts:
        return None
    context = contexts[0]
    if (
        not isinstance(context, dict)
        or any(value != context for value in contexts[1:])
        or set(context) - {"batch_digest"} != {"input", "verifier_version", "review", "wire", "digest"}
        or ("batch_digest" in context) != (source_batch is not None)
        or source_batch is not None and context["batch_digest"] != canonical_digest(source_batch)
        or context["input"] != input_identity
        or context["verifier_version"] != VERIFIER_VERSION
        or context["digest"]
        != canonical_digest({key: value for key, value in context.items() if key != "digest"})
        or not isinstance(context["review"], dict)
    ):
        raise ValueError("Original source repair checkpoint is invalid or changed")
    normalized = GoalReview.model_validate(context["review"]).model_dump()
    for original, goal in zip(context["review"]["goals"], normalized["goals"], strict=True):
        if "source_span_ids" not in original:
            goal.pop("source_span_ids", None)
    if normalized != context["review"]:
        raise ValueError("Original source repair checkpoint is invalid or changed")
    wire = context["wire"]
    if (
        not isinstance(wire, dict)
        or set(wire) != {"review", "errors", "allowed_fields"}
        or not isinstance(wire["review"], dict)
        or not isinstance(wire["review"].get("goals"), list)
        or len(wire["review"]["goals"]) != len(context["review"]["goals"])
        or not all(isinstance(goal, dict) for goal in wire["review"]["goals"])
        or not isinstance(wire["errors"], list)
        or not wire["errors"]
        or not all(isinstance(error, str) for error in wire["errors"])
        or not wire["allowed_fields"]
        or wire["allowed_fields"] != review_repair_fields(normalized, wire["errors"], source_batch=source_batch)
    ):
        raise ValueError("Original source repair prompt is invalid")
    return copy.deepcopy(context)


def verified_goal_checkpoint(run: Any, metadata: dict, report: dict, output: str) -> bool:
    """Match the saved verification job to the current goal, route, reply and receipts."""
    return verified_goal_receipt(
        run.metadata.get(JOB_KEY), metadata, report, output, VERIFIER_VERSION,
        lambda: _identity(run, _current_rows(metadata), output),
    )


def _current_rows(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"call_id": key, **call} for key, call in (metadata.get("calls") or {}).items()]


def _identity(run: Any, rows: list[dict], output: str) -> dict[str, Any]:
    return _review_snapshot(run, rows, output)[0]


def _review_snapshot(run, rows, output):
    validate_runtime_goal(run)
    contract = run.metadata["runtime_goal_contract"]
    snapshot = goal_evidence_snapshot(contract, rows, output, goal_answers(run))
    if snapshot["conflicts"]:
        raise XiaoxBindingError("goal_evidence_conflict", "原核验回执身份冲突")
    identity = {
        "version": VERIFIER_VERSION,
        "protocol": GOAL_PROTOCOL,
        "run_id": run.run_id,
        "goal_digest": contract["digest"],
        "evidence_digest": snapshot["digest"],
        "response_digest": canonical_digest(output),
        "route_digest": canonical_digest(
            (run.metadata.get("xiaox_runtime") or {}).get("runtime_config") or {}
        ),
    }
    hierarchy = hierarchy_review_state(run.metadata, rows)
    if hierarchy is not None:
        identity["hierarchy_digest"] = hierarchy["hierarchy_digest"]
    digest = canonical_digest(identity)
    return {**identity, "input_digest": digest, "job_id": "verify_" + digest}, snapshot


def verify_artifact_bytes(rows: list[dict[str, Any]]) -> None:
    """Reopen host artifacts; unchanged metadata is not proof of unchanged bytes."""
    from app.application.agent_orchestrator.artifact_files import read_verified_run_file
    from app.application.agent_orchestrator.verification_development import (
        verify_development_receipts,
    )

    try:
        verify_development_receipts(rows)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise XiaoxBindingError(
            "goal_development_changed", "原开发交付的源码、Git、测试或授权证据已变化"
        ) from exc

    verified = {
        (artifact["run_id"], artifact["artifact_id"], artifact["metadata"]["sha256"])
        for artifact in verified_receipt_artifacts(rows)
    }
    for row in rows:
        child_id = str(row.get("child_run_id") or "")
        for artifact in (row.get("receipt") or {}).get("artifacts") or []:
            if not isinstance(artifact, dict) or artifact.get("artifact_type") not in {
                "file",
                "office_document",
            }:
                continue
            if (
                child_id,
                artifact.get("artifact_id"),
                (artifact.get("metadata") or {}).get("sha256"),
            ) not in verified:
                continue
            uri = str(artifact.get("uri") or "")
            if not uri.startswith("/api/agent/runs/"):
                continue  # Other adapters retain their original verification contract.
            expected = f"/api/agent/runs/{child_id}/artifacts/{artifact.get('artifact_id')}"
            if not child_id or uri != expected:
                raise XiaoxBindingError("goal_artifact_changed", "核验文件不属于原业务回执")
            try:
                read_verified_run_file(child_id, artifact)
            except (OSError, ValueError, KeyError) as exc:
                raise XiaoxBindingError(
                    "goal_artifact_changed", "原核验文件已变化或不可读取"
                ) from exc


def resumable_verification(
    run: Any,
    rows: list[dict],
    *,
    now: float | None = None,
    respect_backoff: bool = True,
) -> bool:
    """A settled checkpoint can resume; unknown metering never authorizes a retry."""
    current_time = time.time() if now is None else now
    return goal_recovery(
        run, rows, JOB_KEY, _review_policy(), _review_snapshot,
        current_time if respect_backoff else None, None,
    )


def _review_gap(run, job, report, snapshot):
    contract = run.metadata["runtime_goal_contract"]
    file_evidence, _ = live_goal_file_evidence(
        run, copy.deepcopy(run.metadata.get("runtime_context") or {}), contract, snapshot
    )
    return valid_compensation_review(
        report["review"], contract, snapshot, job["output"], file_evidence=file_evidence
    )


def compensable_verification(run: Any, rows: list[dict]) -> bool:
    """Only the original current gap report may request a budgeted continuation."""
    return goal_recovery(
        run, rows, JOB_KEY, _review_policy(), _review_snapshot, None,
        (receipt_state, receipt_verified, receipt_settled_failure, _review_gap),
    )


def begin_verification(
    store: Any,
    run_id: str,
    *,
    generation: int,
    rows: list[dict],
    output: str,
    raw_output: str | None = None,
) -> dict[str, Any]:
    """Commit the exact review input before any metered or independent I/O."""

    def begin(run: Any, metadata: dict[str, Any]) -> None:
        if metadata.get("generation") != generation:
            raise XiaoxBindingError("token_invalid", "原核验执行权已变化")
        identity = _identity(run, rows, output)
        if _identity(run, _current_rows(metadata), output) != identity:
            raise XiaoxBindingError("goal_verification_changed", "原业务回执已变化，需要重新取证")
        previous = run.metadata.get(JOB_KEY) or {}
        same = previous.get("job_id") == identity["job_id"]
        attempts = int(previous.get("attempts") or 0) if same else 0
        if attempts >= REVIEW_ATTEMPT_LIMIT:
            raise XiaoxBindingError("goal_verification_budget_exhausted", "独立核验恢复次数已耗尽")
        job = {
            **identity,
            "output": output,
            "raw_output": raw_output if raw_output is not None else output,
            "state": "running",
            "generation": generation,
            "attempts": attempts + 1,
            "started_at": time.time(),
            "next_attempt_at": 0,
            "model_requests_before": sorted((metadata.get("model_requests") or {}).keys()),
        }
        if same:
            progress = previous.get("progress", {})
            batch = previous.get("batch_checkpoint")
            if progress.get("state") == "response_received" or isinstance(batch, dict):
                job["progress"] = copy.deepcopy(progress or {})
            if isinstance(batch, dict):
                job["batch_checkpoint"] = copy.deepcopy(batch)
            for key in ("review_repair", "review_segments"):
                if key in previous:
                    job[key] = copy.deepcopy(previous[key])
        run.metadata[JOB_KEY] = job
        metadata["active_phase"] = "verification"
        store._validate_current(run, metadata, generation)
        # Verification-only recovery never enters the SDK's started callback.
        if run.status == "queued":
            run.status = "running"
        run.add_event(
            "runtime.goal.verification.started",
            "已保存独立核验检查点",
            {
                "job_id": job["job_id"],
                "attempt": job["attempts"],
                "evidence_digest": job["evidence_digest"],
                "verifier_version": VERIFIER_VERSION,
            },
        )

    saved = store.update(run_id, begin)
    return copy.deepcopy(saved.run.metadata[JOB_KEY])


def save_verification_progress(
    store: Any,
    run_id: str,
    *,
    job_id: str,
    generation: int,
    progress: dict[str, Any],
) -> None:
    """Keep an observed response without allowing late work to restore control."""

    def save(run: Any, metadata: dict[str, Any]) -> None:
        job = run.metadata.get(JOB_KEY) or {}
        if (
            metadata.get("generation") != generation
            or not goal_review_active(job, job_id, generation, run.status)
        ):
            raise XiaoxBindingError("goal_verification_changed", "核验执行权或控制状态已变化")
        if progress.get("state") == "requesting":
            identity = _identity(run, _current_rows(metadata), job.get("output", ""))
            if identity["job_id"] != job_id:
                raise XiaoxBindingError("goal_verification_changed", "核验请求前原目标或证据已变化")
            store._validate_current(run, metadata, generation)
        # This is only an observation. It neither extends a deadline nor
        # publishes a verdict; completion rechecks live authority and evidence.
        if isinstance(progress.get("review_segments"), dict):
            validate_saved_review_segments(job, metadata, progress["review_segments"])
        job["progress"] = copy.deepcopy(progress)
        if isinstance(progress.get("batch_checkpoint"), dict):
            batch_checkpoint = progress["batch_checkpoint"]
            if batch_checkpoint.get("input") != review_input_identity(job):
                raise XiaoxBindingError("goal_verification_changed", "核验批次不属于原任务输入")
            job["batch_checkpoint"] = copy.deepcopy(batch_checkpoint)
        for key in ("review_repair", "review_segments"):
            if isinstance(progress.get(key), dict):
                job[key] = copy.deepcopy(progress[key])
        if progress.get("state") == "batch_completed":
            job.pop("review_repair", None)
        job["observed_at"] = time.time()

    store.update(run_id, save)


def finish_verification(
    store: Any,
    run_id: str,
    *,
    job_id: str,
    generation: int,
    review: dict[str, Any],
) -> dict[str, Any]:
    """Bind the verdict to current evidence, then commit with the worker's CAS."""
    rows = store.receipt_snapshot(run_id)
    verify_artifact_bytes(rows)

    def finish(run: Any, metadata: dict[str, Any]) -> None:
        store._validate_current(run, metadata, generation)
        job = run.metadata.get(JOB_KEY) or {}
        output = job.get("output", "")
        if (
            not goal_review_active(job, job_id, generation, None)
            or _identity(run, rows, output)["job_id"] != job_id
        ):
            raise XiaoxBindingError("goal_verification_changed", "核验输入或版本已变化")
        current = _current_rows(metadata)
        identity, snapshot = _review_snapshot(run, current, output)
        if identity["job_id"] != job_id:
            raise XiaoxBindingError("goal_verification_changed", "核验输入或版本已变化")
        matches = goal_report_matches(job, review, VERIFIER_VERSION, canonical_digest)
        if matches is None:
            raise XiaoxBindingError("goal_verification_report_invalid", "核验报告摘要或状态无效")
        if not matches:
            raise XiaoxBindingError("goal_verification_changed", "核验结论不属于当前输入")
        if review.get("accepted"):
            from app.domain.task_lifecycle.plan_selection import selection_goal_coverage_errors

            if not hierarchy_report_verified(run.metadata, current, review):
                raise XiaoxBindingError("goal_verification_changed", "层级任务尚未全部核验或计划已变化")
            contract = run.metadata["runtime_goal_contract"]
            answers = goal_answers(run)
            if selection_goal_coverage_errors(
                contract, current, review.get("review") or {}, answers=answers
            ):
                raise XiaoxBindingError(
                    "goal_verification_report_invalid", "核验报告遗漏了选优前冻结的原始义务"
                )
            file_evidence, _ = live_goal_file_evidence(
                run, copy.deepcopy(run.metadata.get("runtime_context") or {}), contract, snapshot
            )
            if not goal_report_coverage(
                contract, current, job["output"], answers, review, file_evidence=file_evidence
            )["completed"]:
                raise XiaoxBindingError(
                    "goal_verification_report_invalid", "原始目标尚未得到完整有效的证据证明"
                )
        run.metadata["runtime_goal_verification"] = copy.deepcopy(review)
        code = review.get("error_code") or ""
        state, terminal = review_outcome(job, metadata, _review_policy(), review)
        detail = review.get("review") or {}
        goals = detail.get("goals") or []
        job.update(
            state=state,
            terminal_code=terminal,
            error_code=code,
            report_digest=review.get("report_digest"),
            finished_at=time.time(),
            next_attempt_at=time.time() + verification_delay(int(job["attempts"]), goal=True),
            completed_goals=[] if review.get("status") == "unavailable" else [
                goal["goal_id"]
                for goal in goals
                if goal.get("status") in {"satisfied", "not_applicable"}
            ],
            gaps=[copy.deepcopy(goal) for goal in goals if goal.get("status") == "unmet"],
            violations=copy.deepcopy(detail.get("violations") or []),
            uncovered_sources=copy.deepcopy(detail.get("uncovered_sources") or []),
        )
        metadata["active_phase"] = "execution"
        run.add_event(
            "runtime.goal.verified",
            "已独立核对原始目标与实际结果",
            {
                "status": review.get("status"),
                "attempt": job["attempts"],
                "job_id": job_id,
                "report_digest": review.get("report_digest"),
                # Only the fixed capacity code belongs in live and replayed chat events.
                **(
                    {"failure_kind": code}
                    if (review.get("status") or "unavailable") == "unavailable"
                    and code == "goal_verification_context_exhausted"
                    else {}
                ),
            },
        )
        if run.metadata.get("replanning_decisions"):
            from app.domain.task_lifecycle.replanning_outcomes import seal_local_outcomes

            seal_local_outcomes(run, rows=rows, report=review, job=job)

    persisted: dict[str, Any] = store.update(run_id, finish).run.metadata[JOB_KEY]
    return persisted


def interrupted_verification(
    run: Any,
    metadata: dict[str, Any],
    *,
    cancelled: bool,
    awaiting_model_receipt: bool = False,
    fatal_error_code: str | None = None,
) -> None:
    """Retain the checkpoint separately from the original business receipt."""
    job = run.metadata.get(JOB_KEY) or {}
    if job.get("state") != "running" or job.get("generation") != metadata.get("generation"):
        return
    state, terminal = review_outcome(
        job, metadata, _review_policy(),
        cancelled=cancelled, awaiting=awaiting_model_receipt, fatal=bool(fatal_error_code),
    )
    job.update(
        state=state,
        terminal_code=terminal,
        error_code=fatal_error_code or "goal_verification_interrupted",
        next_attempt_at=time.time() + 10,
    )
    metadata["active_phase"] = "execution"


def _readable_checkpoint(run: Any) -> bool:
    return readable_review_source(run) and readable_clock(run.metadata["xiaox_runtime"])


def enqueue_pending_goal_verifications(
    *,
    repository: Any,
    stopped=lambda: False,
    limit=20,
    cursor: dict[str, str] | None = None,
) -> int:
    """Use the existing durable queue; this scan never calls a model or tool."""
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.application.agent_runtime.goal_admission import INVENTORY_KEY, inventory_recovery_ready
    from app.db.models.agent import AgentRunRecord
    from app.infrastructure.xiaox.binding import XiaoxBindingStore
    from app.infrastructure.xiaox.queued_runtime import (
        enqueue_resume,
        resume_candidates,
        stage_resume_request,
    )
    from app.infrastructure.xiaox.receipts import resume_error

    if not isinstance(repository, SQLAlchemyAgentRunRepository):
        return 0
    now = time.time()
    with repository.transaction(read_only=True) as db:
        query = db.query(AgentRunRecord).filter(
            AgentRunRecord.intent == "xiaox.runtime",
            AgentRunRecord.status == "blocked",
            due_checkpoint(AgentRunRecord.payload_json, db.get_bind().dialect.name, now),
        )
        candidates = resume_candidates(repository, query, cursor, max(1, min(int(limit), 100)))
    if not candidates and cursor is not None:
        cursor.clear()
    store = XiaoxBindingStore(repository)
    queued = 0
    for candidate, updated_at, candidate_id in candidates:
        if stopped():
            break
        if cursor is not None:
            cursor.update(updated_at=updated_at, run_id=candidate_id)
        if candidate is None or not _readable_checkpoint(candidate):
            continue
        try:
            rows = store.receipt_snapshot(candidate.run_id)
            binding = store.get(candidate.run_id)
            if not _readable_checkpoint(binding.run):
                continue
            inventory = inventory_recovery_ready(binding.run)
            job = binding.run.metadata.get(INVENTORY_KEY if inventory else JOB_KEY)
            if not isinstance(job, dict):
                continue
            if inventory:
                source = "independent_goal_inventory"

                def eligible(run, _rows):
                    return inventory_recovery_ready(run)
            elif job.get("state") == "needs_work":
                source, eligible = "independent_goal_compensation", compensable_verification
                prefix = "compensate_"
            else:
                source, eligible = "independent_goal_verification", resumable_verification
                prefix = ""
            if (
                binding.metadata.get("coordinator_active")
                or not eligible(binding.run, rows)
                or resume_error(store, binding, rows)
            ):
                continue
            verify_artifact_bytes(rows)
            if inventory:
                key = f"{job['job_id']}_{job['generation']}_{job['recovery_count']}"
            else:
                key = f"{prefix}{job['job_id']}_{job['attempts']}"
            if key in (binding.run.metadata.get("runtime_requests") or {}):
                continue

            checkpoint = (binding.run.final_output.get("xiaox_result") or {}).get(
                "pending_model_checkpoint"
            )

            def enqueue(parent: Any, metadata: dict[str, Any]) -> None:
                if not eligible(parent, _current_rows(metadata)):
                    raise XiaoxBindingError("goal_verification_changed", "核验检查点已变化")
                if inventory:
                    parent.metadata[INVENTORY_KEY]["recovery_count"] += 1
                stage_resume_request(parent, key, job["job_id"], source, checkpoint=checkpoint)

            enqueue_resume(store, binding.run, enqueue, model_checkpoint=checkpoint)
            queued += 1
        except XiaoxBindingError:
            continue  # Cancellation, ownership, metering and the original lease win.
    return queued
