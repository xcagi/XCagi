"""Net-deletion gate must not treat a missing tracked file as deleted."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.dev import check_net_deletion as gate


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _git(tmp_path, "init", "-q")
    for sub, count in (("a", 10), ("b", 20)):
        (tmp_path / sub).mkdir()
        (tmp_path / sub / "f.py").write_text("pass\n" * count, encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(
        tmp_path,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-qm",
        "fixture",
    )
    monkeypatch.setattr(gate, "REPO_ROOT", tmp_path)
    return tmp_path


def test_complete_checkout(repo: Path) -> None:
    assert gate.count_lines() == (30, 0, {"a": 10, "b": 20})


def test_sparse_checkout_fails(repo: Path) -> None:
    _git(repo, "sparse-checkout", "set", "a")
    with pytest.raises(SystemExit, match="已跟踪文件"):
        gate.count_lines()


def test_unstaged_deletion_fails(repo: Path) -> None:
    (repo / "b/f.py").unlink()
    with pytest.raises(SystemExit, match="已跟踪文件"):
        gate.count_lines()


def test_staged_deletion_counts_remaining_files(repo: Path) -> None:
    _git(repo, "rm", "b/f.py")
    assert gate.count_lines() == (10, 0, {"a": 10})


def test_readable_empty_file_is_valid(repo: Path) -> None:
    (repo / "b/f.py").write_bytes(b"")
    assert gate.count_lines() == (10, 0, {"a": 10})


def test_read_error_fails(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(self: Path) -> bytes:
        raise PermissionError("synthetic")

    monkeypatch.setattr(Path, "read_bytes", fail)
    with pytest.raises(SystemExit, match="synthetic"):
        gate.count_lines()
