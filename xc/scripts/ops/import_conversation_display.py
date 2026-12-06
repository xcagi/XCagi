"""Import independently reviewed display-state rows into the configured host database.

Run from xc: python -m scripts.ops.import_conversation_display SOURCE.jsonl REVIEW.json
Add --apply to commit. The source is always opened read-only. The review must
identify the source_sha256 and a rows array with one object per attested line:
line (one-based), sha256 (including the original line ending), user_id,
conversation_id, tenant_id (positive integer or null for a verified personal
scope), mod_id (empty string for a verified host scope), and evidence (a stable
reference to the operator-reviewed source of the row's ownership).
Unlisted lines are opaque. Existing settings and deletion markers take precedence.
Each accepted source row and its review receipt commit together; reruns can
resume an interrupted import without overwriting later user actions.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from app.application.conversation_state_service import ConversationStateService
from app.request_active_mod_ctx import normalize_active_mod_id


def _unique_fields(fields):
    obj = dict(fields)
    if len(obj) != len(fields):
        raise ValueError("Duplicate JSON field")
    return obj


def _validate_review(entry: dict[str, Any]) -> None:
    tenant = entry["tenant_id"]
    mod = entry["mod_id"]
    if (
        type(entry["line"]) is not int
        or entry["line"] <= 0
        or type(entry["user_id"]) is not int
        or entry["user_id"] <= 0
        or (tenant is not None and (type(tenant) is not int or tenant <= 0))
        or not isinstance(mod, str)
        or normalize_active_mod_id(mod) != mod
        or not isinstance(entry["conversation_id"], str)
        or not entry["conversation_id"].strip()
        or not isinstance(entry["evidence"], str)
        or not entry["evidence"].strip()
        or not isinstance(entry["sha256"], str)
        or len(entry["sha256"]) != 64
    ):
        raise ValueError("Incomplete or invalid display-state review")


def _checked_state(raw: bytes, entry: dict[str, Any]) -> dict[str, Any]:
    if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
        raise ValueError("Reviewed line no longer matches the approved bytes")
    row = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_fields)
    flags = ("is_pinned", "is_hidden", "is_followed")
    if (
        not isinstance(row, dict)
        or type(row.get("user_id")) is not int
        or row["user_id"] != entry["user_id"]
        or row.get("conversation_id") != entry["conversation_id"]
        or any(type(row.get(flag)) is not bool for flag in flags)
        or type(row.get("unread_count")) is not int
        or row["unread_count"] < 0
    ):
        raise ValueError("Reviewed owner, conversation or display fields do not match")
    return {key: row[key] for key in ("user_id", "conversation_id", *flags, "unread_count")}


def import_reviewed(source: Path, review: Path, *, apply: bool = False) -> dict[str, int]:
    manifest = json.loads(review.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
    entries: dict[int, dict[str, Any]] = {}
    legacy_identities = set()
    if not isinstance(manifest["rows"], list):
        raise ValueError("Review rows must be a list")
    for entry in manifest["rows"]:
        _validate_review(entry)
        identity = (entry["user_id"], entry["conversation_id"])
        if entry["line"] in entries or identity in legacy_identities:
            raise ValueError("Ambiguous duplicate legacy owner/conversation")
        entries[entry["line"]] = entry
        legacy_identities.add(identity)

    source_digest = hashlib.sha256()
    checked = []
    total = 0
    with source.open("rb") as stream:
        for total, raw in enumerate(stream, start=1):
            source_digest.update(raw)
            entry = entries.get(total)
            if entry is not None:
                checked.append((entry, _checked_state(raw, entry)))
    digest = source_digest.hexdigest()
    if digest != manifest["source_sha256"] or len(checked) != len(entries):
        raise ValueError("Review references a different or incomplete source file")
    counts = Counter(unreviewed=total - len(checked))
    for entry, state in checked:
        service = ConversationStateService(
            tenant_id=str(entry["tenant_id"] or ""), mod_id=entry["mod_id"]
        )
        outcome = service.import_reviewed_state(
            state,
            source_file_sha256=digest,
            source_line_number=entry["line"],
            source_line_sha256=entry["sha256"],
            evidence=entry["evidence"],
            apply=apply,
        )
        counts[outcome] += 1
    return dict(counts)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("source", type=Path)
    parser.add_argument("review", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(import_reviewed(args.source, args.review, apply=args.apply), sort_keys=True))


if __name__ == "__main__":
    main()
