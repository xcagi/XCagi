#!/usr/bin/env python3
"""Repair employee deep links and the single public homepage data route."""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

CONF = Path("/etc/nginx/conf.d/xiu-ci.com.conf")
# Only routes owned by the management console. Do not catch assets, API calls,
# downloads or the older /admin/* routes served by the market on the apex.
ROUTES = (
    "employee-workbench|employee-workspace|workflow-employee-space(?:/stitch-full)?"
    "|duty-roster-graph|market-overview"
)
SERVER = re.compile(r"(?m)^([ \t]*)server_name[ \t]+([^;#\n]+);[ \t]*(?:#[^\n]*)?$")
BEGIN = "## XCAGI_ADMIN_LINKS_BEGIN"
END = "## XCAGI_ADMIN_LINKS_END"


def patch(text: str) -> str:
    # Install server-phase rewrites before a server-wide www -> apex return.
    # Nginx appends the original query string automatically for 'rewrite'.
    clean = re.sub(rf"(?ms)^[ \t]*{BEGIN}\n.*?^[ \t]*{END}\n", "", text)
    if BEGIN in clean or END in clean:
        raise ValueError("incomplete XCAGI admin links block")
    if not any("xiu-ci.com" in m[2].split() for m in SERVER.finditer(clean)):
        raise ValueError("canonical xiu-ci.com server_name missing")
    # The scheduled updater does not install the full corporate pages block.
    # Allow only the generated summary. Leave existing locations in control.
    has_site_data = re.search(
        r"(?m)^\s*location\s+(?:(?:\^~|=)\s+)?/site/data/(?:public-site\.json)?\s*\{", clean
    )

    def insert(match: re.Match) -> str:
        names = set(match[2].split())
        if not names.intersection({"xiu-ci.com", "www.xiu-ci.com"}):
            return match[0]
        target = "https://www.xiu-ci.com/admin/$1 redirect;"
        lines = [BEGIN, f"rewrite ^/({ROUTES})/?$ {target}"]
        if "xiu-ci.com" in names:
            lines += [
                "if ($host = xiu-ci.com) {",
                f"    rewrite ^/admin/({ROUTES})/?$ {target}",
                "}",
            ]
            if not has_site_data:
                lines += [
                    "location = /site/data/public-site.json {",
                    "    root /root/成都修茈科技有限公司;",
                    "    default_type application/json;",
                    "    add_header Cache-Control no-cache;",
                    "    try_files $uri =404;",
                    "}",
                ]
        return match[0] + "".join("\n" + match[1] + line for line in [*lines, END])

    return SERVER.sub(insert, clean)


def install(conf: Path, *, reload: bool) -> None:
    path = conf.resolve(strict=True)
    before = path.read_text(encoding="utf-8")
    after = patch(before)
    if before == after:
        return
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        backup = Path(temp) / "original"
        candidate = Path(temp) / "candidate"
        shutil.copy2(path, backup)
        candidate.write_text(after, encoding="utf-8")
        shutil.copymode(path, candidate)
        candidate.replace(path)
        try:
            subprocess.run(["nginx", "-t"], check=True)
            if reload:
                subprocess.run(["systemctl", "reload", "nginx"], check=True)
        except BaseException:
            backup.replace(path)
            raise
    print("updated xiu-ci.com admin links")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reload", action="store_true", help="reload only when changed")
    install(CONF, reload=parser.parse_args().reload)
