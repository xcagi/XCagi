#!/usr/bin/env python3
"""Advance the daily product version after the daily changelog PR is merged."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

XC = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(XC))
from scripts.dev.verify_version_anchors import canonical_version  # noqa: E402
from scripts.release.para_nightly_release import next_daily_version  # noqa: E402
from scripts.release.public_release_notes import daily_public_notes  # noqa: E402

SCOPE = "para-nightly"


def prepared_today(catalog: dict, day: str) -> bool:
    return any(
        row.get("publication_scope") == SCOPE and row.get("date") == day
        for row in catalog.get("release_history", [])
    )


def _unchanged_since_daily_candidate(root: Path, catalog: dict, current: str, main_sha: str) -> bool:
    """Compare against the commit that first recorded the current daily candidate."""
    records = [
        row for row in catalog.get("release_history", [])
        if row.get("publication_scope") == SCOPE and row.get("version") == current
    ]
    if not records:
        return False
    if len(records) != 1:
        raise ValueError("ambiguous previous daily candidate")
    row = records[0]
    provenance = row.get("provenance") or {}
    source = provenance.get("integrated_main")
    if (provenance.get("repository") != "xcagi/XCagi" or not isinstance(source, str)
            or not re.fullmatch(r"[0-9a-f]{40}", source)):
        raise ValueError("previous daily candidate has no verifiable main source")
    subprocess.run(["git", "merge-base", "--is-ancestor", source, main_sha], cwd=root, check=True)
    path = f"{XC.name}/config/download_release.json"

    def recorded(revision: str) -> bool:
        data = json.loads(subprocess.check_output(["git", "show", f"{revision}:{path}"], cwd=root))
        return any(
            item.get("publication_scope") == SCOPE and item.get("version") == current
            and item.get("date") == row["date"] and item.get("provenance") == provenance
            for item in data.get("release_history", [])
        )

    if recorded(source):
        raise ValueError("previous daily candidate already present at its recorded source")
    commits = subprocess.check_output(
        ["git", "rev-list", "--first-parent", "--reverse", f"{source}..{main_sha}", "--", path],
        cwd=root, text=True,
    ).splitlines()
    candidate = next((commit for commit in commits if recorded(commit)), None)
    if candidate is None:
        raise ValueError("previous daily candidate commit could not be verified")
    # The daily log PR is itself a trigger. Its dated Markdown report alone is
    # not a new build input. Keep every other tracked change eligible.
    digit = "[0-9]"
    report = f":(exclude,glob){XC.name}/docs/changelog/{digit * 4}-{digit * 2}-{digit * 2}.md"
    result = subprocess.run(["git", "diff", "--quiet", candidate, main_sha, "--", ".", report], cwd=root)
    if result.returncode not in (0, 1):
        result.check_returncode()
    return result.returncode == 0


def _write_candidate(project: Path, current: str, day: str, main_sha: str) -> str:
    catalog_file = project / "config/download_release.json"
    version_file = project / "VERSION.md"
    changelog_file = project / "CHANGELOG.md"
    catalog = json.loads(catalog_file.read_text(encoding="utf-8"))
    version = next_daily_version(current)
    if any(row.get("version") == version for row in catalog.get("release_history", [])):
        raise ValueError(f"release version {version} is already reserved")

    # The installed HarmonyOS client compares integer build codes for upgrades.
    # Reserve one code in the same isolated write as the daily product version.
    manifest_file = project / "mobile-flutter-poc/ohos/AppScope/app.json5"
    manifest = json.loads(manifest_file.read_bytes())
    app = manifest["app"]
    code = app["versionCode"]
    if app["versionName"] != current or type(code) is not int or not 0 < code < 2**31 - 1:
        raise ValueError("invalid HarmonyOS version or exhausted candidate build code")
    app["versionCode"] = code + 1
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    lines = version_file.read_text(encoding="utf-8").splitlines(keepends=True)
    anchor = next(i for i, line in enumerate(lines) if "**XCAGI 稳定产品版本**" in line)
    if f"`{current}`" not in lines[anchor]:
        raise ValueError("stable product version row does not match canonical version")
    lines[anchor] = lines[anchor].replace(f"`{current}`", f"`{version}`", 1)
    version_file.write_text("".join(lines), encoding="utf-8")

    changelog = changelog_file.read_text(encoding="utf-8")
    changelog, count = re.subn(
        r"(?m)^## Unreleased[ \t]*$",
        f"## Unreleased\n- 每日更新日志归档（{day}），候选版本 {version} 进入全端构建。",
        changelog,
        count=1,
    )
    if not count:
        raise ValueError("changelog must contain an Unreleased section")
    changelog_file.write_text(changelog, encoding="utf-8")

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
            "notes": [*daily_public_notes(project, day), "待全端候选构建、签名回执和渠道读回。"],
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
    catalog_file.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    for arguments in (
        ("scripts/dev/version_sync.py", "--apply"),
        ("../成都修茈科技有限公司/scripts/build_public_site.py",),
        ("scripts/dev/product_lines_status.py", "generate"),
        ("scripts/dev/ssot_cli.py", "check", "version", "product-lines"),
    ):
        subprocess.run([sys.executable, *arguments], cwd=project, check=True)
    return version


def prepare(day: str, main_sha: str) -> int:
    root = XC.parent
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("expected the release day as YYYY-MM-DD")
    refs = ["git", "rev-parse", "HEAD", "refs/remotes/origin/main"]
    if not re.fullmatch(r"[0-9a-f]{40}", main_sha) or subprocess.check_output(
        refs, cwd=root, text=True
    ).splitlines() != [main_sha, main_sha]:
        raise ValueError("candidate source differs from the checked-out main commit")
    path = "config/download_release.json"
    committed = json.loads(subprocess.check_output(
        ["git", "show", f"{main_sha}:{XC.name}/{path}"], cwd=root
    ))
    if prepared_today(committed, day) or prepared_today(json.loads((XC / path).read_bytes()), day):
        print(json.dumps({"skipped": True, "reason": f"candidate already prepared for {day}"}))
        return 0

    current = canonical_version()
    if _unchanged_since_daily_candidate(root, committed, current, main_sha):
        print(json.dumps({"skipped": True, "reason": "no new build inputs since daily candidate",
                          "version": current}))
        return 0
    # Generators update multiple files. Keep their writes off the caller's checkout
    # until every projection and the existing version/product-line checks succeed.
    with tempfile.TemporaryDirectory(prefix="xcagi-nightly-") as directory:
        worktree = Path(directory) / "candidate"
        subprocess.run(["git", "worktree", "add", "--quiet", "--detach", str(worktree), main_sha],
                       cwd=root, check=True)
        try:
            version = _write_candidate(worktree / XC.name, current, day, main_sha)
            subprocess.run(["git", "add", "-A"], cwd=worktree, check=True)
            patch = subprocess.check_output(["git", "diff", "--cached", "--binary", "--full-index",
                                             "--no-ext-diff", "HEAD"], cwd=worktree)
            if subprocess.check_output(refs, cwd=root, text=True).splitlines() != [main_sha, main_sha]:
                raise ValueError("candidate source changed during preparation")
            # git apply rejects a conflicting patch as a whole. Never reset caller files.
            subprocess.run(["git", "apply", "--whitespace=nowarn", "-"], cwd=root,
                           input=patch, check=True)
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(worktree)],
                           cwd=root, check=True)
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
