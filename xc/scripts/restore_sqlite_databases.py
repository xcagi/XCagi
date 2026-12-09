#!/usr/bin/env python3
"""
从备份目录或单个 .db 文件恢复 XCAGI 本地 SQLite 数据。

目标数据目录由 XCAGI_DATA_DIR / XCAGI_DESKTOP_DATA_DIR 优先指定；未指定时
沿用 app.utils.path_io.path_utils.get_app_data_dir，不因脚本去重改变默认位置。

用法示例：
  cd FHD
  set XCAGI_DATA_DIR=D:\\xcagi-data
  .venv\\Scripts\\python scripts/restore_sqlite_databases.py --from "D:\\backups\\xcagi_20260101"
  .venv\\Scripts\\python scripts/restore_sqlite_databases.py --from "D:\\old\\products.db" --as products.db
  .venv\\Scripts\\python scripts/restore_sqlite_databases.py --from-appdata   # 从本机打包版目录拉取到当前开发目录

恢复前请停止目标后端及其他写入进程。普通 .db 来源先创建并校验 SQLite 快照。
现有目标的原始字节保存到 <数据目录>/db_backup_before_restore_<时间戳>/；
该预备份保留原损坏或空库，不保证其自身可恢复。
"""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
import time
from contextlib import ExitStack, closing
from pathlib import Path
from tempfile import TemporaryDirectory

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.db.init_db import DEFAULT_DB_FILES, get_db_path
from app.desktop_runtime.db import valid_backup_snapshot
from app.utils.operational_errors import BOUNDARY_ERRORS
from app.utils.path_io.path_utils import get_app_data_dir, get_base_dir

# 与业务相关的常见库（DEFAULT_DB_FILES + users）
_EXTRA_DB = ("users.db",)


def _timestamp() -> str:
    return time.strftime("%Y%m%d_%H%M%S")


def _snapshot(src: Path, dst: Path) -> None:
    with closing(
        sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    ) as source:
        with closing(sqlite3.connect(dst)) as target:
            source.backup(target)
            if target.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                raise sqlite3.OperationalError("无法生成独立于 WAL 的恢复快照")
    if not valid_backup_snapshot(dst, full_check=True):
        raise ValueError(f"SQLite 快照不可恢复: {src}")


def _require_offline_target(path: Path) -> None:
    if path.is_symlink() or any(
        Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")
    ):
        raise ValueError(f"目标库仍有活动日志或为链接，请停止后端并完成 checkpoint: {path}")
    if path.exists() and not path.is_file():
        raise ValueError(f"目标不是普通文件: {path}")


def _require_offline_directory(path: Path) -> None:
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise ValueError(f"目标不是普通目录: {path}")
    for child in path.rglob("*"):
        if child.is_symlink() or child.name.endswith(("-wal", "-shm", "-journal")):
            raise ValueError(f"目标目录仍有活动日志或链接，请先停止写入: {child}")


def _snapshot_directory(source: Path, candidate: Path) -> None:
    children = list(source.rglob("*"))
    if source.is_symlink() or any(child.is_symlink() for child in children):
        raise ValueError(f"恢复目录不能包含链接: {source}")
    shutil.copytree(source, candidate, ignore=shutil.ignore_patterns("*-wal", "*-shm", "*-journal"))
    for child in children:
        if child.is_file() and child.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
            target = candidate / child.relative_to(source)
            target.unlink()
            _snapshot(child, target)


def _restore_files(
    pairs: list[tuple[Path, Path]],
    backup_root: Path,
    unit_directory: tuple[Path, Path] | None = None,
) -> list[str]:
    # Validate every incoming snapshot before touching any destination.
    with ExitStack() as stack:
        staged = []
        incoming = [(source, dest, False) for source, dest in pairs]
        if unit_directory is not None:
            incoming.append((*unit_directory, True))
        resolved_backup = backup_root.resolve()
        for source, dest, _ in incoming:
            for protected in (source.resolve(), dest.resolve()):
                if resolved_backup == protected or protected in resolved_backup.parents:
                    raise ValueError(f"预备份目录与恢复源或目标重叠: {backup_root}")
        destinations = [dest.resolve() for _, dest, _ in incoming]
        for index, dest in enumerate(destinations):
            if any(
                dest == other or dest in other.parents or other in dest.parents
                for other in destinations[index + 1 :]
            ):
                raise ValueError(f"恢复目标相同或相互包含: {dest}")
        for source, _, directory in incoming:
            resolved = source.resolve()
            if any(
                resolved == dest
                or dest in resolved.parents
                or (directory and resolved in dest.parents)
                for dest in destinations
            ):
                raise ValueError(f"恢复源与目标重叠: {source}")
        for source, dest, directory in incoming:
            check = _require_offline_directory if directory else _require_offline_target
            check(dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            work = Path(stack.enter_context(TemporaryDirectory(dir=dest.parent)))
            candidate = work / "restore"
            if directory:
                _snapshot_directory(source, candidate)
            else:
                _snapshot(source, candidate)
            staged.append((source, dest, candidate, directory))
        originals: dict[Path, Path | None] = {}
        for _, dest, candidate, directory in staged:
            check = _require_offline_directory if directory else _require_offline_target
            check(dest)
            originals[dest] = None
            if dest.exists():
                backup_root.mkdir(parents=True, exist_ok=True)
                backup_name = f"unit_databases_existing_{_timestamp()}" if directory else dest.name
                backup = backup_root / backup_name
                if backup.exists():
                    raise FileExistsError(f"预备份已存在: {backup}")
                with TemporaryDirectory(dir=backup_root) as work:
                    saved = Path(work) / "backup"
                    # The offline target may be the damaged image being repaired.
                    # Preserve its original bytes without requiring a valid schema.
                    if directory:
                        shutil.copytree(dest, saved)
                    else:
                        shutil.copy2(dest, saved)
                    os.replace(saved, backup)
                originals[dest] = candidate.parent / "original"
                if not directory:
                    shutil.copy2(backup, originals[dest])
        changed = []
        try:
            for _, dest, candidate, directory in staged:
                check = _require_offline_directory if directory else _require_offline_target
                check(dest)
                original = originals[dest]
                if directory and original is not None:
                    os.replace(dest, original)
                changed.append((dest, original, directory))
                os.replace(candidate, dest)
        except BaseException as error:
            failures = []
            for dest, original, directory in reversed(changed):
                try:
                    check = _require_offline_directory if directory else _require_offline_target
                    check(dest)
                    if directory and dest.exists():
                        shutil.rmtree(dest)
                    if original is not None:
                        os.replace(original, dest)
                    elif not directory:
                        dest.unlink(missing_ok=True)
                except BOUNDARY_ERRORS as rollback_error:
                    failures.append(f"{dest}: {rollback_error}")
            if failures:
                raise RuntimeError(
                    f"恢复失败且回滚未完成，原预备份保留于 {backup_root}: {'; '.join(failures)}"
                ) from error
            raise
    return [f"{source} -> {dest}" for source, dest, _ in incoming]


def restore_from_file(source: Path, dest_name: str, backup_root: Path) -> list[str]:
    if not source.is_file():
        raise FileNotFoundError(f"不是文件或不存在: {source}")
    dest = Path(get_db_path(dest_name))
    return _restore_files([(source, dest)], backup_root)


def restore_from_directory(source_dir: Path, backup_root: Path, include_units: bool) -> list[str]:
    if not source_dir.is_dir():
        raise FileNotFoundError(f"不是目录或不存在: {source_dir}")
    pairs: list[tuple[Path, Path]] = []
    names = list(dict.fromkeys(list(DEFAULT_DB_FILES) + list(_EXTRA_DB)))
    for name in names:
        cand = source_dir / name
        if cand.is_file():
            dest = Path(get_db_path(name))
            pairs.append((cand, dest))
    unit_directory = None
    if include_units:
        src_units = source_dir / "unit_databases"
        if src_units.is_dir():
            dst_units = Path(get_base_dir()) / "unit_databases"
            unit_directory = (src_units, dst_units)
    return _restore_files(pairs, backup_root, unit_directory)


def restore_from_appdata(backup_root: Path, include_units: bool) -> list[str]:
    app_data = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA")
    if not app_data:
        raise RuntimeError("未找到 APPDATA/LOCALAPPDATA，无法定位打包版数据目录")
    packaged = Path(app_data) / "XCAGI"
    if not packaged.is_dir():
        raise FileNotFoundError(f"打包版数据目录不存在: {packaged}")
    return restore_from_directory(packaged, backup_root, include_units=include_units)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="从备份恢复 XCAGI SQLite 数据库（先停止目标后端及其他写入进程）"
    )
    parser.add_argument(
        "--from",
        dest="source",
        metavar="PATH",
        help="备份目录，或单个 .db 文件",
    )
    parser.add_argument(
        "--as",
        dest="dest_name",
        metavar="FILENAME",
        default="products.db",
        help="当 --from 为单个文件时，写入数据目录下的文件名（默认 products.db）",
    )
    parser.add_argument(
        "--from-appdata",
        action="store_true",
        help="从 %%APPDATA%%\\XCAGI 复制（用于把打包版数据拉回开发目录）",
    )
    parser.add_argument(
        "--no-unit-databases",
        action="store_true",
        help="从目录恢复时不复制 unit_databases 子目录",
    )
    args = parser.parse_args()

    backup_root = Path(get_app_data_dir()) / f"db_backup_before_restore_{_timestamp()}"
    backup_root.mkdir(parents=True, exist_ok=True)

    lines: list[str] = []
    try:
        if args.from_appdata:
            lines.extend(
                restore_from_appdata(backup_root, include_units=not args.no_unit_databases)
            )
        elif args.source:
            src = Path(os.path.expandvars(os.path.expanduser(args.source))).resolve()
            if src.is_file():
                lines.extend(restore_from_file(src, args.dest_name, backup_root))
            elif src.is_dir():
                lines.extend(
                    restore_from_directory(
                        src,
                        backup_root,
                        include_units=not args.no_unit_databases,
                    )
                )
            else:
                raise FileNotFoundError(f"路径不存在: {src}")
        else:
            parser.error("请指定 --from <路径> 或 --from-appdata")

        if not lines:
            print(
                "未复制任何文件：备份中未找到可识别的库文件（"
                + ", ".join(DEFAULT_DB_FILES)
                + ", users.db）。",
                file=sys.stderr,
            )
            print("若曾备份到其他路径，请将整目录作为 --from 参数。", file=sys.stderr)
            return 2

        print(f"预备份目录（本次被覆盖前的文件）: {backup_root}")
        for line in lines:
            print(line)
        print("完成。请重启后端再打开前端。")
        return 0
    except BOUNDARY_ERRORS as e:
        print(f"失败: {e}", file=sys.stderr)
        print(f"本次预备份目录: {backup_root}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
