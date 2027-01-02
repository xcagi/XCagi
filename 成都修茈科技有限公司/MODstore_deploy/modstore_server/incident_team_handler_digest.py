"""事故小组每个岗位的 handler 输出摘要（脱敏），持久化进 _team_claim，让 ok=false 可追溯。"""

from __future__ import annotations

import re
from typing import Any, Dict, List

from modstore_server.customer_issue_delivery_contract import _para_task_id

_SECRET_VALUE_RE = re.compile(
    r"(?i)(bearer\s+|(?:api[_-]?key|password|passwd|token|secret|authorization)\s*[:=]\s*)"
    r"[^\s,;'\"]+"
)
_TOKEN_SHAPES_RE = re.compile(
    r"(sk-[A-Za-z0-9_\-]{12,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|(?:cst_ro_|pat_)[A-Za-z0-9_\-]{20,}|AKID[A-Za-z0-9]{12,}|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]+)"
)
_SCALAR_KEYS = (
    "handler",
    "executor",
    "ok",
    "success",
    "accepted",
    "completed",
    "outcome",
    "requires_reconciliation",
    "retryable",
    "attempt_id",
    "revision",
    "event_id",
    "tenant_id",
    "user_id",
    "partial",
    "queued",
    "outbox_path",
    "status",
    "execution_status",
    "skipped",
    "reason",
    "error",
    "error_code",
    "failure_kind",
    "summary",
    "output_summary",
    "output_chars",
    "output_status",
    "output_error_code",
    "branch",
    "commit_sha",
    "archive_sha256",
    "merge_commit_sha",
    "output_error",
    "para_task_id",
    "task_id",
    "tool_name",
    "tool_fallback_used",
    "cause",
    "next_step",
    "change_summary",
    "change_request_id",
    "pull_request_url",
)
_TEXT_LIMIT = 300


def redact_text(value: Any, limit: int = _TEXT_LIMIT) -> str:
    from modstore_server.cred_vault import redact

    text = _SECRET_VALUE_RE.sub(r"\1[redacted]", redact(value))
    text = _TOKEN_SHAPES_RE.sub("[redacted]", text)
    return text[:limit]


def _scalar(value: Any) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value
    return redact_text(value)


def _row_digest(row: Any) -> Dict[str, Any]:
    if not isinstance(row, dict):
        return {"handler": "?", "type": type(row).__name__}
    out: Dict[str, Any] = {}
    for key in _SCALAR_KEYS:
        if key in row and row.get(key) not in ("", None):
            out[key] = _scalar(row.get(key))
    for key in ("required_subtask_ids", "planned_devices"):
        if isinstance(row.get(key), list):
            out[key] = [_scalar(value) for value in row[key][:50]]
    if isinstance(row.get("dispatch_failures"), list):
        out["dispatch_failures"] = [
            {key: _scalar(item.get(key)) for key in ("device_id", "error", "status_code")}
            for item in row["dispatch_failures"][:50]
            if isinstance(item, dict)
        ]
    snapshot = row.get("para_result")
    if isinstance(snapshot, dict):
        task_id = _para_task_id(row)
        if task_id:
            out.setdefault("task_id", _scalar(task_id))
        for key in ("branch", "merge_commit_sha"):
            if snapshot.get(key):
                out.setdefault(key, _scalar(snapshot[key]))
    nested = row.get("output")
    if isinstance(nested, dict):
        for key in ("status", "error", "error_code", "summary"):
            if nested.get(key) not in ("", None):
                out[f"output_{key}"] = _scalar(nested.get(key))
                if key == "summary":
                    out.setdefault("summary", out["output_summary"])
    elif nested not in ("", None):
        out["output_chars"] = len(str(nested))
    tried = row.get("codex_models_tried")
    if isinstance(tried, list):
        out["codex_models_tried"] = [
            {k: _scalar(t.get(k)) for k in ("model", "status") if t.get(k)}
            for t in tried[:8]
            if isinstance(t, dict)
        ]
    attempts = row.get("tool_fallback_attempts")
    if isinstance(attempts, list):
        out["tool_fallback_attempts"] = [
            {
                k: _scalar(a.get(k))
                for k in ("tool_name", "status", "error")
                if isinstance(a, dict) and a.get(k) not in ("", None)
            }
            for a in attempts[:5]
        ]
    return out


def change_request_refs(value: Any):
    if isinstance(value, dict):
        if value.get("conflicting_change_requests"):
            yield 0
        if "change_request_id" in value:
            ref = value["change_request_id"]
            yield ref if type(ref) is int and ref > 0 else 0
        for key in ("result", "results", "outputs", "output", "data"):
            yield from change_request_refs(value.get(key))
    elif isinstance(value, list):
        for row in value:
            yield from change_request_refs(row)


def handler_output_digest(result: Any) -> Dict[str, Any]:
    """返回 {status, llm_tokens, cognition_error, outputs:[...]}，不含原始 payload 与密钥。"""
    if not isinstance(result, dict):
        return {"outputs": [], "invalid_result": True}
    raw_nested = result.get("result")
    nested: Dict[str, Any] = raw_nested if isinstance(raw_nested, dict) else {}
    raw_outputs = nested.get("outputs")
    outputs: List[Any] = (
        raw_outputs
        if isinstance(raw_outputs, list)
        else ([result] if result.get("handler") else [])
    )
    digest: Dict[str, Any] = {
        "outputs": [_row_digest(row) for row in outputs[:12]],
    }
    # Keep only an unambiguous structured reference, including asynchronous re-projection.
    refs = set(change_request_refs(result))
    if refs:
        if len(refs) == 1 and 0 not in refs:
            digest["change_request_id"] = refs.pop()
        else:
            digest["conflicting_change_requests"] = True
    for key in ("status", "execution_status", "error", "failure_kind", "poll_error"):
        if result.get(key) not in ("", None):
            digest[key] = _scalar(result.get(key))
    if result.get("handler_failed"):
        digest["handler_failed"] = True
    if "llm_tokens" in result:
        try:
            digest["llm_tokens"] = int(result.get("llm_tokens") or 0)
        except (TypeError, ValueError):
            digest["llm_tokens"] = 0
    if result.get("cognition_error"):
        digest["cognition_error"] = redact_text(result.get("cognition_error"))
    handlers: List[str] = [redact_text(h) for h in nested.get("handlers") or [] if h][:12]
    if handlers:
        digest["handlers"] = handlers
    return digest
