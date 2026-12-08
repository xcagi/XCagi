"""Pure serialization and time helpers for mobile relay state."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

DESKTOP_ONLINE_LEASE_SECONDS = 30


def _lease_cutoff(now: str, seconds: int) -> str:
    """Derive a lease boundary from the operation's recorded UTC timestamp."""
    return (datetime.fromisoformat(now) - timedelta(seconds=seconds)).isoformat()


def _utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _utc_after(seconds: int) -> str:
    return (
        (datetime.now(UTC) + timedelta(seconds=max(60, int(seconds))))
        .replace(microsecond=0)
        .isoformat()
    )


def _epoch_from_iso(value: str) -> int:
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except (TypeError, ValueError):
        return int(time.time())


def _relay_port(value: Any) -> int | None:
    """Return 0 for an unspecified port, None for an invalid advertised port."""
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        digits = value.strip()
        if not digits.isascii() or not digits.isdecimal():
            return None
        digits = digits.lstrip("0") or "0"
        if len(digits) > 5:
            return None
        value = int(digits)
    if isinstance(value, int) and 0 <= value <= 65535:
        return value
    return None


def _json_dumps(value: Any) -> str:
    return json.dumps(value if isinstance(value, (dict, list)) else {}, ensure_ascii=False)


def _json_loads(value: Any) -> dict[str, Any]:
    if not value:
        return {}
    try:
        loaded = json.loads(str(value))
    except (TypeError, json.JSONDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _row_dict(row: Any) -> dict[str, Any]:
    data = dict(row or {})
    if "task_id" in data:
        data.pop("presence_scope", None)  # The authorization snapshot stays in the task ledger.
    for key in ("capabilities_json", "payload_json", "result_json"):
        if key in data:
            data[key.removesuffix("_json")] = _json_loads(data.pop(key))
    return data


def _public_base_url(raw: str, *, default_base_url: str) -> str:
    """Normalize an explicit URL or one supplied by the composition root.

    This domain helper does not read deployment topology or environment state.
    """
    value = (raw or "").strip() or (default_base_url or "").strip()
    if not value:
        raise ValueError("relay base URL is not configured")
    if not value.startswith(("http://", "https://")):
        value = f"https://{value}"
    return value.rstrip("/") + "/"


GIT_OP_KINDS = (
    "git.merge",
    "git.diff",
    "git.diff.structured",
    "git.discard",
    "git.log",
    "git.cancel",
)
