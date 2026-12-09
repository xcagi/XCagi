import re
import shlex
import subprocess
from pathlib import Path

import pytest


def test_service_and_failed_rollback_recovery():
    result = subprocess.run(
        ["bash", str(Path(__file__).with_name("service_quiescence_mock.sh"))],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_replaced_service_pid_never_gets_interrupted(tmp_path):
    helper = Path(__file__).resolve().parents[2] / "scripts/deploy/lib/service_quiescence.sh"
    trace = tmp_path / "trace"
    script = f"""
source {shlex.quote(str(helper))}
TRACE={shlex.quote(str(trace))}
autonomy_evaluate_action() {{ return 0; }}
systemctl() {{
  case "$1" in
    show) if [[ "$2" == --property=ActiveState ]]; then echo active;
          elif [[ -f "$TRACE" ]]; then echo 43; else echo 42; fi ;;
    stop) touch "$TRACE" ;;
    kill) echo interrupted >> "$TRACE" ;;
    *) return 1 ;;
  esac
}}
if fhd_stop_service_for_release fixture.service release:test; then exit 2; fi
[[ "$FHD_SERVICE_QUIESCED" == 0 && ! -s "$TRACE" ]]
"""
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "mode,status", [("ok", 0), ("deny_rollback", 77), ("deny_restart", 78), ("stop_fails", 79), ("health_blocked", 81), ("admin_stale", 82)]
)
def test_real_rollback_checks_both_gates_and_stops_writes_first(tmp_path, mode, status):
    deploy = Path(__file__).resolve().parents[2] / "scripts/deploy"
    source = (deploy / "fhd-apply-release.sh").read_text()
    rollback = re.search(r"^rollback_from_backup\(\) \{\n.*?^\}", source, re.M | re.S)
    assert rollback is not None
    root, backup, trace = tmp_path / "runtime", tmp_path / "backup", tmp_path / "trace"
    root.mkdir()
    (backup / "app").mkdir(parents=True)
    dropins = tmp_path / "fixture.service.d"
    dropins.mkdir()
    override = dropins / "override.conf"
    override.write_text("candidate config")
    previous = backup / "systemd-dropins" / "previous"
    previous.mkdir(parents=True)
    (previous / override.name).write_text("original config")
    pending = root / ".deploy-identity-pending"
    pending.write_text(str(backup))
    identity = root / ".deploy-git-sha"
    identity.write_text("b" * 40)
    (backup / identity.name).write_text("a" * 40)
    (backup / ".deploy-sha256").write_text("b" * 64)
    (backup / ".deploy-admin-console-sha256").write_text("c" * 64)
    script = "\n".join(
        [
            "set -euo pipefail",
            f"source {shlex.quote(str(deploy / 'lib/service_quiescence.sh'))}",
            f"source {shlex.quote(str(deploy / 'lib/apply_recovery.sh'))}",
            f"DEPLOY_ROOT={shlex.quote(str(root))} BACKUP={shlex.quote(str(backup))}",
            f"TRACE={shlex.quote(str(trace))} MODE={shlex.quote(mode)}",
            f"MODS_UPDATE_STATE={shlex.quote(str(tmp_path / 'no-mod-transaction'))}",
            "SERVICE=fixture.service HEALTH_PORT=5100 TARBALL_SHA256=" + "a" * 64,
            "verify_restored_release_health() {",
            "  [[ $1 == 'http://127.0.0.1:5100/api/health?lite=true' && -z $3 ]] || return 93",
            f"  [[ $2 == {'a' * 40} && $4 == {'b' * 64} && $5 == {'c' * 64} ]] || return 94",
            "  echo health-readback >> \"$TRACE\"",
            '  [[ "$MODE" != health_blocked ]] || return 81',
            "}",
            'verify_release_admin_files() {',
            '  [[ "$1" == "$BACKUP/templates/admin-vue-dist" ]] || return 93',
            f'  [[ $2 == {"a" * 40} && $3 == {"c" * 64} ]] || return 94',
            '  echo admin-readback >> "$TRACE"',
            '  [[ "$MODE" != admin_stale ]] || return 82',
            '}',
            f"DROPIN_DIR={shlex.quote(str(dropins))}",
            "ADMIN_BACKUP_PRESENT=0 ADMIN_MODS_APPLIED=0 MOCK_STATE=active",
            "log() { :; }",
            """autonomy_evaluate_action() {
          printf 'gate:%s\\n' "$1" >> "$TRACE"
          if [[ "$MODE" == deny_rollback && "$1" == rollback_release ]]; then return 77; fi
          if [[ "$MODE" == deny_restart && "$1" == restart_service ]]; then return 78; fi
          return 0
        }""",
            """systemctl() {
          printf '%s\\n' "$1" >> "$TRACE"
          case "$1" in
            show) if [[ "$2" == --property=MainPID ]]; then
              if [[ "$MOCK_STATE" == inactive ]]; then echo 0; else echo 42; fi
              else printf '%s\\n' "$MOCK_STATE"; fi ;;
            stop) [[ "$MODE" != stop_fails ]] || return 79; MOCK_STATE=inactive ;;
            daemon-reload) [[ "$MOCK_STATE" == inactive ]] ;;
            restart) [[ "$2" == "$SERVICE" && ! -e "$DEPLOY_ROOT/.deploy-identity-pending" ]] || return 92
                     MOCK_STATE=active ;;
            is-active) [[ "$MOCK_STATE" == active ]] ;;
            *) return 90 ;;
          esac
        }""",
            """rsync() {
          [[ "$MOCK_STATE" == inactive ]] || return 91
          printf 'mutate\\n' >> "$TRACE"
        }""",
            rollback.group(0),
            # Conditional calls suppress Bash errexit inside functions; explicit
            # propagation must still prevent mutations after an authorization error.
            "if rollback_from_backup; then exit 0; else exit $?; fi",
        ]
    )
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=20)
    assert result.returncode == status, result.stderr
    events = trace.read_text().splitlines()
    if status and mode not in {"health_blocked", "admin_stale"}:
        assert not {"mutate", "daemon-reload", "restart"}.intersection(events)
        assert override.read_text() == "candidate config"
        assert identity.read_text() == "b" * 40 and pending.is_file()
    else:
        assert events.index("gate:rollback_release") < events.index("gate:restart_service")
        assert events.index("gate:restart_service") < events.index("stop") < events.index("mutate")
        assert events.index("mutate") < events.index("daemon-reload") < events.index("restart")
        if mode == "health_blocked":
            assert events[-2:] == ["is-active", "health-readback"]
        else:
            assert events[-3:] == ["is-active", "health-readback", "admin-readback"]
        assert override.read_text() == "original config"
        assert identity.read_text() == "a" * 40 and not pending.exists()


@pytest.mark.parametrize("rollback_status,copy_fails", [(0, False), (1, False), (1, True)])
def test_real_cleanup_preserves_failed_apply_transaction(tmp_path, rollback_status, copy_fails):
    deploy = Path(__file__).resolve().parents[2] / "scripts/deploy"
    source = (deploy / "fhd-apply-release.sh").read_text()
    cleanup = re.search(r"^cleanup_apply\(\) \{\n.*?^\}", source, re.M | re.S)
    assert cleanup is not None
    workspace = tmp_path / "apply"
    state = workspace / "mods-update-state"
    state.mkdir(parents=True)
    (state / "plan.json").write_text("preserve original transaction")
    backup = tmp_path / "backup"
    backup.mkdir()
    script = "\n".join(
        [
            "set -euo pipefail",
            f"source {shlex.quote(str(deploy / 'lib/apply_recovery.sh'))}",
            cleanup.group(0),
            "log() { :; }",
            f"rollback_from_backup() {{ return {rollback_status}; }}",
            "cp() { return 1; }" if copy_fails else ":",
            f"TMP={shlex.quote(str(workspace))}",
            f"MODS_UPDATE_STATE={shlex.quote(str(state))}",
            f"BACKUP={shlex.quote(str(backup))}",
            "TS=test MUTATION_STARTED=1 ROLLBACK_DONE=0 ROLLBACK_CONFIRMED=0",
            "FHD_SERVICE_STOP_ATTEMPTED=0 FHD_SERVICE_WAS_ACTIVE=0",
            "trap cleanup_apply EXIT",
            "false",
        ]
    )
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=20)
    assert result.returncode == 1
    if copy_fails:
        assert (state / "plan.json").read_text() == "preserve original transaction"
    else:
        assert not workspace.exists()
        recovery = backup / "recovery-test/mods-update-state/plan.json"
        assert recovery.read_text() == "preserve original transaction"
        assert (backup / ".recovery-required").is_file()


@pytest.mark.parametrize(
    "skip,has_manifest,pip_exit,expected,called",
    [("0", True, 0, 0, True), ("0", True, 23, 1, True),
     ("1", False, 23, 0, False), ("0", False, 0, 1, False)],
)
def test_service_requirements_respect_skip_and_fail_closed(
    tmp_path, skip, has_manifest, pip_exit, expected, called
):
    source = (Path(__file__).resolve().parents[2] / "scripts/deploy/fhd-apply-release.sh").read_text()
    match = re.search(
        r'^install_service_requirements\(\) \{\n.*?^\}\n\n'
        r'if \[\[ "\$\{FHD_SKIP_PIP:-0\}" != "1" \]\]; then\n'
        r'  install_service_requirements\nfi$',
        source, re.M | re.S,
    )
    assert match is not None
    assert "sync_orm_schema.py" not in source
    manifest = tmp_path / "requirements.txt"
    if has_manifest:
        manifest.write_text("# fixture\n")
    trace = tmp_path / "trace"
    interpreter = tmp_path / "service-python"
    interpreter.write_text(
        "#!/bin/bash\nprintf '%s\\n' \"$@\" > "
        + shlex.quote(str(trace)) + f"\nexit {pip_exit}\n"
    )
    interpreter.chmod(0o700)
    script = "\n".join(
        [
            "set -euo pipefail",
            f"DEPLOY_ROOT={shlex.quote(str(tmp_path))}",
            f"FHD_SERVICE_PYTHON={shlex.quote(str(interpreter))}",
            f"FHD_SKIP_PIP={skip}",
            "log() { :; }",
            "deploy_emit() { :; }",
            match.group(0),
        ]
    )
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=5)
    assert result.returncode == expected, result.stdout + result.stderr
    assert trace.exists() is called
    if called:
        assert trace.read_text().splitlines() == [
            "-m", "pip", "install", "--quiet", "--no-cache-dir", "-r", str(manifest),
        ]
