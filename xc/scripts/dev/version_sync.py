#!/usr/bin/env python3
"""Sync VERSION.md into shared ANCHORS, including declared Dart parts.

Default: read-only preview; --apply writes; --version overrides the product target.
Exit codes: 0 synced, 1 pending preview changes, 2 configuration error, 3 I/O error.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

# 复用 verify_version_anchors.py 的锚点定义，保证 check/sync 同源
from scripts.dev.verify_version_anchors import (
    ANCHORS,
    PRODUCT_VERSION,
    TOOLCHAIN_VERSION,
    _canonical_version,
)


def _replace_version_in_text(text: str, pattern: str, new_version: str) -> tuple[str, bool]:
    """Replace only the first anchor match, preserving surrounding text."""
    changed = False

    def _repl(m: re.Match[str]) -> str:
        nonlocal changed
        old = m.group(1)
        if old == new_version:
            return m.group(0)
        changed = True
        # 把 group(1) 替换为新版本，保留 group(0) 的前后缀
        start, end = m.span(1)
        offset = m.start()
        return m.group(0)[: start - offset] + new_version + m.group(0)[end - offset :]

    new_text = re.sub(pattern, _repl, text, count=1)
    return new_text, changed


def _derive_toolchain_version(product_version: str) -> str:
    parts = product_version.split(".")
    if len(parts) not in {3, 4} or any(not part.isdigit() for part in parts):
        raise ValueError(f"无效产品版本：{product_version}")
    return ".".join(parts[:3])


def sync(
    apply: bool,
    override_version: str | None = None,
    override_toolchain_version: str | None = None,
) -> int:
    """Preview or write anchors; an explicit override supersedes VERSION.md."""
    try:
        canonical = _canonical_version()
        product_version = override_version or canonical
        toolchain_version = _derive_toolchain_version(product_version)
        if override_toolchain_version is not None and override_toolchain_version != toolchain_version:
            raise ValueError("toolchain version must be derived from the product version")
        if apply and product_version != canonical:
            raise ValueError("edit VERSION.md before applying a new product version")
    except (FileNotFoundError, ValueError) as error:
        print(f"错误：无法解析目标版本：{error}", file=sys.stderr)
        return 2

    targets = {
        PRODUCT_VERSION: product_version,
        TOOLCHAIN_VERSION: toolchain_version,
    }
    print(
        f"目标版本：product={product_version}, toolchain={toolchain_version}"
        f"（来源：{'--version' if override_version else 'VERSION.md'}）"
    )
    print(f"模式：{'--apply（真写）' if apply else 'dry-run（不写盘）'}")
    print("-" * 60)

    changes: list[str] = []
    errors: list[str] = []
    for rel_path, pattern, version_kind in ANCHORS:
        full_path = REPO_ROOT / rel_path
        if not full_path.is_file():
            errors.append(f"{rel_path}: 文件不存在")
            continue
        try:
            text = full_path.read_text(encoding="utf-8")
            if full_path.suffix == ".dart" and not re.search(pattern, text):
                for part in re.findall(r"part\s+'([^']+)'\s*;", text):
                    part_path = full_path.parent / part
                    part_text = part_path.read_text(encoding="utf-8")
                    if re.search(pattern, part_text):
                        full_path, text = part_path, part_text
                        break
        except OSError as e:
            errors.append(f"{rel_path}: 读取失败 {e}")
            continue

        target = targets[version_kind]
        if not re.search(pattern, text):
            errors.append(f"{rel_path}: 版本 pattern 未匹配")
            continue
        new_text, changed = _replace_version_in_text(text, pattern, target)
        if not changed:
            print(f"  ✓ {rel_path}: 已是 {target} ({version_kind})")
            continue
        changes.append(rel_path)
        if apply:
            try:
                full_path.write_text(new_text, encoding="utf-8")
                print(f"  ✏ {rel_path}: 已写入 {target} ({version_kind})")
            except OSError as e:
                errors.append(f"{rel_path}: 写入失败 {e}")
        else:
            print(f"  ! {rel_path}: 将改为 {target} ({version_kind})")

    print("-" * 60)
    if errors:
        print(f"错误（{len(errors)}）：")
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 3

    if not changes:
        print(f"✓ 所有 {len(ANCHORS)} 个锚点均已同步")
        return 0

    if apply:
        print(f"✓ 已同步 {len(changes)} 个文件")
        return 0
    print(f"! {len(changes)} 个文件待同步（dry-run，未写盘。加 --apply 真写。）")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="从 VERSION.md 派生版本号到所有锚点文件",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--apply", action="store_true", help="真写（默认 dry-run）")
    parser.add_argument(
        "--version",
        help="指定版本号（默认从 VERSION.md 解析；慎用，可能造成与 SSOT 不一致）",
    )
    parser.add_argument(
        "--toolchain-version",
        help="显式指定 npm/Flutter/Apple 三段版本；默认由产品版本前三段派生",
    )
    args = parser.parse_args(argv)
    return sync(
        apply=args.apply,
        override_version=args.version,
        override_toolchain_version=args.toolchain_version,
    )


if __name__ == "__main__":
    raise SystemExit(main())
