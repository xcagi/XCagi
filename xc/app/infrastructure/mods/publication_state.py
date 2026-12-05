"""Publish a Mod directory and its receipt under the same recoverable per-Mod lock."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import uuid
from pathlib import Path
from typing import Any

from app.infrastructure.mods.uninstall_state import recover_uninstall

JOURNAL = ".publishing.json"
_PENDING = re.compile(r"pending-[0-9a-f]{64}")
_PREVIOUS = re.compile(r"previous-[0-9a-f]{32}")


def write_receipt(path: Path, row: dict[str, Any]) -> None:
    fd, name = tempfile.mkstemp(prefix=".receipt-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(row, stream, ensure_ascii=False, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def read_receipt(path: Path) -> dict[str, Any] | None:
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return row if isinstance(row, dict) else None


def _destination(state: Path, name: str) -> Path:
    if name == "active":
        return state.parent.parent / state.name
    if isinstance(name, str) and (_PENDING.fullmatch(name) or _PREVIOUS.fullmatch(name)):
        return state / name
    raise OSError("Invalid Mod publication destination")


def _identity(path: Path) -> list[int]:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise OSError("Invalid Mod publication tree")
    return [info.st_dev, info.st_ino]


def _receipt_hash(path: Path) -> str | None:
    if path.is_symlink():
        raise OSError("Invalid Mod receipt file")
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return None


def recover_mod_state(state: Path) -> None:
    """Restore the old pair unless the new receipt was atomically published."""
    recover_uninstall(state)
    journal = state / JOURNAL
    if not os.path.lexists(journal):
        return
    if journal.is_symlink() or not journal.is_file():
        raise OSError("Invalid Mod publication journal")
    tx = read_receipt(journal) or {}
    token, pending = tx.get("id"), tx.get("pending")
    original, proposed = tx.get("original"), tx.get("proposed")
    if (
        not isinstance(token, str)
        or not re.fullmatch(r"[0-9a-f]{32}", token)
        or not isinstance(proposed, list)
        or len(proposed) != 2
        or "original" not in tx
        or "receipt_hash" not in tx
        or not isinstance(pending, str)
        or (pending and not _PENDING.fullmatch(pending))
    ):
        raise OSError("Invalid Mod publication journal")
    target = _destination(state, tx.get("destination"))
    source = (state / pending) if pending else None
    incoming = state / (".incoming-" + token)
    backup = state / ("previous-" + token)
    if source == target or backup == target:
        raise OSError("Conflicting Mod publication paths")
    for path in (target, incoming, backup, source):
        if path is not None and os.path.lexists(path) and (path.is_symlink() or not path.is_dir()):
            raise OSError("Invalid Mod publication tree")
    if backup.exists() and _identity(backup) != original:
        raise OSError("Previous Mod directory changed")
    if incoming.exists() and _identity(incoming) != proposed:
        raise OSError("Incoming Mod directory changed")
    receipt_path = state / "receipt.json"
    receipt = read_receipt(receipt_path) or {}
    if receipt.get("publication_id") == token:
        if _identity(target) != proposed or incoming.exists():
            raise OSError("Committed Mod directory changed")
    else:
        if _receipt_hash(receipt_path) != tx["receipt_hash"]:
            raise OSError("Previous Mod receipt changed")

        # Only a target published by this transaction can be moved out. If a
        # previous target existed, its backup is the proof that it was detached.
        if target.exists() and (backup.exists() or original is None):
            if incoming.exists() or _identity(target) != proposed:
                raise OSError("Conflicting Mod publication trees")
            os.replace(target, incoming)
        if backup.exists():
            os.replace(backup, target)
        if original is not None and _identity(target) != original:
            raise OSError("Previous Mod directory is unavailable")
        if incoming.exists():
            if source is None:
                shutil.rmtree(incoming)
            elif not source.exists():
                os.replace(incoming, source)
            else:
                raise OSError("Previous pending Mod directory changed")
        if source is not None and _identity(source) != proposed:
            raise OSError("Previous pending Mod directory is unavailable")
    journal.unlink()


def publish_tree(source: Path, destination: Path, state: Path, row: dict[str, Any]) -> None:
    """Commit when the receipt rename succeeds; the next lock holder can finish recovery."""
    token = uuid.uuid4().hex
    incoming = state / (".incoming-" + token)
    backup = state / ("previous-" + token)
    name = "active" if destination == state.parent.parent / state.name else destination.name
    if _destination(state, name) != destination:
        raise OSError("Invalid Mod publication destination")
    pending = source.name if source.parent == state else ""
    if pending and not _PENDING.fullmatch(pending):
        raise OSError("Invalid pending Mod publication source")
    original = _identity(destination) if os.path.lexists(destination) else None
    journal = state / JOURNAL
    write_receipt(
        journal,
        {
            "id": token,
            "pending": pending,
            "destination": name,
            "original": original,
            "proposed": _identity(source),
            "receipt_hash": _receipt_hash(state / "receipt.json"),
        },
    )
    try:
        os.replace(source, incoming)
        if original is not None:
            os.replace(destination, backup)
        os.replace(incoming, destination)
        write_receipt(state / "receipt.json", dict(row, publication_id=token))
    except OSError:
        recover_mod_state(state)
        raise
    try:
        journal.unlink()
    except OSError:
        # The matching committed receipt lets the next writer retire the journal.
        pass
