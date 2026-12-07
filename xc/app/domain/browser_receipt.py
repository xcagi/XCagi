"""Keep incomplete evidence delivery distinct from the observed browser outcome."""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any


def evidence_hash(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def assertion_value(kind: str, value: Any) -> Any:
    if kind == "text":
        return re.sub(r"\s+", " ", str(value or "")).strip()
    if kind in {"visible", "checked"} and value in {"true", "false"}:
        return value == "true"
    return value


def observed_assertion(check: dict, actual: Any) -> dict:
    """Retain the actual host observation, without copying private field values."""
    kind = check["kind"]
    expected = assertion_value(kind, check.get("expected"))
    actual = assertion_value(kind, actual)
    return {
        "kind": kind,
        "status": "passed" if type(actual) is type(expected) and actual == expected else "failed",
        "assertion_sha256": evidence_hash(check),
        "expected_sha256": evidence_hash(expected),
        "observed_sha256": evidence_hash(actual),
        "observed_at": time.time(),
    }


def download_display_name(suggested: object, fallback: str) -> str:
    """Return a display-only label; never interpret a webpage name as a path."""
    if not isinstance(suggested, str) or not 1 <= len(suggested) <= 120:
        return fallback
    if suggested != suggested.strip() or suggested.startswith(".") or suggested.endswith("."):
        return fallback
    if not all(char.isalnum() or char in " ._-()" for char in suggested):
        return fallback
    if len(suggested.encode("utf-8")) > 180:
        return fallback
    stem = suggested.split(".", 1)[0].rstrip().upper()
    if stem in {"CON", "PRN", "AUX", "NUL"} or (
        len(stem) == 4 and stem[:3] in {"COM", "LPT"} and stem[3].isdigit()
    ):
        return fallback
    if suggested.rpartition(".")[2].lower() != fallback.rpartition(".")[2].lower():
        return fallback
    return suggested


def mark_delivery_incomplete(result: dict, error_code: str) -> None:
    if "execution_outcome" not in result:
        result["execution_outcome"] = result.get("outcome", "unknown")
        if result.get("error_code"):
            result["execution_error_code"] = result["error_code"]
    result.update(
        success=False,
        outcome="unknown",
        retryable=False,
        reconciliation_required=True,
        delivery_status="incomplete",
        error_code=error_code,
        message="浏览器证据未完整保存；请核对原执行和核验记录，勿重复提交原操作。",
    )
