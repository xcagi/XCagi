#!/usr/bin/env python3
"""把发布快照的实际内容写成 .xcmax-release.json 构建身份。

站点快照的 /api/health 身份由快照根目录的 .xcmax-release.json 提供；
快照靠复制旧目录生成时该文件会保留旧版本号与旧 commit，导致对外身份漂移。
本脚本按快照中实际存在的文件重新计算载荷摘要并写入身份文件。

用法:
  python3 scripts/deploy/write_snapshot_identity.py \
    --root /opt/xcmax/current \
    --git-sha <sha> --git-tree <tree> --product-version 1.0.0.9 \
    [--payload 成都修茈科技有限公司] \
    [--release-env /etc/xcmax/modstore-release.env]
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path

EXCLUDED_DIRS = {".venv", "target", "__pycache__", "logs", "node_modules", ".git"}
EXCLUDED_NAMES = {".DS_Store"}


def payload_digest(payload: Path) -> str:
    """对载荷内每个文件的内容摘要与相对路径做稳定摘要。"""
    entries: list[str] = []
    for dirpath, dirnames, filenames in os.walk(payload):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_DIRS)
        for name in sorted(filenames):
            if name in EXCLUDED_NAMES:
                continue
            path = Path(dirpath) / name
            if path.is_symlink() or not path.is_file():
                continue
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            entries.append(f"{path.relative_to(payload).as_posix()}\0{digest.hexdigest()}\n")
    combined = hashlib.sha256()
    for entry in entries:
        combined.update(entry.encode("utf-8"))
    return combined.hexdigest()


def write_identity(root: Path, git_sha: str, git_tree: str, version: str, payload: Path) -> dict:
    identity = {
        "artifact_sha256": payload_digest(payload),
        "built_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "git_sha": git_sha,
        "git_tree": git_tree,
        "product_version": version,
        "release_id": f"xcagi-{version}-{git_sha}",
        "source": "write_snapshot_identity",
    }
    target = root / ".xcmax-release.json"
    target.write_text(json.dumps(identity, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return identity


def update_release_env(path: Path, git_sha: str) -> bool:
    if not path.is_file():
        return False
    lines = path.read_text(encoding="utf-8").splitlines()
    changed = False
    for index, line in enumerate(lines):
        for key in ("MODSTORE_GIT_SHA=", "MODSTORE_EXPECTED_GIT_SHA="):
            if line.startswith(key) and line.split("=", 1)[1] != git_sha:
                lines[index] = f"{key}{git_sha}"
                changed = True
    if changed:
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return changed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="发布快照根目录")
    parser.add_argument("--git-sha", required=True)
    parser.add_argument("--git-tree", required=True)
    parser.add_argument("--product-version", required=True)
    parser.add_argument("--payload", default="成都修茈科技有限公司", help="相对快照根目录的载荷目录")
    parser.add_argument("--release-env", type=Path, default=None, help="可选：同步 MODSTORE_*_GIT_SHA")
    args = parser.parse_args()

    root = args.root.resolve()
    payload = (root / args.payload).resolve()
    if not payload.is_dir():
        parser.error(f"载荷目录不存在: {payload}")

    identity = write_identity(root, args.git_sha, args.git_tree, args.product_version, payload)
    if args.release_env and update_release_env(args.release_env, args.git_sha):
        print(f"已同步 {args.release_env}")
    print(json.dumps(identity, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
