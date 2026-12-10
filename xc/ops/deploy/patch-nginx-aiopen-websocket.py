#!/usr/bin/env python3
"""Idempotently enable WebSocket upgrade for the admin AIOPEN cursor channel."""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

LOCATION = """location = /api/aiopen/ws {
    include /etc/nginx/snippets/security-headers.conf;
    proxy_pass http://127.0.0.1:5100;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header Cookie $http_cookie;
    proxy_set_header Authorization $http_authorization;
    proxy_buffering off;
    proxy_connect_timeout 10s;
    proxy_send_timeout 3600s;
    proxy_read_timeout 3600s;
}

"""
REQUIRED_DIRECTIVES = (
    "proxy_pass http://127.0.0.1:5100;",
    "proxy_http_version 1.1;",
    "proxy_set_header Upgrade $http_upgrade;",
    'proxy_set_header Connection "upgrade";',
    "proxy_set_header Host $host;",
    "proxy_set_header X-Forwarded-Proto $scheme;",
    "proxy_read_timeout 3600s;",
)


def _existing_block(text: str) -> str | None:
    match = re.search(r"location\s*=\s*/api/aiopen/ws\s*\{", text)
    if match is None:
        return None
    start = match.start()
    body_start = text.index("{", match.start()) + 1
    end = text.index("\n}", body_start)
    return text[start : end + 2]


def patch_text(text: str) -> tuple[str, bool]:
    existing = _existing_block(text)
    if existing is not None:
        missing = [directive for directive in REQUIRED_DIRECTIVES if directive not in existing]
        if missing:
            raise ValueError(f"unexpected existing /api/aiopen/ws block; missing: {missing}")
        return text, False

    marker = "location ^~ /api/ {"
    if text.count(marker) != 1:
        raise ValueError("expected exactly one generic location ^~ /api/ block")
    return text.replace(marker, LOCATION + marker, 1), True


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "conf",
        nargs="?",
        default="/etc/nginx/snippets/admin-console-www.inc.conf",
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    path = Path(args.conf)
    if not path.is_file():
        print(f"not found: {path}", file=sys.stderr)
        return 2
    text = path.read_text(encoding="utf-8")
    try:
        patched, changed = patch_text(text)
    except ValueError as exc:
        print(f"refusing to patch: {exc}", file=sys.stderr)
        return 3
    if not changed:
        print("AIOPEN WebSocket location already configured")
        return 0
    if args.dry_run:
        print(LOCATION)
        return 0
    backup = path.with_suffix(path.suffix + f".bak.aiopen-ws.{datetime.now():%Y%m%d_%H%M%S}")
    shutil.copy2(path, backup)
    path.write_text(patched, encoding="utf-8")
    print(f"updated {path}; backup {backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
