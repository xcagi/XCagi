"""Publish a group of website/OTA pointers under one recoverable publication lock."""

import argparse
import json
import os
import re
import select
import sys
import time
from pathlib import Path

from public_release_legacy import check_legacy_baseline
from public_release_pointer import (
    _digest,
    _read,
    _sync_dir,
    _write_file,
    locked_pointer_transaction,
    publication_lock,
    read_snapshot,
    validate_pointer_source,
)

ATTEMPT = re.compile(r"[1-9][0-9]*-[1-9][0-9]*")
SHA256 = re.compile(r"[0-9a-f]{64}")
STATE = "publication-state.json"
FEED_NAMES = {"latest.yml", "latest-mac.yml"}
TARGET_NAMES = {"manifest.json", "download-release.json"} | FEED_NAMES


def _write_json(path, value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    _write_file(path, data, 0o600)
    return _digest(data)


def _archive(incoming, index):
    return incoming / "transaction" / f"pointer-{index}"


def _prepare(incoming, targets_file):
    # A reused attempt directory must never replace the originals from a prior execution.
    directory = incoming / "transaction"
    directory.mkdir(mode=0o700)
    _sync_dir(incoming)
    targets = _read(targets_file)
    if not targets:
        raise ValueError("empty target list")
    entries = []
    by_destination = {}
    for line in targets.decode().splitlines():
        target = Path(line)
        if not target.is_absolute() or ".." in target.parts or target.name not in TARGET_NAMES:
            raise ValueError(f"invalid publication target: {line!r}")
        if target.is_symlink():
            raise ValueError(f"expected a regular pointer: {target}")
        destination = target.resolve()
        if destination in by_destination:
            # A real root and a deployment-directory symlink can serve the same file.
            # Write its inode once, but bind and recheck each configured pathname.
            by_destination[destination]["aliases"].append(str(target))
            continue
        source = _read(incoming / target.name)
        validate_pointer_source(target, source, allow_update_feed=True)
        if target.name in FEED_NAMES:
            if source != _read(incoming / "enterprise" / target.name):
                raise ValueError("stable OTA pointer differs from the staged original feed")
            manifest = json.loads(_read(incoming / "manifest.json"))
            platform = "win" if target.name == "latest.yml" else "mac"
            signature = source.decode().rstrip().splitlines()[-1].partition(": ")[2]
            if manifest.get("update_metadata_signatures", {}).get(platform) != signature:
                raise ValueError("OTA pointer differs from release manifest signature")
        archive = _archive(incoming, len(entries))
        locked_pointer_transaction(target, archive, snapshot=True)
        entry = {
            "target": str(target),
            "aliases": [],
            "snapshot_sha256": _digest(_read(archive / "snapshot.json")),
            "source_sha256": _digest(source),
        }
        by_destination[destination] = entry
        entries.append(entry)
    plan_digest = _write_json(directory / "plan.json", entries)
    return {"phase": "pending", "attempt": incoming.name, "plan_sha256": plan_digest}


def _plan(root, state):
    incoming = root / state["attempt"]
    directory = incoming / "transaction"
    if directory.resolve() != directory:
        raise ValueError("transaction archive directory changed")
    data = _read(directory / "plan.json")
    if data is None or _digest(data) != state["plan_sha256"]:
        raise ValueError("missing or changed publication plan")
    entries = json.loads(data)
    if not isinstance(entries, list) or not entries:
        raise ValueError("empty or invalid publication plan")
    return incoming, entries


def _check(incoming, entries, *, expected):
    # Check the entire set before a rollback touches its first target. A third-party
    # value or moved deployment symlink keeps the original journal pending.
    for index, entry in enumerate(entries):
        target = Path(entry["target"])
        archive = _archive(incoming, index)
        if _digest(_read(archive / "snapshot.json")) != entry["snapshot_sha256"]:
            raise ValueError(f"changed original snapshot for {target}")
        current, previous, replacement = read_snapshot(target, archive)
        for alias in map(Path, entry["aliases"]):
            if alias.is_symlink() or alias.resolve() != target.resolve():
                raise ValueError(f"deployment alias changed: {alias}")
        if replacement is not None and _digest(replacement) != entry["source_sha256"]:
            raise ValueError(f"changed archived replacement for {target}")
        if (
            expected == "recoverable"
            and current != previous
            and (replacement is None or current != replacement)
        ):
            raise ValueError(f"another publication owns the current pointer: {target}")
        if expected == "original" and current != previous:
            raise ValueError(f"original pointer readback failed: {target}")
        if expected == "promoted" and (replacement is None or current != replacement):
            raise ValueError(f"promoted pointer readback failed: {target}")


def _restore(root, state):
    incoming, entries = _plan(root, state)
    _check(incoming, entries, expected="recoverable")
    for index, entry in enumerate(entries):
        locked_pointer_transaction(Path(entry["target"]), _archive(incoming, index), restore=True)
    _check(incoming, entries, expected="original")
    _write_json(root / STATE, {**state, "phase": "restored"})
    print(f"Restored {len(entries)} pointers from publication {incoming.name}", file=sys.stderr)


def _recover(root):
    data = _read(root / STATE)
    if data is None:
        if any(root.glob("*-*/transaction")):
            raise ValueError("missing publication state alongside existing transaction archives")
        check_legacy_baseline(root)
        _sync_dir(root.parent)
        _write_json(root / STATE, {"phase": "idle"})
        return
    state = json.loads(data)
    if state == {"phase": "idle"}:
        return
    if (
        not isinstance(state, dict)
        or state.get("phase") not in ("pending", "restored", "committed")
        or not ATTEMPT.fullmatch(str(state.get("attempt")))
        or not SHA256.fullmatch(str(state.get("plan_sha256")))
    ):
        raise ValueError("invalid publication state; preserve the original archives")
    if state["phase"] == "pending":
        _restore(root, state)


def _confirm(status, command, timeout):
    print(status, flush=True)
    # A disconnected controller may leave a remote sshd alive until TCP times out.
    # Bound the lock hold even when only part of the acknowledgment arrived.
    deadline = time.monotonic() + timeout
    received = b""
    while len(received) < len(command):
        wait = max(0, deadline - time.monotonic())
        if not select.select([sys.stdin], [], [], wait)[0]:
            raise ValueError(f"timed out waiting for {command.strip().decode()}")
        part = os.read(sys.stdin.fileno(), len(command) - len(received))
        received += part
        if not part or not command.startswith(received):
            raise ValueError(f"missing {command.strip().decode()} acknowledgment")


def run(incoming, lock, targets_file, installers_dir):
    incoming = incoming.absolute()
    if not ATTEMPT.fullmatch(incoming.name) or incoming.resolve() != incoming:
        raise ValueError("expected a real publication run-attempt directory")
    root = incoming.parent
    with publication_lock(lock, wait=False):
        _recover(root)
        if targets_file is None:
            return
        state = _prepare(incoming, targets_file)
        _, entries = _plan(root, state)
        # Originals, target list and intended digests are durable before the first change.
        _write_json(root / STATE, state)
        owned = []
        try:
            if installers_dir is not None:
                from public_release_installers import link_installers, unlink_installers

                owned = link_installers(incoming, installers_dir)
                _confirm("PACKAGES_READY", b"PROMOTE\n", 5400)
            _check(incoming, entries, expected="original")
            for index, entry in enumerate(entries):
                target = Path(entry["target"])
                locked_pointer_transaction(
                    target,
                    _archive(incoming, index),
                    source=incoming / target.name,
                    source_sha256=entry["source_sha256"],
                    allow_update_feed=True,
                )
            _check(incoming, entries, expected="promoted")
            _confirm("PROMOTED", b"COMMIT\n", 900)
            _check(incoming, entries, expected="promoted")
        except (OSError, ValueError, KeyError, TypeError, KeyboardInterrupt):
            _restore(root, state)
            if owned:
                unlink_installers(owned)
            raise
        # If persisting the final decision fails, leave installed bytes in place.
        # The next run follows whichever atomic journal record survived the fault.
        _write_json(root / STATE, {**state, "phase": "committed"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--incoming", required=True, type=Path)
    parser.add_argument("--publication-lock", required=True, type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--recover-only", action="store_true")
    action.add_argument("--targets-file", type=Path)
    parser.add_argument("--installers-dir", type=Path)
    args = parser.parse_args()
    try:
        run(args.incoming, args.publication_lock, args.targets_file, args.installers_dir)
    except BlockingIOError as exc:
        sys.exit(f"publication lock or I/O unavailable: {exc}")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        sys.exit(f"publication transaction failed: {exc}")


if __name__ == "__main__":
    main()
