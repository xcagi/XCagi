"""Prepare a release candidate from Para's completed main integration batch."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

FHD = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(FHD))

from scripts.ci.para_pr_integration import REPOSITORY, SHANGHAI, github, integration_queue
from scripts.dev.verify_version_anchors import canonical_version
from scripts.dev.version_sync import replace_file_bytes, sync

CATALOG = FHD / "config/download_release.json"


def completed_batch(queue: dict[int, str], now: datetime, read=github) -> dict:
    day = now.astimezone(SHANGHAI).date()
    if not queue:
        return {"reason": "empty_integration_queue"}
    source = read("git/ref/heads/main")["object"]["sha"]
    if not re.fullmatch(r"[0-9a-f]{40}", source):
        raise ValueError("invalid main SHA from GitHub")
    receipts = []
    current_window = False
    for number, expected_head in queue.items():
        pull = read(f"pulls/{number}")
        base = pull.get("base") or {}
        merge = pull.get("merge_commit_sha") or ""
        if (
            pull.get("number") != number
            or pull.get("merged") is not True
            or base.get("ref") != "main"
            or (base.get("repo") or {}).get("full_name", "").casefold() != REPOSITORY.casefold()
            or (pull.get("head") or {}).get("sha") != expected_head
            or not re.fullmatch(r"[0-9a-f]{40}", merge)
            or not pull.get("merged_at")
        ):
            return {"reason": "missing_exact_merge_receipt", "pr": number}
        if read(f"compare/{merge}...{source}").get("status") not in {
            "ahead",
            "identical",
        }:
            return {"reason": "merge_not_on_main", "pr": number}
        merged_at = datetime.fromisoformat(pull["merged_at"].replace("Z", "+00:00"))
        local = merged_at.astimezone(SHANGHAI)
        current_window |= local.date() == day and 2 <= local.hour < 5
        receipts.append((number, expected_head, merge))
    if not current_window:
        return {"reason": "no_new_merge_in_current_window"}
    digest = hashlib.sha256(json.dumps(receipts).encode()).hexdigest()[:16]
    return {"source": source, "branch": f"automation/para-release-{day}-{digest}"}


def _checkout_repository(source: str) -> str:
    git = ["git", "-C", str(FHD)]
    head = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    if not re.fullmatch(r"[0-9a-f]{40}", source) or head != source:
        raise ValueError("release candidate must use the verified main checkout")
    origin = subprocess.check_output([*git, "remote", "get-url", "origin"], text=True).strip()
    match = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)(xcagi/(?:XCagi|XCMAX))(?:\.git)?/?",
        origin,
        re.IGNORECASE,
    )
    if not match:
        raise ValueError("unknown candidate source repository")
    slug = match[1].casefold()
    if os.environ.get("GITHUB_REPOSITORY", slug).casefold() != slug:
        raise ValueError("workflow repository differs from the candidate checkout")
    return REPOSITORY if slug == REPOSITORY.casefold() else "xcagi/XCagi"


def prepare_candidate(source: str, day: str) -> str:
    repository = _checkout_repository(source)
    current = canonical_version()
    if not re.fullmatch(r"\d+(?:\.\d+){3}", current):
        raise ValueError("nightly release requires a four-part product version")
    prefix, patch = current.rsplit(".", 1)
    version = f"{prefix}.{int(patch) + 1}"
    version_file = FHD / "VERSION.md"
    changelog = FHD / "CHANGELOG.md"
    desktop = FHD / ".github/workflows/release-desktop.yml"
    mac = FHD / ".github/workflows/release-desktop-mac-ota.yml"
    paths = [version_file, changelog, desktop, mac, CATALOG]
    # Only the original XCMAX layout has a second release-train consumer.
    mirror = FHD.parent / "成都修茈科技有限公司/xc/config/release_train.json"
    if repository == REPOSITORY:
        paths.append(mirror)
    originals = {path: path.read_bytes() for path in paths}
    catalog = json.loads(originals[CATALOG])
    if any(
        row.get("version") == current
        and row.get("publication_scope") == "para-nightly"
        and row.get("publication_state") == "candidate"
        for row in catalog["release_history"]
    ):
        raise ValueError(f"release candidate {current} is still awaiting completion")
    if any(row.get("version") == version for row in catalog["release_history"]):
        raise ValueError(f"release version {version} is already reserved")

    updated = {path: raw.decode("utf-8") for path, raw in originals.items()}
    lines = updated[version_file].splitlines(keepends=True)
    anchor = next(i for i, line in enumerate(lines) if "**XCAGI 稳定产品版本**" in line)
    lines[anchor] = lines[anchor].replace(f"`{current}`", f"`{version}`", 1)
    updated[version_file] = "".join(lines)

    # Validate every dependent file before reserving a new candidate.
    for path, option, replacement in (
        (desktop, f'- "{current}"', f'- "{version}"\n          - "{current}"'),
        (mac, f'options: ["{current}"', f'options: ["{version}", "{current}"'),
    ):
        default = f'default: "{current}"'
        if default not in updated[path] or option not in updated[path]:
            raise ValueError(f"missing current version choices in {path.name}")
        updated[path] = (
            updated[path]
            .replace(default, f'default: "{version}"', 1)
            .replace(option, replacement, 1)
        )
    updated[changelog], count = re.subn(
        r"(?m)^## Unreleased[ \t]*(\r?)$",
        lambda heading: f"{heading[0]}\n- Para 集成批次候选版本 {version}。{heading[1]}",
        updated[changelog],
        count=1,
    )
    if not count:
        raise ValueError("candidate changelog must contain an Unreleased section")
    if mirror in originals:
        train = json.loads(updated[mirror])
        train["current"] = version
        updated[mirror] = json.dumps(train, ensure_ascii=False, indent=2) + "\n"

    # Version projections remain owned by sync; register only the new history and intent.
    catalog["release_ready"] = False
    catalog["release_history"].insert(
        0,
        {
            "kind": "release",
            "publication_state": "candidate",
            "publication_scope": "para-nightly",
            "version": version,
            "date": day,
            "title": f"Para 集成候选 {version}",
            "channel": "候选构建",
            "notes": ["待冻结原包、Para 复测和正式渠道读回。"],
            "platforms": ["Windows x64", "macOS arm64/x64", "Android", "iOS"],
            "provenance": {"repository": repository, "integrated_main": source},
        },
    )
    updated[CATALOG] = json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"
    written = []
    try:
        for path, content in updated.items():
            if path.read_bytes() != originals[path]:
                raise OSError(f"candidate input changed during preparation: {path}")
            replace_file_bytes(path, content.encode("utf-8"))
            written.append(path)
        if sync(apply=True):
            raise RuntimeError("version anchors did not synchronize")
    except (OSError, RuntimeError):
        for path in reversed(written):
            try:
                if path.read_bytes() == updated[path].encode("utf-8"):
                    replace_file_bytes(path, originals[path])
                else:
                    print(f"preserved concurrent candidate edit: {path}", file=sys.stderr)
            except OSError as error:
                print(f"could not restore candidate input {path}: {error}", file=sys.stderr)
        raise
    return version


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare", metavar="INTEGRATED_MAIN_SHA")
    args = parser.parse_args()
    now = datetime.now(SHANGHAI)
    if args.prepare:
        result = {"version": prepare_candidate(args.prepare, now.date().isoformat())}
    else:
        result = completed_batch(
            integration_queue(os.environ.get("XCMAX_MAIN_MERGE_QUEUE", "")), now
        )
    rendered = json.dumps(result, ensure_ascii=False)
    print(rendered)
    if not args.prepare and (summary := os.environ.get("GITHUB_STEP_SUMMARY")):
        with open(summary, "a", encoding="utf-8") as stream:
            print(f"### Para 凌晨合入核对\n\n`{rendered}`", file=stream)
    if output := os.environ.get("GITHUB_OUTPUT"):
        with open(output, "a", encoding="utf-8") as stream:
            for key, value in result.items():
                print(f"{key}={value}", file=stream)


if __name__ == "__main__":
    main()
