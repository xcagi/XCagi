"""Read-failure classification helpers for runtime results."""

from __future__ import annotations

from typing import Any

from xcagi_common.web_evidence import PROVIDER_REASONS as _PROVIDER
from xcagi_core import read_failure_batch, read_failure_summary

from app.domain.task_lifecycle.results import (
    StepOutputs,
    execution_result_outcome_unknown,
    execution_result_pending_state,
)
from app.domain.task_lifecycle.runtime_receipts import (
    receipt_read_complete,
    receipt_state,
    receipt_verified,
)

READ_FAILURE_MESSAGE = "业务数据读取未完成，统计结果不完整。请重新查询。"


def read_failure_message(rows: list[dict[str, Any]]) -> str:
    """Show only allowlisted counts from verified, single-operation overview reads."""
    if diagnostics := read_diagnostics(rows):
        return gap_message(diagnostics)
    return read_failure_summary(rows, receipt_verified, StepOutputs, READ_FAILURE_MESSAGE)


def gap_message(diagnostics):
    reasons = dict.fromkeys(reason for item in diagnostics["gaps"]
                            for reason in [item["reason"], *(_PROVIDER[k] for k in item["provider_outcomes"])])
    if _STOP.intersection(reasons):
        action = "原单需等待可用的其他授权来源，不再向受限来源重试。"
    elif {"unavailable", "timeout"}.intersection(reasons):
        action = "服务恢复后需在原单补查。"
    else:
        action = "下一步需在原授权范围内补充不同来源的证据。"
    return ("".join(GAP_MESSAGES[reason] for reason in reasons) + progress_message(diagnostics)
            + "目标未核验完成。" + action)


def terminal_read_failure(rows: list[dict[str, Any]]) -> bool:
    """Every business call must be a verified read or a matching failed read."""
    return read_failure_batch(rows, receipt_verified, StepOutputs, False)


def _declined_read(row: dict) -> bool:
    """Legacy pre-dispatch declines may predate the operation fingerprint."""
    out = _bound_output(row, legacy_decline=True)
    return bool(out and _declined(row, out))


def _declined(row, out):
    receipt = row["receipt"]
    return (row["state"] == "blocked" and out.get("success") is False
            and out.get("execution_status") == "not_started"
            and receipt.get("success") is False and receipt.get("verified") is False
            and (receipt.get("verification") or {}).get("accepted") is False)


GAP_MESSAGES = {
    "no_visible_data": "当前范围内没有可见记录，不能推断数据不存在。",
    "empty_result": "本次查询返回空集。",
    "unavailable": "读取服务暂不可用。",
    "insufficient_evidence": "来源未返回可核实证据。",
    "access_denied": "该读取路径未获授权。",
    "rate_limited": "该来源已限流，本轮停止访问。",
    "refused": "上游拒绝请求，本轮停止访问该来源。",
    "timeout": "该来源未在时限内返回。",
    "invalid_response": "上游回执未通过校验。",
    "unknown_response": "上游状态无法核实。",
    "mixed": "上游各次尝试的状态不一致。",
    "evidence_limit": "证据提取预算已用尽。",
    "invalid_request": "请求未通过参数校验。",
}


def _bound_output(row: dict, *, legacy_decline=False) -> dict | None:
    from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest

    receipt = row.get("receipt") or {}
    if (row.get("read_only") is not True or row.get("state") not in {"completed", "blocked", "failed"}
            or not isinstance(receipt, dict) or receipt_state(row) != row["state"]
            or not row.get("child_run_id") or row["child_run_id"] != receipt.get("run_id")
            or not row.get("child_task_id") or row["child_task_id"] != receipt.get("task_id")):
        return None
    match receipt.get("tool_calls"):
        case [{"output": dict() as output} as call]:
            operation = {k: row.get(k) for k in ("tool_id", "action", "params")}
            if (not call.get("call_id") or not call.get("step_id")
                    or call.get("status") != ("completed" if row["state"] == "completed" else "failed")
                    or any(call.get(k) != v for k, v in operation.items())
                    or not (legacy_decline and "fingerprint" not in row)
                    and row.get("fingerprint") != canonical_digest(operation)):
                return None
            for obj in (receipt, output):
                if (any(obj.get(k) for k in ("pending_approval", "needs_user_input", "reconciliation_required"))
                        or execution_result_outcome_unknown(obj, include_execution=True)
                        or execution_result_pending_state(obj)):
                    return None
            return output
    return None


# Enumerate wire states, never match a suffix, a provider name or a message.
_WIRE = {
    **_PROVIDER,
    "tool_rate_limited": "rate_limited", "tool_rate_limit_backend_unavailable": "unavailable",
    "tool_circuit_open": "unavailable", "tool_concurrency_limited": "unavailable",
    **{"search_" + code: reason for code, reason in _PROVIDER.items()},
    "invalid_search_query": "invalid_request", "search_unauthorized": "access_denied",
    "search_rate_limited": "rate_limited", "search_timeout": "timeout",
    "search_invalid_receipt": "invalid_response", "search_unavailable": "unavailable",
    "search_no_matching_sources": "insufficient_evidence",
    "search_no_attributable_passage": "insufficient_evidence",
    "search_evidence_budget_exhausted": "evidence_limit", "search_no_evidence": "insufficient_evidence",
    "enterprise_access_denied": "access_denied", "permission_denied": "access_denied",
    "task_read_not_authorized": "access_denied", "task_read_unavailable": "unavailable",
    "platform_read_permission_denied": "access_denied", "platform_read_unavailable": "unavailable",
    "platform_read_invalid_receipt": "invalid_response", "platform_read_timeout": "timeout",
    "source_unauthorized": "access_denied", "source_unavailable": "unavailable",
    "source_no_evidence": "insufficient_evidence",
}
_STOP = {"refused", "access_denied", "rate_limited"}


def read_execution_envelope(result):
    """A known unreadable response is a failed read, distinct from uncertain execution.

    The native retention gate treats 'unknown' in an execution code as uncertain IO.
    Separate the wire code before settlement, only for a terminal diagnostic payload.
    Never transform an outcome, a pending execution or an unrecognized contract.
    """
    if (isinstance(result, dict) and result.get("success") is False
            and result.keys() <= {"success", "error_code", "message", "provider_outcomes"}
            and isinstance(code := result.get("error_code"), str) and _WIRE.get(code) == "unknown_response"):
        return {**result, "error_code": "read_response_unclassified", "read_error_code": code}
    return result


def read_diagnostic(row: dict, peers=()) -> dict:
    """Derive a bounded navigation view from the original child, never a tool's proposed policy."""
    out = _bound_output(row)
    return _diagnostic(row, peers, out) if out else {}


def _diagnostic(row, peers, out):
    raw = out.get("raw")
    data = out.get("data", out.get("structured_content", out))
    envelopes = [item for item in (out, data, raw, raw.get("data") if isinstance(raw, dict) else None)
                 if isinstance(item, dict)]
    code = None
    if out.get("success") is False and (_declined(row, out) or terminal_read_failure([row])):
        if out.get("parameter_correction") is True:
            return {}
        raw = out.get("error_code")
        if not isinstance(raw, str) or not raw:
            return {}
        call = row["receipt"]["tool_calls"][0]
        metadata = call.get("metadata") or {}
        if not isinstance(metadata, dict) or metadata.get("error_code") not in (None, "", raw):
            return {}
        if raw == "read_response_unclassified":
            raw = out.get("read_error_code")
            if not isinstance(raw, str) or _WIRE.get(raw) != "unknown_response":
                return {}
        code = raw if raw in _WIRE else "unknown_read_failure"
        reason = _WIRE.get(code, "unknown_response")
    elif out.get("success") is True and receipt_read_complete(row, peers=peers):
        reason = _empty_reason(data, raw, envelopes)
    else:
        return {}
    observed = set()
    for envelope in envelopes:
        values = envelope.get("provider_outcomes", [])
        for value in values if isinstance(values, list) else [None]:
            observed.add(value if isinstance(value, str) and value in _PROVIDER else "provider_unknown_response")
    outcomes = sorted(observed)
    if not reason and not outcomes:
        return {}
    # A partial success remains evidence. A simultaneous refusal still closes that origin.
    stopped = bool(_STOP.intersection([reason, *(_PROVIDER[item] for item in outcomes)]))
    flags = {}
    if (code == "tool_rate_limited" and not outcomes and out.get("execution_status") == "not_started"
            and out.get("retryable") is True and type(out.get("retry_after")) is int and out["retry_after"] > 0):
        flags["local_limit"] = True
    if reason == "empty_result" and not outcomes and receipt_verified(row):
        counts = [item[key] for item in envelopes for key in ("total", "count") if key in item]
        if (counts and all(type(n) is int and n == 0 for n in counts)
                and not any(item.get("reason_code") for item in envelopes)):
            flags["verified_zero"] = True
    return {
        **flags,
        "reason": reason, "provider_outcomes": outcomes, "stop_origin": stopped,
        **({"error_code": code} if code else {}),
    }


def _empty_reason(data, raw, envelopes) -> str:
    collections = ("records", "rows", "items", "results", "snapshots")
    for item in envelopes:
        if (item.get("success") is False or item.get("page", 1) != 1
                or any(item[key] != [] for key in collections if key in item)
                or any(item.get(k) for k in ("total", "count", "has_more", "next_cursor", "next_page",
                                              "next_offset", "truncated", "partial", "pagination",
                                              "offset", "error", "error_code"))):
            return ""
    if raw is not None and (not isinstance(raw, dict) or isinstance(raw.get("data"), list) and raw["data"]):
        return ""
    if data == [] and (raw is None or raw.get("data", []) == []):
        return "empty_result"
    if not isinstance(data, dict):
        return ""
    if data.get("reason_code") == "no_visible_source_records":
        if data.get("reference_status") == "fresh" and data.get("snapshots") == []:
            return "no_visible_data"
        return "insufficient_evidence"
    return "empty_result" if any(key in data for key in collections) and not data.get("reason_code") else ""


def read_gap(row: dict, peers: list[dict]) -> str:
    """A qualified observation, never a new verdict on a business fact."""
    return read_diagnostic(row, peers).get("reason", "")


def read_diagnostics(rows: list[dict]) -> dict:
    """Restrict route changes to fully settled read sets. Preserve evidence by ID."""
    gaps, retained = [], []
    runs, tasks = set(), set()
    for row in rows:
        if (not isinstance(row, dict) or not isinstance(row.get("child_run_id"), str)
                or not isinstance(row.get("child_task_id"), str)
                or row["child_run_id"] in runs or row["child_task_id"] in tasks):
            return {}
        runs.add(row.get("child_run_id"))
        tasks.add(row.get("child_task_id"))
        out = _bound_output(row)
        if not out:
            return {}
        detail = _diagnostic(row, rows, out)
        ref = {k: row.get(k) for k in ("call_id", "child_run_id", "tool_id", "action")}
        if detail.get("reason"):
            gaps.append({**ref, **detail})
        elif receipt_read_complete(row, peers=rows):
            retained.append({**ref, **detail, "verified": receipt_verified(row)})
        else:
            return {}
    return {"gaps": gaps, "retained": retained} if gaps else {}


def ordered_call_ids(calls):
    return sorted(calls, key=lambda key: (calls[key].get("created_at", ""), key))


def read_rows(runtime):
    """Match the committed receipt order even if the SQL JSON object changed key order."""
    calls = runtime.get("calls")
    if not isinstance(calls, dict) or any(
        not isinstance(row, dict) or not isinstance(key, str) or not key or row.get("call_id", key) != key
        or not isinstance(row.get("created_at", ""), str) for key, row in calls.items()
    ):
        return []
    return [dict(calls[key], call_id=key) for key in ordered_call_ids(calls)]


def settled_read_stop(runtime, rows=None):
    """Only complete, bound read failures can drain a stopped turn without new admissions."""
    from xcagi_core import reservation_settled, runtime_budget_stop_reason

    from app.domain.task_lifecycle.runtime_receipts import model_unsettled

    budget = runtime_budget_stop_reason(runtime)
    stalled = (runtime.get("react_progress") or {}).get("blocked_reason") == "react_no_progress_exhausted"
    if (not (budget in {"tool_loop_detected", "tool_call_budget_exhausted"} or not budget and stalled)
            or runtime.get("waiting_input") or runtime.get("model_reconciliation_required")
            or runtime.get("model_call_limit") or model_unsettled(runtime)):
        return {}
    stored = read_rows(runtime)
    if not stored or rows is not None and stored != rows:
        return {}
    if any(not reservation_settled(row) or row.get("isolated_artifact")
           or row.get("read_only") is not True
           or row.get("state") == "completed" and not receipt_verified(row) for row in stored):
        return {}
    return read_diagnostics(stored)


def progress_message(diagnostics: dict) -> str:
    reads = diagnostics.get("retained", [])
    if not reads:
        return ""
    actions = "、".join(dict.fromkeys(f"{r['tool_id']}.{r['action']}" for r in reads[-4:]))
    return f"已保留 {len(reads)} 份读取回执（{actions}），其中独立核验 {sum(bool(r['verified']) for r in reads)} 份。"


def recovered_read_candidate(rows: list[dict]) -> bool:
    """Review progress after a settled rejection without changing any original status."""
    if any(row.get("state") in {"failed", "blocked"} for row in rows) and read_diagnostics(rows):
        return True
    if read_failure_batch(rows, receipt_verified, StepOutputs, True):
        return True
    if len(rows) < 2 or not all(row.get("read_only") is True for row in rows):
        return False
    if not receipt_read_complete(rows[-1], peers=rows):
        return False
    declined = False
    for row in rows[:-1]:
        if receipt_read_complete(row, peers=rows):
            continue
        if _declined_read(row):
            declined = True
        elif row.get("state") != "failed" or not terminal_read_failure([row]):
            return False
    return declined
