#!/usr/bin/env python3
"""创建分支 + commit + push + 开 PR。"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict


def _run(cmd: list, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, check=True, **kwargs)


def create_branch_commit_pr(
    *,
    files_dir: Path,
    branch_name: str,
    proposal: Dict[str, Any],
) -> str:
    """创建分支 + 添加文件 + commit + push + 开 PR。返回 PR URL。"""
    repo = os.environ.get("GITHUB_REPO", "")
    if not repo:
        raise RuntimeError("GITHUB_REPO env var not set")

    configured = os.environ.get("MODSTORE_DEPLOY_ROOT")
    if not configured:
        raise RuntimeError("MODSTORE_DEPLOY_ROOT is required to publish a store employee pack")
    store = Path(configured).expanduser().resolve(strict=True)
    pack_name = proposal.get("employee_pack", {}).get("name", "")
    if not isinstance(pack_name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", pack_name):
        raise ValueError("invalid employee pack name")
    # Resolve origin from this checkout before selecting a branch or writing files.
    origin = _run(["git", "remote", "get-url", "--push", "origin"], cwd=store).stdout.strip()
    match = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?",
        origin,
        re.I,
    )
    if not match or match[1].casefold() != repo.casefold():
        raise RuntimeError("store checkout push origin differs from GITHUB_REPO")
    target_dir = store / "catalog_data" / "files" / f"{pack_name}@1.0.0"
    if not target_dir.resolve().is_relative_to(store):
        raise ValueError("catalog directory escapes store")
    _run(["git", "checkout", "-b", branch_name], cwd=store)
    target_dir.mkdir(parents=True, exist_ok=True)
    for f in files_dir.iterdir():
        if f.is_file():
            target = target_dir / f.name
            if target.is_symlink():
                raise ValueError("employee pack destination contains a symlink")
            shutil.copy2(f, target)
    _run(["git", "add", "--", str(target_dir)], cwd=store)
    _run(
        [
            "git",
            "commit",
            "-m",
            f"feat(employee_pack): add {pack_name}\n\nProposal-ID: {proposal.get('proposal_id')}",
        ],
        cwd=store,
    )
    _run(["git", "push", "origin", branch_name], cwd=store)

    # 开 PR
    pr_url = _run(
        [
            "gh",
            "pr",
            "create",
            "--repo",
            repo,
            "--head",
            branch_name,
            "--base",
            "main",
            "--title",
            f"[ai-implement] {pack_name}",
            "--body",
            f"Auto-implemented employee pack from proposal {proposal.get('proposal_id')}",
            "--label",
            "ai-implemented",
        ],
        cwd=store,
    )
    return pr_url.stdout.strip()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--files-dir", required=True)
    parser.add_argument("--branch-name", required=True)
    parser.add_argument("--proposal", required=True)
    args = parser.parse_args()
    proposal = json.loads(Path(args.proposal).read_text(encoding="utf-8"))
    pr_url = create_branch_commit_pr(
        files_dir=Path(args.files_dir),
        branch_name=args.branch_name,
        proposal=proposal,
    )
    print(pr_url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
