"""Isolated update transaction: never advance receipt after a failed backend step."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[3]
    / "成都修茈科技有限公司/MODstore_deploy/scripts/xcmax-site-auto-update.sh"
)
NAMES = ("xcmax.sha", "modstore.sha", "site.sha")
STUBS = """set -euo pipefail
log() { printf '%s\\n' "$*" >> "$LOG"; }
ensure_scheduler_unit() { :; }
systemctl() {
  case "$1" in
    is-enabled) [[ "$2" == modstore && "$FAIL" != missing ]];;
    restart) [[ "$FAIL" != restart ]];;
    *) return 1;;
  esac
}
cp() { [[ "$FAIL" != copy ]] || return 1; command cp "$@"; }
sync_site_static() { :; }
publish_site_static_to_live() { :; }
sync_market_public_assets() { :; }
sync_corp_butler_assets() { :; }
sync_corp_pages_to_dist_fallback() { :; }
build_market() { :; }
ensure_market_dist() { :; }
validate_market_dist_identity() { :; }
java_payment_build() { :; }
docker_stack_up() { :; }
"""


def _candidate():
    source = SCRIPT.read_text(encoding="utf-8")
    # Run the original functions and the actual receipt-writing transaction,
    # omitting only outer Git fetch, locks and pin checks (not exercised here).
    sections = (
        ("paths_changed_since()", "sync_site_static()"),
        ("publish_backend_source_to_live()", "java_payment_build()"),
        ("restart_app_services()", 'OLD_XCMAX_SHA=""'),
    )
    return STUBS + "\n".join(
        source[source.index(start):source.index(end, source.index(start))]
        for start, end in sections
    ) + source[source.index("\n(\nREPO_CHANGED=false"):]


@pytest.mark.skipif(
    not all(shutil.which(x) for x in ("bash", "git", "rsync")),
    reason="requires local Bash, Git and rsync",
)
@pytest.mark.parametrize(
    "failure",
    ["rsync", "copy", "pip-upgrade", "pip-install", "restart", "missing", "source", "first"],
)
def test_backend_failure_preserves_receipts_and_retries_same_commit(tmp_path, failure):
    root = tmp_path / "repo"
    root.mkdir()

    def git(*args):
        return subprocess.check_output(
            ["git", "-C", str(root), *args], text=True
        ).strip()

    git("init", "-q")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "test")
    prefix = "成都修茈科技有限公司/MODstore_deploy"
    src = root / prefix / "modstore_server"
    src.mkdir(parents=True)
    (src / "api.py").write_text("old")
    (src.parent / "requirements.txt").write_text("old")
    git("add", ".")
    git("commit", "-qm", "old")
    old = git("rev-parse", "HEAD")
    (src / "api.py").write_text("new backend")
    (src.parent / "requirements.txt").write_text("new")
    git("add", ".")
    git("commit", "-qm", "new")
    new = git("rev-parse", "HEAD")

    live = tmp_path / "live"
    live.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    site = tmp_path / "site"
    site.mkdir()
    venv = live / ".venv/bin"
    venv.mkdir(parents=True)
    (venv / "activate").write_text('export PATH="' + str(venv) + ':$PATH"\n')
    pip = venv / "pip"
    pip.write_text(
        '#!/bin/bash\ncase "$*" in\n'
        '*"-U pip"*) [[ "$FAIL" != pip-upgrade ]];;\n'
        '*) [[ "$FAIL" != pip-install ]];;\nesac\n'
    )
    pip.chmod(0o755)
    if failure != "first":
        for name in NAMES:
            (state / name).write_text(old + "\n")

    dest = live / "modstore_server"
    if failure == "rsync":
        dest.write_text("obstacle")
    else:
        dest.mkdir()
        (dest / "api.py").write_text("old")
    if failure == "source":
        src.rename(src.with_name("hidden"))

    env = {
        **os.environ,
        "XCMAX_ROOT": str(root),
        "MODSTORE_PREFIX": prefix,
        "MODSTORE_ROOT": str(live),
        "SITE_ROOT": str(site),
        "SITE_SUBDIR": "成都修茈科技有限公司",
        "STATE_DIR": str(state),
        "LOG": str(tmp_path / "log"),
        "OLD_XCMAX_SHA": "" if failure == "first" else old,
        "NEW_XCMAX_SHA": new,
        "FAIL": "pip-install" if failure == "first" else failure,
        "XCMAX_FORCE_SITE_PUBLISH": "0",
    }

    def run():
        return subprocess.run(
            ["bash", "-c", _candidate()],
            env=env, capture_output=True, text=True, timeout=20,
        )

    result = run()
    assert result.returncode != 0, result.stderr
    for name in NAMES:
        if failure == "first":
            assert not (state / name).exists()
        else:
            assert (state / name).read_text().strip() == old
    assert "自动更新完成" not in (tmp_path / "log").read_text()

    if failure == "rsync":
        dest.unlink()
        dest.mkdir()
    if failure == "source":
        src.with_name("hidden").rename(src)
    env["FAIL"] = "none"
    result = run()
    assert result.returncode == 0, result.stderr
    assert (dest / "api.py").read_text() == "new backend"
    assert (live / "requirements.txt").read_text() == "new"
    assert all((state / name).read_text().strip() == new for name in NAMES)
    assert "自动更新完成" in (tmp_path / "log").read_text()
