"""Derive whole-source coverage only from independently verified read windows."""

from __future__ import annotations

import hashlib
import re
from typing import Any

MAX_PAGED_TEXT = 2_000_000


def aggregate_attachment_windows(
    windows: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Join one immutable parser projection; gaps or parser uncertainty fail closed."""
    if len(windows) < 2:
        return None
    binding = None
    parts: dict[int, tuple[int, str]] = {}
    for source in windows.values():
        coverage = source["coverage"]
        start, end, total = (coverage.get(key) for key in ("start", "end", "parsed_chars"))
        digest = coverage.get("parsed_sha256")
        text = source["text"]
        if (
            coverage.get("parser_partial") is not False
            or coverage.get("parser_status") not in (None, "complete")
            or coverage.get("status") == "unknown"
            or any(type(value) is not int for value in (start, end, total))
            or not 0 <= start < end <= total <= MAX_PAGED_TEXT
            or len(text) != end - start
            or not isinstance(digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            or coverage.get("next_offset") != (end if end < total else None)
        ):
            return None
        identity = (source["name"], source["sha256"], digest, total, coverage.get("method"))
        if binding is not None and identity != binding:
            return None
        binding = identity
        part = (end, text)
        if start in parts and parts[start] != part:
            return None
        parts[start] = part
    if binding is None or len(parts) < 2:
        return None
    name, sha, digest, total, method = binding
    cursor = 0
    chunks: list[str] = []
    for start, (end, text) in sorted(parts.items()):
        if start != cursor:
            return None
        chunks.append(text)
        cursor = end
    text = "".join(chunks)
    if cursor != total or hashlib.sha256(text.encode("utf-8")).hexdigest() != digest:
        return None
    return {
        "name": name,
        "sha256": sha,
        "origin": "verified_attachment_segments",
        "text": text,
        "coverage": {
            "status": "complete",
            "parser_status": "complete",
            "parser_partial": False,
            "truncated": False,
            "method": method,
            "start": 0,
            "end": total,
            "parsed_chars": total,
            "parsed_sha256": digest,
            "next_offset": None,
            "aggregated_from": sorted(windows),
        },
    }
