#!/usr/bin/env python3
"""Advance the daily product version after the daily changelog PR is merged."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

XC = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(XC))
from scripts.dev.verify_version_anchors import canonical_version  # noqa: E402

CATALOG = XC / "config/download_release.json"
VERSION_FILE = XC / "VERSION.md"
CHANGELOG = XC / "CHANGELOG.md"
SCOPE = "para-nightly"


def run(*command: str | Path) -> None:
    subprocess.run([str(item) for item in command], cwd=XC, check=True)


def next_daily_version(current: str) -> str:
    """Advance the charter's four-part decimal product sequence."""
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]){3}", current):
        raise ValueError("nightly release requires a canonical four-part decimal version")
    parts = [int(part) for part in current.split(".")]
    parts[3] += 1
    for index in (3, 2, 1):
        if parts[index] == 10:
            parts[index] = 0
            parts[index - 1] += 1
    return ".".join(map(str, parts))


def prepared_today(catalog: dict, day: str) -> bool:
    return any(
        row.get("publication_scope") == SCOPE and row.get("date") == day
        for row in catalog.get("release_history", [])
    )


def prepare(day: str, main_sha: str) -> int:
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    if prepared_today(catalog, day):
        print(json.dumps({"skipped": True, "reason": f"candidate already prepared for {day}"}))
        return 0

    current = canonical_version()
    version = next_daily_version(current)
    if any(row.get("version") == version for row in catalog.get("release_history", [])):
        raise ValueError(f"release version {version} is already reserved")

    lines = VERSION_FILE.read_text(encoding="utf-8").splitlines(keepends=True)
    anchor = next(i for i, line in enumerate(lines) if "**XCAGI 稳定产品版本**" in line)
    if f"`{current}`" not in lines[anchor]:
        raise ValueError("stable product version row does not match canonical version")
    lines[anchor] = lines[anchor].replace(f"`{current}`", f"`{version}`", 1)
    VERSION_FILE.write_text("".join(lines), encoding="utf-8")

    changelog = CHANGELOG.read_text(encoding="utf-8")
    changelog, count = re.subn(
        r"(?m)^## Unreleased[ \t]*$",
        f"## Unreleased\n- 每日更新日志归档（{day}），候选版本 {version} 进入全端构建。",
        changelog,
        count=1,
    )
    if not count:
        raise ValueError("changelog must contain an Unreleased section")
    CHANGELOG.write_text(changelog, encoding="utf-8")

    catalog["release_ready"] = False
    catalog["release_history"].insert(
        0,
        {
            "kind": "release",
            "publication_state": "candidate",
            "publication_scope": SCOPE,
            "version": version,
            "date": day,
            "title": f"每日候选 {version}",
            "channel": "候选构建",
            "notes": ["待全端候选构建、签名回执和渠道读回。"],
            "platforms": [
                "Windows x64",
                "macOS arm64/x64",
                "Android",
                "iOS",
                "HarmonyOS",
            ],
            "provenance": {"repository": "xcagi/XCagi", "integrated_main": main_sha},
        },
    )
    CATALOG.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    run(sys.executable, "scripts/dev/version_sync.py", "--apply")
    run(sys.executable, "scripts/dev/product_lines_status.py", "generate")
    run(sys.executable, "scripts/dev/ssot_cli.py", "check", "version", "product-lines")
    print(json.dumps({"skipped": False, "previous": current, "version": version}))
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--day", required=True, help="Asia/Shanghai date, YYYY-MM-DD")
    parser.add_argument("--main-sha", required=True, help="current origin/main commit")
    args = parser.parse_args()
    sys.exit(prepare(args.day, args.main_sha))


if __name__ == "__main__":
    main()
