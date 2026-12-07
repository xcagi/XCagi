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
from scripts.release.public_release_notes import daily_public_notes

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
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)(xcagi/XCagi)(?:\.git)?/?",
        origin,
        re.IGNORECASE,
    )
    if not match:
        raise ValueError("unknown candidate source repository")
    slug = match[1].casefold()
    if os.environ.get("GITHUB_REPOSITORY", slug).casefold() != slug:
        raise ValueError("workflow repository differs from the candidate checkout")
    return REPOSITORY


def _candidate_workflow(source: str, current: str, candidate: str) -> str:
    # Keep comments, other dispatch inputs and every release gate byte-for-byte.
    # PyYAML is installed by the candidate preparation job, not the queue reader.
    import yaml

    node = yaml.compose(source, Loader=yaml.BaseLoader)
    for key in ("on", "workflow_dispatch", "inputs", "version"):
        if not isinstance(node, yaml.MappingNode) or source[node.start_mark.index] == "&":
            raise ValueError("missing or aliased release workflow_dispatch version input")
        children = [child for name, child in node.value if name.value == key]
        if len(children) != 1:
            raise ValueError("missing or ambiguous release workflow_dispatch version input")
        node = children[0]
    if not isinstance(node, yaml.MappingNode) or source[node.start_mark.index] == "&":
        raise ValueError("invalid or aliased release version input")
    fields = {key.value: value for key, value in node.value}
    default, options = fields.get("default"), fields.get("options")
    if (
        len(fields) != len(node.value)
        or getattr(fields.get("type"), "value", None) != "choice"
        or not isinstance(default, yaml.ScalarNode)
        or not isinstance(options, yaml.SequenceNode)
        or not options.value
    ):
        raise ValueError("invalid release version choice input")

    available = [option.value for option in options.value]
    limit = tuple(map(int, current.split(".")))
    if (
        any(not isinstance(v, str) or not re.fullmatch(r"\d+(?:\.\d+){3}", v) for v in available)
        or len(set(available)) != len(available)
        or default.value not in available
        or any(tuple(map(int, v.split("."))) > limit for v in available)
    ):
        raise ValueError("invalid or future release version choice")

    if any(source[item.start_mark.index] == "&" for item in (default, options, *options.value)):
        raise ValueError("release version choices must use independent YAML values")

    first = options.value[0].start_mark
    separator = ", "
    if not options.flow_style:
        line_start = source.rfind("\n", 0, first.index) + 1
        prefix = source[line_start:first.index]
        if not re.fullmatch(r" *- +", prefix):
            raise ValueError("unsupported release version options indentation")
        newline = "\r\n" if source[:line_start].endswith("\r\n") else "\n"
        separator = newline + prefix

    additions = [candidate] if current in available else [candidate, current]
    insert = "".join(json.dumps(value) + separator for value in additions)
    edits = [
        (first.index, first.index, insert),
        (default.start_mark.index, default.end_mark.index, json.dumps(candidate)),
    ]
    for start, end, value in sorted(edits, reverse=True):
        source = source[:start] + value + source[end:]
    return source


def next_daily_version(current: str) -> str:
    """Advance the charter's four-part decimal product sequence."""
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]){3}", current):
        raise ValueError("nightly release requires a canonical four-part decimal product version")
    components = [int(part) for part in current.split(".")]
    components[3] += 1
    for index in (3, 2, 1):
        if components[index] == 10:
            components[index] = 0
            components[index - 1] += 1
    return ".".join(map(str, components))


def prepare_candidate(source: str, day: str) -> str:
    repository = _checkout_repository(source)
    current = canonical_version()
    version = next_daily_version(current)
    version_file = FHD / "VERSION.md"
    changelog = FHD / "CHANGELOG.md"
    desktop = FHD / ".github/workflows/release-desktop.yml"
    mac = FHD / ".github/workflows/release-desktop-mac-ota.yml"
    paths = [version_file, changelog, desktop, mac, CATALOG]
    originals = {path: path.read_bytes() for path in paths}
    catalog = json.loads(originals[CATALOG])
    if any(
        row.get("version") == current
        and row.get("publication_scope") == "para-nightly"
        and row.get("publication_state") == "candidate"
        for row in catalog["release_history"]
    ):
        raise ValueError(f"release candidate {current} is still awaiting completion")
    if any(
        row.get("publication_scope") == "para-nightly"
        and row.get("date") == day
        for row in catalog["release_history"]
    ):
        raise ValueError(f"daily release candidate already allocated for {day}")
    if any(row.get("version") == version for row in catalog["release_history"]):
        raise ValueError(f"release version {version} is already reserved")

    updated = {path: raw.decode("utf-8") for path, raw in originals.items()}
    lines = updated[version_file].splitlines(keepends=True)
    anchor = next(i for i, line in enumerate(lines) if "**XCAGI 稳定产品版本**" in line)
    lines[anchor] = lines[anchor].replace(f"`{current}`", f"`{version}`", 1)
    updated[version_file] = "".join(lines)

    # Validate every dependent file before reserving a new candidate.
    for path in (desktop, mac):
        updated[path] = _candidate_workflow(updated[path], current, version)
    updated[changelog], count = re.subn(
        r"(?m)^## Unreleased[ \t]*(\r?)$",
        lambda heading: f"{heading[0]}\n- Para 集成批次候选版本 {version}。{heading[1]}",
        updated[changelog],
        count=1,
    )
    if not count:
        raise ValueError("candidate changelog must contain an Unreleased section")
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
            "notes": [*daily_public_notes(FHD, day), "待冻结原包、Para 复测和正式渠道读回。"],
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
