"""Draft PR delivery from an approved GitHub origin, including read-only CI observation."""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable
from urllib.parse import quote, urlsplit


def github_repository(origin: str) -> str:
    """Parse normal Git HTTPS/SSH remotes without exposing authentication data."""
    if origin.startswith("git@github.com:"):
        path = origin.removeprefix("git@github.com:")
    else:
        url = urlsplit(origin)
        if (
            url.hostname != "github.com"
            or url.query
            or url.fragment
            or (url.scheme, url.port)
            not in {("https", None), ("https", 443), ("ssh", None), ("ssh", 22)}
        ):
            raise ValueError("创建草稿 PR 需要已登记的 GitHub origin")
        path = url.path.removeprefix("/")
    repository = path.removesuffix("/").removesuffix(".git")
    if not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}", repository
    ) or repository.split("/")[1] in {".", ".."}:
        raise ValueError("无效的 GitHub 仓库地址")
    return repository


def _gh(*args: str, payload: dict | None = None):
    result = subprocess.run(
        ["gh", *args],
        env={
            **os.environ,
            "GH_HOST": "github.com",
            "GH_PROMPT_DISABLED": "1",
            "GH_NO_UPDATE_NOTIFIER": "1",
        },
        input=json.dumps(payload) if payload is not None else None,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=True,
        timeout=90,
    )
    return json.loads(result.stdout)


def _reference(pr: dict, repository: str, head: str, base: str, commit: str) -> dict:
    number = pr["number"]
    url = f"https://github.com/{repository}/pull/{number}"
    if (
        type(number) is not int
        or number <= 0
        or pr["html_url"].lower() != url.lower()
        or any(
            pr[side]["repo"]["full_name"].lower() != repository.lower() for side in ("base", "head")
        )
        or pr["base"]["ref"] != base
        or pr["head"]["ref"] != head
        or pr["head"]["sha"] != commit
    ):
        raise ValueError("GitHub PR 与已授权仓库、分支或提交不符")
    return {
        "number": number,
        "url": pr["html_url"],
        "repository": repository,
        "base": base,
        "head": head,
        "commit": commit,
        "draft": pr["draft"],
    }


def _ci_status(repository: str, number: int, commit: str) -> str:
    try:
        view = _gh(
            "pr",
            "view",
            str(number),
            "--repo",
            f"github.com/{repository}",
            "--json",
            "headRefOid,statusCheckRollup",
        )
        if view["headRefOid"] != commit:
            return "unknown"
        states = [
            str(check.get("conclusion") or check.get("state") or check.get("status", "")).upper()
            for check in view["statusCheckRollup"]
        ]
        if not states:
            return "not_reported"
        if any(
            state
            in {
                "FAILURE",
                "ERROR",
                "TIMED_OUT",
                "CANCELLED",
                "ACTION_REQUIRED",
                "STALE",
                "STARTUP_FAILURE",
            }
            for state in states
        ):
            return "failed"
        if any(
            state in {"PENDING", "QUEUED", "IN_PROGRESS", "EXPECTED", "WAITING", "REQUESTED"}
            for state in states
        ):
            return "pending"
        if all(state in {"SUCCESS", "NEUTRAL", "SKIPPED"} for state in states):
            return "passed" if "SUCCESS" in states else "not_run"
    except (OSError, TypeError, KeyError, ValueError, subprocess.SubprocessError):
        pass
    return "unknown"


def ensure_draft_pr(
    *,
    repository: str,
    head: str,
    base: str,
    base_commit: str,
    commit: str,
    before_create: Callable[[], None] | None = None,
) -> dict:
    endpoint = f"repos/{repository}/pulls"
    owner = repository.split("/", maxsplit=1)[0]

    def existing() -> list:
        return _gh(
            "api",
            "--hostname",
            "github.com",
            "--method",
            "GET",
            endpoint,
            "-f",
            f"head={owner}:{head}",
            "-f",
            f"base={base}",
            "-f",
            "state=open",
        )

    base_tip = _gh(
        "api", "--hostname", "github.com", f"repos/{repository}/branches/{quote(base, safe='')}"
    )
    if base_tip["commit"]["sha"] != base_commit:
        raise ValueError("GitHub 基线已变化，需要重新审批")
    matches = existing()
    if not matches:
        if before_create is not None:
            before_create()
        try:
            # A public PR reveals only task branch / commit identities.
            pr = _gh(
                "api",
                "--hostname",
                "github.com",
                "--method",
                "POST",
                endpoint,
                "--input",
                "-",
                payload={
                    "head": head,
                    "base": base,
                    "draft": True,
                    "title": f"小 X 工程交付 {commit[:12]}",
                    "body": f"已完成工作区验证。任务分支 `{head}`，提交 `{commit}`。",
                },
            )
            matches = [pr]
        except (OSError, ValueError, subprocess.SubprocessError):
            # The server might have created it even when the response was lost.
            matches = existing()
    if len(matches) != 1:
        raise ValueError("无法唯一核对任务分支的草稿 PR")
    pr = _reference(matches[0], repository, head, base, commit)
    if (
        pr["draft"] is not True
        or matches[0]["state"] != "open"
        or matches[0]["base"]["sha"] != base_commit
    ):
        raise ValueError("原分支没有对应的开放草稿 PR")
    pr["base_commit"] = base_commit
    pr["ci_status"] = _ci_status(repository, pr["number"], commit)
    return pr


def verify_pr(
    receipt: dict,
    *,
    repository: str,
    head: str,
    base: str,
    commit: str,
    require_merged: bool = False,
) -> bool:
    number = receipt["number"]
    if type(number) is not int or number <= 0 or receipt.get("draft") is not True:
        return False
    pr = _gh("api", "--hostname", "github.com", f"repos/{repository}/pulls/{number}")
    if require_merged and not pr.get("merged_at"):
        return False
    observed = _reference(pr, repository, head, base, commit)
    # CI and draft/review state can advance after delivery. Identify the same immutable revision.
    return all(
        observed[key] == receipt[key]
        for key in ("repository", "head", "base", "commit", "url", "number")
    )
