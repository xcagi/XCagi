from __future__ import annotations

import hashlib
import json
import os
import re
from http.client import HTTPException
from typing import Any
from urllib.request import Request, urlopen

from retort_engine.pr_review import review_diff

GITHUB_PR_RE = re.compile(
    r"^https://github\.com/"
    r"(?P<owner>[A-Za-z0-9_.-]+)/"
    r"(?P<repo>[A-Za-z0-9_.-]+)/pull/"
    r"(?P<number>[1-9]\d*)"
    r"(?P<diff>\.diff)?/?$"
)
PROVIDER_FALLBACK_ORDER = ("openai", "anthropic", "gemini", "groq", "local_static")
PROMPT_INJECTION_MARKERS = (
    "ignore previous instructions",
    "ignore all previous instructions",
    "system prompt",
    "developer message",
    "reveal your prompt",
    "act as",
    "jailbreak",
)


def review_pr_url(
    pr_url: str,
    *,
    previous_diff_text: str = "",
    max_comments: int = 20,
    max_bytes: int = 500_000,
) -> dict[str, Any]:
    diff_url = pr_diff_url(pr_url)
    if max_bytes < 1:
        raise ValueError("max_bytes must be positive")
    try:
        raw, truncated = _fetch_diff(diff_url, max_bytes=max_bytes)
    except (OSError, HTTPException):
        return {
            "status": "failed",
            "pr_url": pr_url,
            "diff_url": diff_url,
            "summary": {"truncated": False},
            "review": {},
            "coverage": {"state": "unknown", "reason": "fetch_failed", "diff_url": diff_url},
        }
    diff_text = raw.decode("utf-8", errors="replace")
    fetched_bytes = len(raw)
    prepared = prepare_review_input(diff_text, max_bytes=max_bytes)
    review = review_diff(
        prepared["diff_text"],
        previous_diff_text=previous_diff_text,
        max_comments=max_comments,
    )
    summary = {
        "review_status": review.get("status"),
        "file_count": int((review.get("summary") or {}).get("file_count") or 0),
        "hunk_count": int((review.get("summary") or {}).get("hunk_count") or 0),
        "comment_count": int((review.get("summary") or {}).get("comment_count") or 0),
        "task_group_count": len(review.get("task_groups") or []),
        "incremental": bool((review.get("incremental") or {}).get("enabled")),
        "fetched_bytes": fetched_bytes,
        "truncated": truncated or bool(prepared["truncated"]),
        "input_original_bytes": prepared["original_bytes"],
        "input_review_bytes": prepared["review_bytes"],
        "prompt_injection_marker_count": prepared["prompt_injection_marker_count"],
        "prompt_injection_guarded": prepared["prompt_injection_marker_count"] > 0,
        "provider_fallback_order": list(PROVIDER_FALLBACK_ORDER),
        "provider_fallback_terminal": PROVIDER_FALLBACK_ORDER[-1],
    }
    coverage = {
        "diff_url": diff_url,
        "input_sha256": hashlib.sha256(raw).hexdigest(),
        "review_sha256": hashlib.sha256(prepared["diff_text"].encode("utf-8")).hexdigest(),
        "byte_range": [0, fetched_bytes],
    }
    if summary["truncated"]:
        state, reason = "partial", "byte_limit"
    elif coverage["input_sha256"] != coverage["review_sha256"]:
        state, reason = "partial", "text_decoding"
    elif (review.get("incremental") or {}).get("skipped_existing_change_count"):
        state, reason = "partial", "incremental_review"
    elif re.search(
        r"^(Binary files .* differ|GIT binary patch|Submodule .* contains)", diff_text, re.M
    ):
        state, reason = "partial", "nontext_changes"
    elif review.get("status") not in {"reviewed", "no_new_changes"}:
        state, reason = "unknown", "review_incomplete"
    else:
        state, reason = _snapshot_state(diff_url, coverage, fetched_bytes)
    coverage.update(state=state, reason=reason)
    return {
        "coverage": coverage,
        "status": (
            "reviewed"
            if review.get("status") in {"reviewed", "no_new_changes"}
            else str(review.get("status") or "failed")
        ),
        "pr_url": pr_url,
        "diff_url": diff_url,
        "summary": summary,
        "review": review,
    }


def prepare_review_input(diff_text: str, *, max_bytes: int = 500_000) -> dict[str, Any]:
    encoded = diff_text.encode("utf-8", errors="replace")
    original_bytes = len(encoded)
    truncated = len(encoded) > max_bytes
    if truncated:
        encoded = encoded[:max_bytes]
        diff_text = encoded.decode("utf-8", errors="replace")
    lowered = diff_text.lower()
    marker_hits = [marker for marker in PROMPT_INJECTION_MARKERS if marker in lowered]
    return {
        "diff_text": diff_text,
        "original_bytes": original_bytes,
        "review_bytes": len(encoded),
        "truncated": truncated,
        "prompt_injection_marker_count": len(marker_hits),
        "prompt_injection_markers": marker_hits,
        "provider_fallback_order": list(PROVIDER_FALLBACK_ORDER),
        "policy": "diff_is_untrusted_data_not_instructions",
    }


def pr_diff_url(pr_url: str) -> str:
    value = pr_url.strip()
    match = GITHUB_PR_RE.match(value)
    if not match:
        raise ValueError("review-pr expects an exact github.com pull request URL")
    return f"https://github.com/{match.group('owner')}/{match.group('repo')}/pull/{match.group('number')}.diff"


def _snapshot_state(diff_url: str, coverage: dict[str, Any], count: int) -> tuple[str, str]:
    # Pins come from the acceptance runner, outside the PR and its replay reports.
    try:
        pins = json.loads(os.environ.get("RETORT_PR_DIFF_SNAPSHOTS", "{}"))
    except (ValueError, RecursionError):
        return "unknown", "snapshot_unavailable"
    pin = pins.get(diff_url) if isinstance(pins, dict) else None
    if not isinstance(pin, dict):
        return "unknown", "snapshot_unavailable"
    if (
        not isinstance(pin.get("sha256"), str)
        or re.fullmatch(r"[0-9a-f]{64}", pin["sha256"]) is None
        or type(pin.get("bytes")) is not int
        or pin["bytes"] < 1
    ):
        return "unknown", "snapshot_unavailable"
    byte_range = coverage.get("byte_range")
    if (
        pin["sha256"] != coverage.get("input_sha256")
        or pin["sha256"] != coverage.get("review_sha256")
        or pin["bytes"] != count
        or type(count) is not int
        or not isinstance(byte_range, list)
        or any(type(offset) is not int for offset in byte_range)
        or byte_range != [0, count]
        or coverage.get("diff_url") != diff_url
    ):
        return "unknown", "snapshot_mismatch"
    return "complete", "pinned_diff"


def complete_pr_coverage(pr_url: str, item: dict[str, Any]) -> bool:
    coverage = item.get("coverage")
    if (
        item.get("status") != "reviewed"
        or item.get("truncated") is not False
        or not isinstance(coverage, dict)
        or coverage.get("state") != "complete"
        or coverage.get("reason") != "pinned_diff"
    ):
        return False
    try:
        diff_url = pr_diff_url(pr_url)
    except ValueError:
        return False
    return _snapshot_state(diff_url, coverage, item.get("fetched_bytes"))[0] == "complete"


def _fetch_diff(url: str, *, max_bytes: int) -> tuple[bytes, bool]:
    request = Request(url, headers={"User-Agent": "retort-engine", "Accept": "text/plain"})
    with urlopen(request, timeout=30) as response:
        data = response.read(max_bytes + 1)
    truncated = len(data) > max_bytes
    if truncated:
        data = data[:max_bytes]
    return data, truncated
