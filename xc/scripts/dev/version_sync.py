#!/usr/bin/env python3
"""Sync VERSION.md into shared ANCHORS, including declared Dart parts.

Preview any four-part target; --apply writes projections of the current VERSION.md.
Exit codes: 0 synced, 1 pending preview changes, 2 configuration error, 3 I/O error.
"""

from __future__ import annotations

import argparse
import os
import re
import stat
import sys
import tempfile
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
from scripts.dev.verify_version_anchors import (
    derive_toolchain_version as _derive_toolchain_version,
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


def replace_file_bytes(path: Path, data: bytes) -> None:
    mode = stat.S_IMODE(path.stat().st_mode)
    staged = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(staged.name)
    try:
        with staged:
            staged.write(data)
        temporary.chmod(mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def sync(
    apply: bool,
    override_version: str | None = None,
    override_toolchain_version: str | None = None,
) -> int:
    """Validate all projections before writing files for the checked-out product version."""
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

    originals: dict[Path, bytes] = {}
    changes: dict[Path, str] = {}
    errors: list[str] = []

    def read(path: Path) -> str:
        if path in changes:
            return changes[path]
        if path not in originals:
            originals[path] = path.read_bytes()
        return originals[path].decode("utf-8")

    for rel_path, pattern, version_kind in ANCHORS:
        path = REPO_ROOT / rel_path
        try:
            text = read(path)
            if path.suffix == ".dart" and not re.search(pattern, text):
                for part in re.findall(r"part\s+'([^']+)'\s*;", text):
                    part_path = path.parent / part
                    part_text = read(part_path)
                    if re.search(pattern, part_text):
                        path, text = part_path, part_text
                        break
        except (OSError, UnicodeError) as error:
            errors.append(f"{rel_path}: {error}")
            continue
        if not re.search(pattern, text):
            errors.append(f"{rel_path}: 版本 pattern 未匹配")
            continue
        projected, changed = _replace_version_in_text(text, pattern, targets[version_kind])
        if changed:
            changes[path] = projected
            print(f"  {path.relative_to(REPO_ROOT)} → {targets[version_kind]} ({version_kind})")

    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 3
    if not changes:
        print(f"✓ 所有 {len(ANCHORS)} 个锚点均已同步")
        return 0
    if not apply:
        print(f"{len(changes)} 个文件待同步")
        return 1

    written: list[Path] = []
    try:
        for path, text in changes.items():
            if path.read_bytes() != originals[path]:
                raise OSError(f"同步期间文件已变更：{path}")
            replace_file_bytes(path, text.encode("utf-8"))
            written.append(path)
    except OSError as error:
        print(f"同步失败：{error}", file=sys.stderr)
        for path in reversed(written):
            try:
                if path.read_bytes() == changes[path].encode("utf-8"):
                    replace_file_bytes(path, originals[path])
                else:
                    print(f"保留同步后外部修改：{path}", file=sys.stderr)
            except OSError as rollback_error:
                print(f"未能恢复 {path}：{rollback_error}", file=sys.stderr)
        return 3
    print(f"✓ 已同步 {len(written)} 个文件")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="从 VERSION.md 派生版本号到所有锚点文件",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--apply", action="store_true", help="真写（默认 dry-run）")
    parser.add_argument(
        "--version",
        help="预览指定的四段产品版本；写入时必须与 VERSION.md 一致",
    )
    parser.add_argument(
        "--toolchain-version",
        help="核对派生的三段工具链版本",
    )
    args = parser.parse_args(argv)
    return sync(
        apply=args.apply,
        override_version=args.version,
        override_toolchain_version=args.toolchain_version,
    )


if __name__ == "__main__":
    raise SystemExit(main())
