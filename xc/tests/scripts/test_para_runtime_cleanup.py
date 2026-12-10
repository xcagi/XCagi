from __future__ import annotations

import os
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

FHD_ROOT = Path(__file__).resolve().parents[2]
CLEANUP_SCRIPT = FHD_ROOT / "scripts" / "dev" / "para_runtime_cleanup.sh"
WATCHDOG_SCRIPT = FHD_ROOT / "scripts" / "dev" / "para_health_watchdog.sh"
INSTALL_SCRIPT = FHD_ROOT / "scripts" / "dev" / "install_para_health_watchdog.sh"
CLEANUP_PLIST = FHD_ROOT / "scripts" / "dev" / "com.xcmax.para-cleanup.plist"


def _runtime(tmp_path: Path) -> tuple[dict[str, str], Path, Path, Path]:
    api_root = tmp_path / "runtime" / "devfleet"
    archive_dir = api_root / "api" / "data" / "cleanup-archives"
    log_dir = tmp_path / "runtime" / "logs"
    workspace_root = tmp_path / "workspaces"
    xcagi_user_data = tmp_path / "xcagi-user-data"
    xcagi_backups = xcagi_user_data / "backups"
    cleanup_program = api_root / "scripts" / "cleanup-expired-info.mjs"
    fake_node = tmp_path / "fake-node"
    fake_bin = tmp_path / "fake-bin"
    fake_lsof = fake_bin / "lsof"
    marker = tmp_path / "node-args"
    database = api_root / "api" / "data" / "devfleet.db"

    archive_dir.mkdir(parents=True)
    log_dir.mkdir(parents=True)
    workspace_root.mkdir(parents=True)
    xcagi_backups.mkdir(parents=True)
    cleanup_program.parent.mkdir(parents=True)
    cleanup_program.write_text("// test stub\n", encoding="utf-8")
    fake_node.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" > "$PARA_TEST_NODE_ARGS"\n',
        encoding="utf-8",
    )
    fake_node.chmod(0o755)
    fake_bin.mkdir()
    fake_lsof.write_text(
        "#!/bin/sh\n"
        'if [ "$2" = "-d" ]; then\n'
        '  if [ -n "${PARA_TEST_ACTIVE_CWD:-}" ]; then\n'
        '    printf "p1\\nn%s\\n" "$PARA_TEST_ACTIVE_CWD"\n'
        "  fi\n"
        "  exit 0\n"
        "fi\n"
        'if [ "$2" = "+D" ] && [ -n "${PARA_TEST_OPEN_DIR:-}" ] '
        '&& [ "$3" = "$PARA_TEST_OPEN_DIR" ]; then\n'
        "  exit 0\n"
        "fi\n"
        "exit 1\n",
        encoding="utf-8",
    )
    fake_lsof.chmod(0o755)
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            CREATE TABLE tasks (
              id TEXT PRIMARY KEY,
              status TEXT NOT NULL,
              merge_requested_at TEXT,
              merge_conflict TEXT
            )
            """
        )

    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
        "PARA_API_ROOT": str(api_root),
        "PARA_RUNTIME_ROOT": str(tmp_path / "runtime"),
        "PARA_NODE_BIN": str(fake_node),
        "PARA_CLEANUP_SCRIPT": str(cleanup_program),
        "PARA_CLEANUP_ARCHIVE_DIR": str(archive_dir),
        "PARA_DB_PATH": str(database),
        "PARA_LOG_DIR": str(log_dir),
        "PARA_WORKSPACE_ROOT": str(workspace_root),
        "PARA_CLEANUP_LOCK_DIR": str(tmp_path / "runtime" / "cleanup.lock"),
        "PARA_CLEANUP_ARCHIVE_KEEP": "2",
        "PARA_TEST_NODE_ARGS": str(marker),
        "XCMAX_WORKTREE_GC_ENABLED": "0",
        "XCMAX_EPHEMERAL_GC_ENABLED": "0",
        "XCAGI_BACKUP_GC_ENABLED": "1",
        "XCAGI_USER_DATA_DIR": str(xcagi_user_data),
        "XCAGI_BACKUP_DIR": str(xcagi_backups),
        "XCAGI_LOCAL_BACKUP_KEEP": "2",
    }
    return env, archive_dir, log_dir, workspace_root


def _age(path: Path, *, days: int = 0, minutes: int = 0) -> None:
    seconds = days * 86_400 + minutes * 60
    timestamp = time.time() - seconds
    os.utime(path, (timestamp, timestamp))


def test_apply_prunes_archives_logs_and_stale_uuid_workspaces(tmp_path: Path) -> None:
    env, archive_dir, log_dir, workspace_root = _runtime(tmp_path)
    for index in range(4):
        (archive_dir / f"devfleet-2026-01-0{index + 1}.db").write_text(
            str(index),
            encoding="utf-8",
        )
        (archive_dir / f"cleanup-2026-01-0{index + 1}.json").write_text(
            str(index),
            encoding="utf-8",
        )
    old_log = log_dir / "old.log"
    old_log.write_text("old", encoding="utf-8")
    _age(old_log, days=9)
    current_log = log_dir / "current.log"
    current_log.write_text("current", encoding="utf-8")

    stale_uuid = workspace_root / "12345678-1234-1234-1234-123456789abc-task"
    stale_uuid.mkdir()
    _age(stale_uuid, minutes=180)
    unrelated = workspace_root / "keep-user-folder"
    unrelated.mkdir()
    _age(unrelated, minutes=180)

    result = subprocess.run(
        ["bash", str(CLEANUP_SCRIPT), "--apply", "--reason", "test"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert sorted(path.name for path in archive_dir.glob("*.db")) == [
        "devfleet-2026-01-03.db",
        "devfleet-2026-01-04.db",
    ]
    assert sorted(path.name for path in archive_dir.glob("*.json")) == [
        "cleanup-2026-01-03.json",
        "cleanup-2026-01-04.json",
    ]
    assert not old_log.exists()
    assert current_log.exists()
    assert not stale_uuid.exists()
    assert unrelated.exists()
    node_args = Path(env["PARA_TEST_NODE_ARGS"]).read_text(encoding="utf-8")
    assert "--apply" in node_args
    assert "--retention-days" in node_args
    assert "--no-vacuum" in node_args


def test_default_is_dry_run_and_keeps_files(tmp_path: Path) -> None:
    env, archive_dir, log_dir, workspace_root = _runtime(tmp_path)
    backup = archive_dir / "devfleet-2026-01-01.db"
    backup.write_text("backup", encoding="utf-8")
    old_log = log_dir / "old.log"
    old_log.write_text("old", encoding="utf-8")
    _age(old_log, days=9)
    stale_uuid = workspace_root / "12345678-1234-1234-1234-123456789abc-task"
    stale_uuid.mkdir()
    _age(stale_uuid, minutes=180)

    result = subprocess.run(
        ["bash", str(CLEANUP_SCRIPT)],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert backup.exists()
    assert old_log.exists()
    assert stale_uuid.exists()
    node_args = Path(env["PARA_TEST_NODE_ARGS"]).read_text(encoding="utf-8")
    assert "--apply" not in node_args


def test_workspace_cleanup_preserves_active_and_nonterminal_tasks(tmp_path: Path) -> None:
    env, _, _, workspace_root = _runtime(tmp_path)
    task_rows = [
        ("10000000-0000-0000-0000-000000000001", "pending", None, None),
        ("10000000-0000-0000-0000-000000000002", "running", None, None),
        ("10000000-0000-0000-0000-000000000003", "merge_conflict", None, "{}"),
        ("10000000-0000-0000-0000-000000000004", "completed", "2026-07-30T00:00:00Z", None),
        ("10000000-0000-0000-0000-000000000005", "completed", None, None),
        ("10000000-0000-0000-0000-000000000006", "completed", None, None),
        ("10000000-0000-0000-0000-000000000007", "completed", None, None),
    ]
    with sqlite3.connect(env["PARA_DB_PATH"]) as connection:
        connection.executemany(
            """
            INSERT INTO tasks (id, status, merge_requested_at, merge_conflict)
            VALUES (?, ?, ?, ?)
            """,
            task_rows,
        )

    directories: dict[str, Path] = {}
    for task_id, *_ in task_rows:
        directory = workspace_root / f"{task_id}-task"
        directory.mkdir()
        _age(directory, minutes=180)
        directories[task_id] = directory
    env["PARA_TEST_ACTIVE_CWD"] = str(directories[task_rows[-2][0]])
    env["PARA_TEST_OPEN_DIR"] = str(directories[task_rows[-1][0]])

    result = subprocess.run(
        ["bash", str(CLEANUP_SCRIPT), "--apply", "--reason", "test"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    for task_id, *_ in task_rows[:4]:
        assert directories[task_id].exists()
    assert not directories["10000000-0000-0000-0000-000000000005"].exists()
    assert directories["10000000-0000-0000-0000-000000000006"].exists()
    assert directories["10000000-0000-0000-0000-000000000007"].exists()


def test_cleanup_rejects_broad_delete_targets(tmp_path: Path) -> None:
    env, _, _, _ = _runtime(tmp_path)
    env["PARA_LOG_DIR"] = "/"

    result = subprocess.run(
        ["bash", str(CLEANUP_SCRIPT), "--apply"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 2
    assert "拒绝不受限的日志目录" in result.stdout


def test_apply_caps_xcagi_automatic_backups_and_preserves_manual_names(
    tmp_path: Path,
) -> None:
    env, _, _, _ = _runtime(tmp_path)
    backups = Path(env["XCAGI_BACKUP_DIR"])
    automatic = [
        backups / "xcagi-1.0.0-20260701000000.db",
        backups / "xcagi-1.0.0-20260702000000.db",
        backups / "xcagi-1.0.1-20260703000000.db",
        backups / "xcagi-1.0.2-20260704000000.db",
    ]
    for index, path in enumerate(automatic):
        path.write_bytes(str(index).encode())
        os.utime(path, (1_700_000_000 + index, 1_700_000_000 + index))
    sidecar = automatic[0].with_name(f"{automatic[0].name}-wal")
    sidecar.write_bytes(b"wal")
    manual = backups / "xcagi-before-1.0.2-20260704-120000.db"
    manual.write_bytes(b"manual")

    result = subprocess.run(
        ["bash", str(CLEANUP_SCRIPT), "--apply", "--reason", "test"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert [path.exists() for path in automatic] == [False, False, True, True]
    assert not sidecar.exists()
    assert manual.exists()
    assert "XCAGI 自动备份 candidates=2" in result.stdout


def test_xcagi_cleanup_fails_closed_during_pending_rollback(tmp_path: Path) -> None:
    env, _, _, _ = _runtime(tmp_path)
    backups = Path(env["XCAGI_BACKUP_DIR"])
    automatic = [backups / f"xcagi-1.0.0-2026070{day}000000.db" for day in range(1, 5)]
    for path in automatic:
        path.write_bytes(b"backup")
    (Path(env["XCAGI_USER_DATA_DIR"]) / "rollback-marker.json").write_text(
        "{}",
        encoding="utf-8",
    )

    result = subprocess.run(
        ["bash", str(CLEANUP_SCRIPT), "--apply", "--reason", "test"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert all(path.exists() for path in automatic)
    assert "pending rollback" in result.stdout


def test_watchdog_and_installer_wire_low_disk_cleanup() -> None:
    watchdog = WATCHDOG_SCRIPT.read_text(encoding="utf-8")
    installer = INSTALL_SCRIPT.read_text(encoding="utf-8")
    cleanup_plist = CLEANUP_PLIST.read_text(encoding="utf-8")

    assert "PARA_DISK_MIN_AVAILABLE_KB" in watchdog
    assert "maybe_cleanup_disk" in watchdog
    assert "--reason low-disk" in watchdog
    assert "com.xcmax.para-cleanup.plist" in installer
    assert "PARA_CLEANUP_COMMAND" in installer
    assert "<key>StartInterval</key>" in cleanup_plist
    assert "<integer>3600</integer>" in cleanup_plist
    assert "<key>RunAtLoad</key>\n  <true/>" in cleanup_plist


def test_watchdog_triggers_cleanup_below_watermark_and_respects_cooldown(
    tmp_path: Path,
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_df = bin_dir / "df"
    fake_df.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "Filesystem 1024-blocks Used Available Capacity Mounted on"\n'
        'printf "%s\\n" "test 100000 99000 1000 99% /"\n',
        encoding="utf-8",
    )
    fake_df.chmod(0o755)

    marker = tmp_path / "cleanup-calls"
    cleanup = tmp_path / "cleanup"
    cleanup.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$*" >> "$PARA_TEST_CLEANUP_MARKER"\n',
        encoding="utf-8",
    )
    cleanup.chmod(0o755)

    health_root = tmp_path / "health"
    (health_root / "api").mkdir(parents=True)
    (health_root / "api" / "health").write_text("ok", encoding="utf-8")
    api_root = tmp_path / "api-root"
    api_root.mkdir()
    state_dir = tmp_path / "state"
    log_file = tmp_path / "watchdog.log"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}",
        "PARA_API_URL": health_root.as_uri(),
        "PARA_API_ROOT": str(api_root),
        "PARA_DISK_CHECK_PATH": str(api_root),
        "PARA_DISK_MIN_AVAILABLE_KB": "2000",
        "PARA_CLEANUP_COOLDOWN_SEC": "3600",
        "PARA_CLEANUP_COMMAND": str(cleanup),
        "PARA_TEST_CLEANUP_MARKER": str(marker),
        "PARA_WATCHDOG_STATE_DIR": str(state_dir),
        "PARA_WATCHDOG_LOG_FILE": str(log_file),
    }

    first = subprocess.run(
        ["bash", str(WATCHDOG_SCRIPT), "--once"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    second = subprocess.run(
        ["bash", str(WATCHDOG_SCRIPT), "--once"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    cleanup_calls = marker.read_text(encoding="utf-8").splitlines()
    assert cleanup_calls == ["--apply --reason low-disk"]
    state = (state_dir / "state.env").read_text(encoding="utf-8")
    assert "last_cleanup_epoch=" in state
    assert "低磁盘水位触发有界清理" in log_file.read_text(encoding="utf-8")


@pytest.mark.parametrize("explicit_root", [True, False])
def test_apply_removes_only_old_clean_worktree_already_merged_to_main(
    tmp_path: Path,
    explicit_root: bool,
) -> None:
    env, _, _, _ = _runtime(tmp_path)
    repo = tmp_path / "repo"
    worktree_root = tmp_path / "worktrees"
    worktree = worktree_root / "merged"
    unmerged = worktree_root / "unmerged"
    dirty = worktree_root / "dirty"
    repo.mkdir()
    worktree_root.mkdir()

    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
    )
    (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.txt"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=repo, check=True)
    subprocess.run(
        ["git", "worktree", "add", "-b", "merged-feature", str(worktree)],
        cwd=repo,
        check=True,
    )
    (worktree / "tracked.txt").write_text("merged\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.txt"], cwd=worktree, check=True)
    subprocess.run(["git", "commit", "-m", "feature"], cwd=worktree, check=True)
    subprocess.run(
        ["git", "merge", "--no-ff", "merged-feature", "-m", "merge"],
        cwd=repo,
        check=True,
    )
    subprocess.run(
        ["git", "update-ref", "refs/remotes/origin/main", "HEAD"],
        cwd=repo,
        check=True,
    )
    subprocess.run(
        ["git", "worktree", "add", "-b", "unmerged-feature", str(unmerged)],
        cwd=repo,
        check=True,
    )
    (unmerged / "unmerged.txt").write_text("not on main\n", encoding="utf-8")
    subprocess.run(["git", "add", "unmerged.txt"], cwd=unmerged, check=True)
    subprocess.run(["git", "commit", "-m", "unmerged"], cwd=unmerged, check=True)
    subprocess.run(
        ["git", "worktree", "add", "-b", "dirty-feature", str(dirty), "main"],
        cwd=repo,
        check=True,
    )
    (dirty / "tracked.txt").write_text("dirty\n", encoding="utf-8")
    _age(worktree, minutes=10)
    _age(unmerged, minutes=10)
    _age(dirty, minutes=10)

    fake_lsof = tmp_path / "lsof"
    fake_lsof.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_lsof.chmod(0o755)
    env.update(
        {
            "XCMAX_WORKTREE_GC_ENABLED": "1",
            "XCMAX_REPO_ROOT": str(repo),
            "XCMAX_WORKTREE_ROOT": str(worktree_root),
            "XCMAX_WORKTREE_RETENTION_MINUTES": "1",
            "PATH": f"{tmp_path}:{os.environ.get('PATH', '')}",
        }
    )

    script = CLEANUP_SCRIPT
    if not explicit_root:
        env.pop("XCMAX_REPO_ROOT")
        script = repo / "xc/scripts/dev/para_runtime_cleanup.sh"
        script.parent.mkdir(parents=True)
        script.write_bytes(CLEANUP_SCRIPT.read_bytes())
        env["HOME"] = str(tmp_path / "unrelated-home")

    result = subprocess.run(
        ["bash", str(script), "--apply", "--reason", "test"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert not worktree.exists()
    assert unmerged.exists()
    assert dirty.exists()
    branches = subprocess.run(
        ["git", "branch", "--list", "merged-feature"],
        cwd=repo,
        text=True,
        capture_output=True,
        check=True,
    ).stdout
    assert "merged-feature" in branches


def test_ephemeral_cleanup_requires_age_name_and_inactivity(
    tmp_path: Path,
) -> None:
    env, _, _, _ = _runtime(tmp_path)
    ephemeral_root = tmp_path / "ephemeral"
    ephemeral_root.mkdir()

    removable = ephemeral_root / "xcmax-qa-old"
    removable.mkdir()
    (removable / "payload.bin").write_bytes(b"x" * 1024)
    _age(removable, minutes=120)

    young = ephemeral_root / "xcmax-qa-young"
    young.mkdir()
    unrelated = ephemeral_root / "keep-user-artifact"
    unrelated.mkdir()
    _age(unrelated, minutes=120)
    active = ephemeral_root / "qa-target-active"
    active.mkdir()
    _age(active, minutes=120)
    opened = ephemeral_root / "sm-qa-open"
    opened.mkdir()
    _age(opened, minutes=120)
    mounted = ephemeral_root / "xcagi-electron-diagnose-mounted"
    mounted.mkdir()
    _age(mounted, minutes=120)
    nested_git = ephemeral_root / "xcmax-review-preserve-git"
    (nested_git / ".git").mkdir(parents=True)
    _age(nested_git, minutes=120)

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_lsof = fake_bin / "lsof"
    fake_lsof.write_text(
        "#!/bin/sh\n"
        'if [ "$2" = "-d" ]; then\n'
        '  printf "p1\\nn%s\\n" "$PARA_TEST_ACTIVE_CWD"\n'
        "  exit 0\n"
        "fi\n"
        'if [ "$2" = "+D" ] && [ "$3" = "$PARA_TEST_OPEN_DIR" ]; then\n'
        '  printf "p1\\nn%s/open.txt\\n" "$PARA_TEST_OPEN_DIR"\n'
        "  exit 0\n"
        "fi\n"
        "exit 1\n",
        encoding="utf-8",
    )
    fake_lsof.chmod(0o755)
    fake_mount = fake_bin / "mount"
    fake_mount.write_text(
        '#!/bin/sh\nprintf "/dev/test on %s (apfs, read-only)\\n" "$PARA_TEST_MOUNT_DIR"\n',
        encoding="utf-8",
    )
    fake_mount.chmod(0o755)
    env.update(
        {
            "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
            "XCMAX_EPHEMERAL_GC_ENABLED": "1",
            "XCMAX_EPHEMERAL_ROOT": str(ephemeral_root),
            "XCMAX_EPHEMERAL_RETENTION_MINUTES": "60",
            "PARA_TEST_ACTIVE_CWD": str(active),
            "PARA_TEST_OPEN_DIR": str(opened),
            "PARA_TEST_MOUNT_DIR": str(mounted),
        }
    )

    preview = subprocess.run(
        ["bash", str(CLEANUP_SCRIPT), "--reason", "test-preview"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert preview.returncode == 0, preview.stderr
    assert removable.exists()
    assert "失活非 Git 临时目录 candidates=1" in preview.stdout

    applied = subprocess.run(
        ["bash", str(CLEANUP_SCRIPT), "--apply", "--reason", "test-apply"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert applied.returncode == 0, applied.stderr
    assert not removable.exists()
    assert young.exists()
    assert unrelated.exists()
    assert active.exists()
    assert opened.exists()
    assert mounted.exists()
    assert nested_git.exists()


def test_ephemeral_cleanup_rejects_broad_root(tmp_path: Path) -> None:
    env, _, _, _ = _runtime(tmp_path)
    env.update(
        {
            "XCMAX_EPHEMERAL_GC_ENABLED": "1",
            "XCMAX_EPHEMERAL_ROOT": "/",
        }
    )

    result = subprocess.run(
        ["bash", str(CLEANUP_SCRIPT), "--apply"],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 2
    assert "拒绝不安全的临时目录根" in result.stdout


@pytest.mark.parametrize(
    "case",
    [
        "ignored",
        "hidden_untracked",
        "tracked",
        "clean",
        "active",
        "status_failed",
        "final_status_failed",
        "late_ignored",
        "late_untracked",
        "remove_failed",
        "dry_run",
    ],
)
def test_maintenance_preserves_private_worktree_results(tmp_path, case):
    import shutil

    env, _, _, _ = _runtime(tmp_path)
    repo = tmp_path / "repo"
    root = tmp_path / "worktrees"
    worktree = root / "candidate worktree"
    repo.mkdir()
    root.mkdir()
    real_git = shutil.which("git")

    def git(*args):
        return subprocess.run(
            [real_git, "-C", str(repo), *args], check=True, capture_output=True, text=True
        )

    git("init", "-b", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.test")
    git("config", "status.showUntrackedFiles", "no")
    (repo / ".gitignore").write_text("private-report.xlsx\n")
    (repo / "tracked.txt").write_text("published\n")
    git("add", ".")
    git("commit", "-m", "published")
    git("update-ref", "refs/remotes/origin/main", "HEAD")
    git("worktree", "add", "--detach", str(worktree), "HEAD")
    private = worktree / (
        "private-report.xlsx" if case in {"ignored", "late_ignored"} else "output.txt"
    )
    if case in {"ignored", "hidden_untracked"}:
        private.write_text("original private result\n")
    if case == "tracked":
        (worktree / "tracked.txt").write_text("unpublished edit\n")
    _age(worktree, minutes=10)
    fake_bin = tmp_path / "fake-bin"
    wrapper = fake_bin / "git"
    wrapper.write_text("""#!/bin/bash
set -eu
case " $* " in
  *" status "*)
    count=0
    if [[ -f "$TEST_STATUS_COUNT" ]]; then count=$(cat "$TEST_STATUS_COUNT"); fi
    count=$((count + 1))
    printf '%s' "$count" > "$TEST_STATUS_COUNT"
    if [[ "$TEST_CASE" == status_failed || ( "$TEST_CASE" == final_status_failed && "$count" == 2 ) ]]; then
      exit 128
    fi
    ;;
  *" merge-base "*)
    "$TEST_REAL_GIT" "$@"
    if [[ "$TEST_CASE" == late_ignored ]]; then printf 'late result' > "$TEST_PRIVATE"; fi
    exit 0
    ;;
  *" worktree remove "*)
    if [[ "$TEST_CASE" == late_untracked ]]; then printf 'late result' > "$TEST_PRIVATE"; fi
    if [[ "$TEST_CASE" == remove_failed ]]; then exit 128; fi
    ;;
esac
exec "$TEST_REAL_GIT" "$@"
""")
    wrapper.chmod(0o755)
    env.update(
        {
            "XCMAX_WORKTREE_GC_ENABLED": "1",
            "XCMAX_REPO_ROOT": str(repo),
            "XCMAX_WORKTREE_ROOT": str(root),
            "XCMAX_WORKTREE_RETENTION_MINUTES": "1",
            "TEST_REAL_GIT": real_git,
            "TEST_CASE": case,
            "TEST_STATUS_COUNT": str(tmp_path / "status-count"),
            "TEST_PRIVATE": str(private),
        }
    )
    if case == "active":
        env["PARA_TEST_ACTIVE_CWD"] = str(worktree)
    args = ["bash", str(CLEANUP_SCRIPT), "--reason", "test"]
    if case != "dry_run":
        args.append("--apply")
    result = subprocess.run(args, env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert worktree.exists() is (case != "clean")
    if case in {"ignored", "hidden_untracked"}:
        assert private.read_text() == "original private result\n"
    if case in {"late_ignored", "late_untracked"}:
        assert private.read_text() == "late result"
    if case == "tracked":
        assert (worktree / "tracked.txt").read_text() == "unpublished edit\n"
    if case not in {"clean", "dry_run"}:
        assert "candidates=0 reclaimable_kb=0" in result.stdout


@pytest.mark.parametrize(
    "scenario,apply,keep",
    [
        ("ignored", True, True),
        ("hidden", True, True),
        ("tracked", True, True),
        ("untracked", True, True),
        ("status_failure", True, True),
        ("late_untracked", True, True),
        ("active", True, True),
        ("unmerged", True, True),
        ("clean", True, False),
        ("clean", False, True),
    ],
)
def test_worktree_gc_preserves_unverified_or_private_results(
    tmp_path: Path, scenario: str, apply: bool, keep: bool,
) -> None:
    env, _, _, _ = _runtime(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    root = tmp_path / "worktrees"
    root.mkdir()
    worktree = root / "candidate"
    real_git = subprocess.check_output(["which", "git"], text=True).strip()

    def git(cwd: Path, *args: str) -> None:
        subprocess.run(
            [real_git, "-C", str(cwd), *args], check=True, capture_output=True,
        )

    git(repo, "init", "-b", "main")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    (repo / ".gitignore").write_text("private.xlsx\n", encoding="utf-8")
    (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "base")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(repo, "worktree", "add", "--detach", str(worktree))

    if scenario == "ignored":
        (worktree / "private.xlsx").write_text("private", encoding="utf-8")
    if scenario in ("hidden", "untracked"):
        (worktree / "output.txt").write_text("private", encoding="utf-8")
    if scenario in ("hidden", "late_untracked"):
        git(repo, "config", "status.showUntrackedFiles", "no")
    if scenario == "tracked":
        (worktree / "tracked.txt").write_text("dirty", encoding="utf-8")
    if scenario == "unmerged":
        git(worktree, "commit", "--allow-empty", "-m", "not archived")
    _age(worktree, minutes=10)

    wrapper = tmp_path / "fake-bin" / "git"
    wrapper.write_text(
        '#!/bin/sh\n'
        'if [ "$1" = -C ] && [ "$2" = "$PARA_TEST_TARGET" ] && '
        '[ "$3" = status ] && [ "$PARA_TEST_SCENARIO" = status_failure ]; then\n'
        '  exit 1\n'
        'fi\n'
        'if [ "$PARA_TEST_SCENARIO" = late_untracked ]; then\n'
        '  for arg in "$@"; do\n'
        '    if [ "$arg" = remove ]; then printf late > "$PARA_TEST_TARGET/late.txt"; break; fi\n'
        '  done\n'
        'fi\n'
        'exec "$PARA_TEST_REAL_GIT" "$@"\n',
        encoding="utf-8",
    )
    wrapper.chmod(0o755)
    env.update({
        "XCMAX_WORKTREE_GC_ENABLED": "1",
        "XCMAX_REPO_ROOT": str(repo),
        "XCMAX_WORKTREE_ROOT": str(root),
        "XCMAX_WORKTREE_RETENTION_MINUTES": "1",
        "PARA_TEST_REAL_GIT": real_git,
        "PARA_TEST_TARGET": str(worktree),
        "PARA_TEST_SCENARIO": scenario,
        "PARA_TEST_ACTIVE_CWD": str(worktree) if scenario == "active" else "",
    })

    result = subprocess.run(
        ["bash", str(CLEANUP_SCRIPT), *(["--apply"] if apply else [])],
        env=env, text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert worktree.exists() is keep, result.stdout
    if scenario == "late_untracked":
        assert (worktree / "late.txt").read_text(encoding="utf-8") == "late"
    if scenario == "ignored":
        assert (worktree / "private.xlsx").read_text(encoding="utf-8") == "private"
    if scenario in ("hidden", "untracked"):
        assert (worktree / "output.txt").read_text(encoding="utf-8") == "private"
