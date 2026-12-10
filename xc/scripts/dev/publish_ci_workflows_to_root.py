#!/usr/bin/env python3
"""Publish the current MODstore and capability trainer workflows at repository root.

The original XCMAX renderer is retained for component working directories and
trigger paths. The current source map is explicit. Use --check to verify the
published copies or --apply to regenerate them.
"""

from __future__ import annotations

import argparse
import difflib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MOD_WF = ROOT / "成都修茈科技有限公司" / "MODstore_deploy" / ".github" / "workflows"
XC_WF = ROOT / "xc" / ".github" / "workflows"
OUT = ROOT / ".github" / "workflows"
DEFAULTS_MOD = """
defaults:
  run:
    working-directory: 成都修茈科技有限公司/MODstore_deploy
""".strip()
MOD_NO_DEFAULTS = {"prod-deploy-receipt.yml", "prod-deploy.yml"}
MOD_RENAMES = {
    "ci-backend-python.yml": "modstore-ci-backend-python.yml",
    "prod-deploy.yml": "modstore-prod-deploy.yml",
    "prod-deploy-receipt.yml": "modstore-prod-deploy-receipt.yml",
}
XC_RENAMES = {
    "capability-trainer.yml": "fhd-capability-trainer.yml",
    "security-full-scan.yml": "fhd-security-full-scan.yml",
    "ci-cd.yml": "fhd-ci-cd.yml",
}
XC_ROOT_WORKFLOWS = {"security-full-scan.yml"}


def _insert_defaults(content: str, defaults: str) -> str:
    if "defaults:\n  run:\n    working-directory:" in content:
        return content
    m = re.search(r"\njobs:\n", content)
    if not m:
        raise ValueError("no jobs: anchor")
    return content[: m.start()] + "\n\n" + defaults + "\n" + content[m.start() :]


def _prefix_mod_paths(content: str) -> str:
    mod_root = "成都修茈科技有限公司/MODstore_deploy"

    def repl_path(m: re.Match[str]) -> str:
        indent = m.group(1)
        raw = m.group(2)
        if raw.startswith(("成都", ".github/", "xc/")):
            return f'{indent}- "{raw}"'
        return f'{indent}- "{mod_root}/{raw}"'

    content = re.sub(r'(?m)^([ \t]*)-\s+"([^"]+)"', repl_path, content)
    # GitHub resolves action inputs and job-level working directories from the
    # repository root, not from workflow-level defaults.run.working-directory.
    content = content.replace(
        "working-directory: java_payment_service",
        f"working-directory: {mod_root}/java_payment_service",
    )
    content = content.replace(
        "cache-dependency-path: java_payment_service/pom.xml",
        f"cache-dependency-path: {mod_root}/java_payment_service/pom.xml",
    )
    return content


def _render_mod(src: Path) -> tuple[str, str] | None:
    """渲染 MODstore 源文件的根仓副本内容。"""
    body = src.read_text(encoding="utf-8").strip()
    if not body or "jobs:" not in body:
        return None
    out_name = MOD_RENAMES[src.name]
    if src.name not in MOD_NO_DEFAULTS:
        body = _insert_defaults(body, DEFAULTS_MOD)
    body = _prefix_mod_paths(body)
    header = (
        f"# CI SSOT: generated from MODstore_deploy/.github/workflows/{src.name} "
        "— DO NOT edit here.\n"
        "# Edit that source, then run: python xc/scripts/dev/publish_ci_workflows_to_root.py\n"
    )
    return out_name, header + body + "\n"


def _render_xc(src: Path) -> tuple[str, str] | None:
    """Render the explicit XCagi source with its component working directory."""
    body = src.read_text(encoding="utf-8").strip()
    if not body or "jobs:" not in body:
        return None
    if src.name not in XC_ROOT_WORKFLOWS:
        body = _insert_defaults(body, "defaults:\n  run:\n    working-directory: xc")
    if src.name == "ci-cd.yml":
        # Job/step directories and action inputs resolve from the repository
        # root, independently of defaults.run.working-directory.
        for directory in ("frontend", "desktop"):
            body = body.replace(
                f"working-directory: {directory}\n",
                f"working-directory: xc/{directory}\n",
            ).replace(
                f"cache-dependency-path: {directory}/package-lock.json",
                f"cache-dependency-path: xc/{directory}/package-lock.json",
            )
        body = (
            body.replace("path: dist/deploy", "path: xc/dist/deploy")
            .replace("            dist/deploy/", "            xc/dist/deploy/")
            .replace("          context: .\n", "          context: xc\n")
            .replace(
                "file: ./ops/docker/Dockerfile.fhd-api", "file: ./xc/ops/docker/Dockerfile.fhd-api"
            )
        )
    header = (
        f"# CI SSOT: generated from xc/.github/workflows/{src.name} "
        "— DO NOT edit here.\n"
        "# Edit that source, then run: python xc/scripts/dev/publish_ci_workflows_to_root.py\n"
    )
    return XC_RENAMES[src.name], header + body + "\n"


def _diff_one(out_name: str, expected: str) -> str:
    """对比根仓现有副本与期望内容，返回 diff 字符串（无差异返回空串）。"""
    dst = OUT / out_name
    if not dst.exists():
        return f"  + {out_name} (NEW)"
    actual = dst.read_text(encoding="utf-8")
    if actual == expected:
        return ""
    diff = difflib.unified_diff(
        actual.splitlines(keepends=True),
        expected.splitlines(keepends=True),
        fromfile=f"a/.github/workflows/{out_name}",
        tofile=f"b/.github/workflows/{out_name}",
        n=1,
    )
    return "  ~ " + out_name + "\n" + "".join("    " + line for line in diff)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    changed = []
    sources = [
        *((MOD_WF / name, _render_mod) for name in MOD_RENAMES),
        *((XC_WF / name, _render_xc) for name in XC_RENAMES),
    ]
    for source, render in sources:
        rendered = render(source)
        if rendered is None:
            raise ValueError(f"Invalid workflow source: {source.name}")
        out_name, content = rendered
        diff = _diff_one(out_name, content)
        if diff:
            changed.append(out_name)
            print(diff)
            if not args.check:
                (OUT / out_name).write_text(content, encoding="utf-8")
    if not changed:
        print("Current workflow projections match their sources.")
    return int(args.check and bool(changed))


if __name__ == "__main__":
    raise SystemExit(main())
