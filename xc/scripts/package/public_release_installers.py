"""Link only checksum-verified, immutable installers while holding the publication lock."""

import hashlib
import os
import re
import stat
from pathlib import Path

from public_release_pointer import _regular_or_missing, _sync_dir


def _sha256(path):
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        os.fsync(stream.fileno())
        return digest.hexdigest()


def unlink_installers(owned):
    for source, destination in owned:
        if _regular_or_missing(destination) and source.samefile(destination):
            destination.unlink()
            _sync_dir(destination.parent)


def link_installers(incoming, destination_dir):
    """Reuse byte-identical public packages. Record only links this invocation creates."""
    sources = incoming / "enterprise"
    expected = {}
    for line in (incoming / "SHA256SUMS").read_text().splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([\w.-]+)", line, flags=re.ASCII)
        if not match or match[2] in (".", "..") or match[2] in expected:
            raise ValueError("invalid or duplicate installer checksum entry")
        expected[match[2]] = match[1]
    if not expected or set(expected) != {source.name for source in sources.iterdir()}:
        raise ValueError("installer directory differs from checksum list")
    destination_dir = Path(destination_dir)
    destination_dir.mkdir(parents=True, exist_ok=True)
    _sync_dir(destination_dir.parent)
    owned = []
    try:
        for name, digest in expected.items():
            source, destination = sources / name, destination_dir / name
            if not _regular_or_missing(source) or _sha256(source) != digest:
                raise ValueError(f"installer checksum mismatch: {name}")
            try:
                os.link(source, destination)
            except FileExistsError:
                if not _regular_or_missing(destination) or _sha256(destination) != digest:
                    raise ValueError(
                        f"existing public installer differs: {name}; preserve the public bytes "
                        "and reconcile the original release before retrying"
                    )
            else:
                owned.append((source, destination))
            # Only already verified public installers may gain read access.
            # Repair reused 0600 files in place, without replacing their inode.
            mode = stat.S_IMODE(destination.stat().st_mode)
            if mode & 0o444 != 0o444:
                destination.chmod(mode | 0o444)
        # Preserve the public package-set check previously performed by the relay,
        # without reading the bytes of the already verified hard links again.
        if set(expected) != {
            item.name for item in destination_dir.iterdir() if not item.name.startswith(".")
        }:
            raise ValueError("public installer directory differs from checksum list")
        _sync_dir(destination_dir)
    except (OSError, ValueError):
        unlink_installers(owned)
        raise
    return owned
