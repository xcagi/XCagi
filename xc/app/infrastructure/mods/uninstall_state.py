"""Recover a signed uninstall interrupted between filesystem renames, under the Mod lock."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path


def recover_uninstall(state: Path) -> None:
    """Restore an unfinished detach, or finish deleting an already retired install."""
    retiring, retired = state / ".uninstalling", state / ".uninstalled"
    if retiring.is_symlink() or retired.is_symlink():
        raise OSError("Invalid uninstall state")
    if retired.exists():
        shutil.rmtree(retired)
    if not retiring.exists():
        return
    records = retiring / "records"
    if not retiring.is_dir() or records.is_symlink():
        raise OSError("Invalid uninstall journal")
    if records.exists():
        for saved in records.iterdir():
            destination = state / saved.name
            if os.path.lexists(destination):
                raise OSError("Mod receipt already exists during uninstall recovery")
            os.replace(saved, destination)
        records.rmdir()
    active = retiring / "active"
    if os.path.lexists(active):
        target = state.parent.parent / state.name
        if os.path.lexists(target) or active.is_symlink():
            raise OSError("Mod directory changed during uninstall recovery")
        os.replace(active, target)
    retiring.rmdir()


def retire_signed_install(
    state: Path, active: Path | None, unload: Callable[[str], bool]
) -> tuple[bool, str]:
    """The rename to .uninstalled is the commit point. Keep the lock inode in place."""
    retiring, retired = state / ".uninstalling", state / ".uninstalled"
    entries = sorted(p for p in state.iterdir() if p.name != ".state.lock")
    records = retiring / "records"
    records.mkdir(parents=True)
    try:
        if active is not None:
            os.replace(active, retiring / "active")
        for entry in entries:
            os.replace(entry, records / entry.name)
        if not unload(state.name):
            raise OSError("Mod unload failed")
        os.replace(retiring, retired)
    except BaseException:
        recover_uninstall(state)
        raise
    try:
        shutil.rmtree(retired)
    except OSError:
        return True, f"MOD {state.name} 已卸载，历史文件待清理"
    return True, f"MOD {state.name} 卸载成功"
