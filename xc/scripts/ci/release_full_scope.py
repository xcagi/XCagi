"""Plan complete release checks only after verifying the original main checkout."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from pathlib import Path


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def release_scope(root: Path, source: str, env: dict[str, str]) -> dict[str, str]:
    controller = env.get("GITHUB_SHA", "")
    if (
        not re.fullmatch(r"[0-9a-f]{40}", source)
        or not re.fullmatch(r"[0-9a-f]{40}", controller)
        or env.get("GITHUB_EVENT_NAME") != "workflow_dispatch"
        or env.get("GITHUB_REF") != "refs/heads/main"
        or not env.get("GITHUB_SERVER_URL")
        or not env.get("GITHUB_REPOSITORY")
    ):
        raise ValueError("Complete release checks require an exact manual main source")
    expected_origin = env["GITHUB_SERVER_URL"] + "/" + env["GITHUB_REPOSITORY"]
    if (
        git(root, "remote", "get-url", "origin").removesuffix(".git") != expected_origin
        or git(root, "rev-parse", "--is-shallow-repository") != "false"
        or git(root, "rev-parse", "HEAD") != source
    ):
        raise ValueError("Release checkout differs from the original repository or source")
    git(root, "merge-base", "--is-ancestor", source, controller)
    git(root, "merge-base", "--is-ancestor", controller, "refs/remotes/origin/main")
    # Planning is deliberately independent of affected-test catalogs. Actual
    # execution, collection, JUnit and coverage remain verified by the aggregates.
    return {
        "valid": "true",
        "source_sha": source,
        "backend": "true",
        "backend_skip": "false",
        "frontend": "true",
        "frontend_skip": "false",
        "macos": "true",
        "windows": "true",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    scope = release_scope(Path.cwd(), args.source_sha, dict(os.environ))
    args.report.write_text(json.dumps({"measurement": "full", **scope}, indent=2) + "\n")
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        output.write("".join(f"{key}={value}\n" for key, value in scope.items()))


if __name__ == "__main__":
    main()
