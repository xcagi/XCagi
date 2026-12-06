#!/usr/bin/env python3
"""List the remote download pointers owned by the configured public sites."""

from __future__ import annotations

import os
import sys
from pathlib import PurePosixPath


def pointer_targets(setting: str) -> list[str]:
    targets = []
    for entry in (setting.strip() or "/var/lib/xcmax-public").split(","):
        root = entry.strip()
        path = PurePosixPath(root)
        if (
            not path.is_absolute()
            or len(path.parts) < 2
            or ".." in path.parts
            or not all(ch.isalnum() or ch in " /_-." for ch in root)
        ):
            raise ValueError(f"invalid remote public site directory: {root!r}")
        target = str(path / "download-release.json")
        if target not in targets:
            targets.append(target)
    return targets


if __name__ == "__main__":
    try:
        print("\n".join(pointer_targets(os.environ.get("XCMAX_PUBLIC_SITE_LIVE_ROOTS", ""))))
    except ValueError as error:
        sys.exit(str(error))
