import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[3]
SOURCE = "c" * 40


@pytest.mark.parametrize(("overrides", "watch_exit", "expected"), [
    ({"run_attempt": 1}, 0, 1),
    ({"run_attempt": 2}, 0, 2),
    ({"run_attempt": 7}, 0, 7),
    ({"run_attempt": None}, 0, None),
    ({"run_attempt": 0}, 0, None),
    ({"run_attempt": "2"}, 0, None),
    ({"run_attempt": 1.5}, 0, None),
    ({"status": "in_progress"}, 0, None),
    ({"conclusion": "failure"}, 0, None),
    ({"conclusion": "cancelled"}, 0, None),
    ({"head_sha": "d" * 40}, 0, None),
    ({"id": 124}, 0, None),
    ({"head_repository": {"full_name": "other/repo"}}, 0, None),
    ({"head_branch": "other"}, 0, None),
    ({"path": ".github/workflows/other.yml"}, 0, None),
    ({"event": "push"}, 0, None),
    ({}, 1, None),
])
def test_nightly_relay_binds_completed_attempt(tmp_path, overrides, watch_exit, expected):
    workflow = yaml.safe_load((ROOT / ".github/workflows/nightly-release.yml").read_text())
    step = next(s for s in workflow["jobs"]["release"]["steps"]
                if s.get("name") == "Publish the verified build through the relay")
    run = {"id": 123, "run_attempt": 2, "status": "completed", "conclusion": "success",
           "head_sha": SOURCE, "head_branch": "main", "event": "workflow_dispatch",
           "head_repository": {"full_name": "example/test"},
           "path": ".github/workflows/build-all-packages.yml", **overrides}
    gh = tmp_path / "gh"
    gh.write_text('''#!/bin/bash
case "$1 $2" in
  'run list') echo 123;;
  'run watch') exit "$WATCH_EXIT";;
  'api repos/example/test/actions/runs/123') printf '%s' "$RUN_JSON";;
  'workflow run') printf '%s\\n' "$@" > "$ARGV_LOG";;
  *) exit 99;;
esac
''')
    gh.chmod(0o700)
    log = tmp_path / "argv"
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "SOURCE_SHA": SOURCE,
           "REPO": "example/test", "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
           "ARGV_LOG": str(log), "RUN_JSON": json.dumps(run), "WATCH_EXIT": str(watch_exit)}
    proc = subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True, text=True)
    if expected is None:
        assert proc.returncode != 0 and not log.exists()
    else:
        assert proc.returncode == 0, proc.stderr
        assert log.read_text().splitlines() == [
            "workflow", "run", "publish-release.yml", "--repo", "example/test", "--ref", "main",
            "-f", "run_id=123", "-f", f"run_attempt={expected}",
        ]
