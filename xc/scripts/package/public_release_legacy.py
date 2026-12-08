"""Check pre-journal pointer archives once, under the publication lock."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import NamedTuple

from public_release_pointer import _digest, _read


class _Pointer(NamedTuple):
    target: Path
    original: str | None
    proposed: str
    current: str | None
    recorded_write: bool
    same_location: bool


def _records(attempt):
    if attempt.is_symlink() or not attempt.is_dir():
        raise ValueError("expected an archive directory")
    numbered = {}
    for entry in attempt.glob("pointer-*"):
        match = re.fullmatch(r"pointer-(0|[1-9][0-9]*)", entry.name)
        if not match or entry.is_symlink() or not entry.is_dir():
            raise ValueError("invalid numbered pointer archive")
        numbered[int(match[1])] = entry

    # The old helper fsynced replacement before the public write. A crash while
    # making the initial snapshots has no public effects and needs no migration.
    if not any(_read(entry / "replacement") is not None for entry in numbered.values()):
        return []
    if sorted(numbered) != list(range(len(numbered))):
        raise ValueError("incomplete pointer archive sequence")

    proposals = {}
    records = []
    for directory in numbered.values():
        snapshot = json.loads(_read(directory / "snapshot.json") or b"null")
        if not isinstance(snapshot, dict):
            raise ValueError("missing snapshot")
        target = Path(snapshot["target"])
        if (
            not target.is_absolute()
            or ".." in target.parts
            or target.name not in {"manifest.json", "download-release.json"}
        ):
            raise ValueError("invalid pointer location")
        original = _digest(_read(directory / "previous"))
        if original != snapshot["sha256"]:
            raise ValueError("snapshot checksum mismatch")
        if target.name not in proposals:
            data = _read(attempt / target.name)
            if data is None or not isinstance(json.loads(data), dict):
                raise ValueError("missing or invalid proposal")
            proposals[target.name] = _digest(data)
        proposed = proposals[target.name]
        written = _digest(_read(directory / "replacement"))
        if written is not None and written != proposed:
            raise ValueError("archived replacement differs from proposal")
        actual = target.resolve()
        records.append(
            _Pointer(
                actual,
                original,
                proposed,
                _digest(_read(target)),
                written is not None,
                str(actual) == snapshot["resolved"],
            )
        )
    return records


def _explained_by_history(records, verified):
    # Old archives have no group commit marker. Only a complete set of writes
    # still observable on disk can vouch for a superseding publication's bytes.
    if all(r.same_location and r.current == r.original for r in records):
        return True
    if all(r.same_location and r.current == r.proposed for r in records):
        return True
    remaining = [r for r in records if (r.target, r.current) not in verified]
    if not remaining:
        return True
    # A prior stable release can explain the old half of an interrupted update.
    # Require evidence of a different third value before discounting a pointer.
    superseded = any(
        (r.target, r.current) in verified and r.current not in (r.original, r.proposed)
        for r in records
    )
    if not superseded:
        return False
    rolled_back = all(r.same_location and r.current == r.original for r in remaining)
    published = all(
        r.same_location and r.recorded_write and r.current == r.proposed for r in remaining
    )
    return rolled_back or published


def check_legacy_baseline(promotion_root):
    """Refuse ambiguous old groups without replaying or modifying legacy evidence."""
    groups = {}
    verified = set()
    for attempt in Path(promotion_root).iterdir():
        if not re.fullmatch(r"[0-9]+-[0-9]+", attempt.name):
            continue
        try:
            records = _records(attempt)
        except (KeyError, OSError, ValueError, TypeError) as exc:
            raise ValueError(f"inspect legacy publication {attempt.name}: {exc}") from exc
        if records:
            groups[attempt.name] = records
            if all(
                r.same_location and r.recorded_write and r.current == r.proposed for r in records
            ):
                verified.update((r.target, r.current) for r in records)
    # A restored attempt can also vouch for originally absent versioned paths
    # when every surviving original belongs to an independently coherent release.
    for records in groups.values():
        if all(
            r.same_location
            and r.current == r.original
            and (r.current is None or (r.target, r.current) in verified)
            for r in records
        ):
            verified.update((r.target, r.current) for r in records)
    for attempt_name, records in groups.items():
        if not _explained_by_history(records, verified):
            raise ValueError(
                f"unresolved legacy publication {attempt_name}: inspect its original "
                "pointer snapshots and reconcile the live consumers before retrying"
            )
