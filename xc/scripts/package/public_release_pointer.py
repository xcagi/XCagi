"""Promote one public JSON pointer with a durable snapshot and guarded rollback."""

import argparse
import fcntl
import hashlib
import json
import os
import stat
import sys
import tempfile
from pathlib import Path


def _sync_dir(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_file(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp_path = Path(temp.name)
        try:
            os.fchmod(temp.fileno(), mode)
            temp.write(data)
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(temp_path, path)
            _sync_dir(path.parent)
        finally:
            temp_path.unlink(missing_ok=True)


def _regular_or_missing(path):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(mode):
        raise ValueError(f"expected regular file: {path.name}")
    return True


def _read(path):
    return path.read_bytes() if _regular_or_missing(path) else None


def _digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _replace(path, data):
    if data is None:
        path.unlink(missing_ok=True)
        _sync_dir(path.parent)
    else:
        mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
        _write_file(path, data, mode)
    if _read(path) != data:
        raise OSError("public pointer readback failed")


def pointer_transaction(target, archive, lock=None, *, snapshot=False, source=None, restore=False):
    if sum((snapshot, source is not None, restore)) != 1:
        raise ValueError("select exactly one publication operation")
    target = Path(target).absolute()
    if target.is_symlink():
        raise ValueError("the pointer must be a regular file")
    actual = target.resolve()
    lock = Path(lock) if lock is not None else actual.with_name("." + actual.name + ".lock")
    _regular_or_missing(lock)
    with lock.open("a+b") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        if target.resolve() != actual:
            raise ValueError("target or archived bytes changed")
        archive = Path(archive)
        if archive.is_symlink():
            raise ValueError("archive must be a directory, not a symbolic link")
        manifest = archive / "snapshot.json"
        previous_file = archive / "previous"
        replacement_file = archive / "replacement"
        has_snapshot = _regular_or_missing(manifest)
        _regular_or_missing(previous_file)
        has_replacement = _regular_or_missing(replacement_file)
        current = _read(actual)
        if snapshot and not has_snapshot:
            if has_replacement:
                raise ValueError("archive contains a replacement without its snapshot")
            archive.mkdir(mode=0o700, parents=True, exist_ok=True)
            _sync_dir(archive.parent)
            if current is not None:
                _write_file(previous_file, current, 0o600)
            else:
                previous_file.unlink(missing_ok=True)
            record = {"target": str(target), "resolved": str(actual), "sha256": _digest(current)}
            _write_file(manifest, json.dumps(record).encode(), 0o600)
            return
        record = json.loads(manifest.read_bytes())
        previous = _read(previous_file)
        if (record["target"], record["resolved"], record["sha256"]) != (
            str(target),
            str(actual),
            _digest(previous),
        ):
            raise ValueError("target or archived bytes changed")
        replacement = _read(replacement_file)
        if restore:
            if current == previous:
                return
            if replacement is None or current != replacement:
                raise ValueError("another publication owns the current pointer")
            _replace(actual, previous)
            return
        if snapshot:
            if current != previous:
                raise ValueError("target or archived bytes changed")
            return
        incoming = _read(Path(source))
        if incoming is None:
            raise ValueError("promotion source is missing")
        if not isinstance(json.loads(incoming), dict):
            raise ValueError("expected a JSON object")
        if replacement is not None and replacement != incoming:
            raise ValueError("archive belongs to another publication")
        if replacement == incoming and current == incoming:
            return
        if current != previous:
            raise ValueError("target or archived bytes changed")
        _write_file(replacement_file, incoming, 0o600)
        try:
            _replace(actual, incoming)
        except OSError:
            if _read(actual) == incoming and incoming != previous:
                _replace(actual, previous)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--snapshot", action="store_true")
    action.add_argument("--restore", action="store_true")
    action.add_argument("--promote-source", type=Path)
    parser.add_argument("--pointer-target", type=Path, required=True)
    parser.add_argument("--archive-dir", type=Path, required=True)
    parser.add_argument("--publication-lock", type=Path)
    args = parser.parse_args()
    try:
        pointer_transaction(
            args.pointer_target,
            args.archive_dir,
            args.publication_lock,
            snapshot=args.snapshot,
            source=args.promote_source,
            restore=args.restore,
        )
    except (OSError, ValueError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
