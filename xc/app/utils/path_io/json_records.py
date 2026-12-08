"""Compact JSON record encoding and persisted content digests."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def encode_json_line(payload: dict[str, Any]) -> str:
    """Preserve Unicode and terminate each compact record with one newline."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"


def canonical_digest(value: Any) -> str:
    """SHA-256 of strict, sorted compact JSON encoded as UTF-8."""
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    ).hexdigest()
