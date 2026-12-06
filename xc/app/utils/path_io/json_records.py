"""Shared compact JSONL record encoding."""

from __future__ import annotations

import json
from typing import Any


def encode_json_line(payload: dict[str, Any]) -> str:
    """Preserve Unicode and terminate each compact record with one newline."""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
