import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


WORKFLOW = Path(__file__).resolve().parents[3] / ".github/workflows/nightly-release.yml"
REAL_GIT = shutil.which("git")
SIGNER = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid"]
CHECK = """import json, os, subprocess, sys
from pathlib import Path

def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()

base = sys.argv[sys.argv.index("--base") + 1]
with Path(os.environ["CHECK_LOG"]).open("a") as stream:
    print(json.dumps([git("rev-parse", "HEAD"), base]), file=stream)
mode = os.environ["CHECK_MODE"]
if mode in ("dirty-deny", "repair") and (mode != "repair" or not Path("fixed").read_text()):
    with Path("fixed").open("a") as output:
        print("correction", file=output)
    sys.exit(1)
if mode == "dirty-allow":
    Path("unverified").write_text("unexpected worktree edit")
if mode == "move-head":
    subprocess.run(["git", "commit", "--allow-empty", "-qm", "unexpected head"], check=True)
if Path("../disallow").exists() or mode == "deny":
    sys.exit(1)
"""


def git(cwd, *args):
    return subprocess.check_output([REAL_GIT, *SIGNER, *args], cwd=cwd, text=True).strip()


@pytest.mark.parametrize(
    ("mode", "racing_commit", "accepted", "checks"),
    [
        ("deny", "", False, 1),
        ("dirty-allow", "", False, 1),
        ("move-head", "", False, 1),
        ("dirty-deny", "", False, 3),
        ("allow", "disallow", False, 1),
        ("repair", "", True, 2),
        ("allow", "concurrent", True, 1),
        ("race-on-push", "", True, 2),
    ],
)
def test_only_exact_checked_nightly_head_can_be_pushed(
    tmp_path, mode, racing_commit, accepted, checks
):
    bare, work, other = (tmp_path / name for name in ["upstream.git", "runner", "concurrent"])
    git(tmp_path, "init", "-q", "--bare", "--initial-branch=main", str(bare))
    git(tmp_path, "clone", "-q", str(bare), str(work))
    preflight = work / "xc/scripts/dev/push_preflight.py"
    preflight.parent.mkdir(parents=True)
    preflight.write_text(CHECK)
    (work / "xc/fixed").write_text("")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "seed")
    git(work, "push", "-q", "origin", "main")
    git(tmp_path, "clone", "-q", str(bare), str(other))
    if racing_commit or mode == "race-on-push":
        (other / (racing_commit or "concurrent")).write_text("new upstream change\n")
        git(other, "add", "-A")
        git(other, "commit", "-qm", "concurrent change")
        if racing_commit:
            git(other, "push", "-q", "origin", "main")
    previous = git(bare, "rev-parse", "main")
    (work / "candidate").write_text("prepared release\n")
    case_env = {
        **os.environ,
        "CHECK_LOG": str(tmp_path / "checks"),
        "GITHUB_OUTPUT": str(tmp_path / "outputs"),
        "CHECK_MODE": mode,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "OTHER_REPO": str(other),
        "RACE_SENTINEL": str(tmp_path / "raced"),
        "REAL_GIT": REAL_GIT,
    }
    # On the first attempted push a second clone advances the real temporary bare remote.
    shim = tmp_path / "git"
    shim.write_text(
        "#!/bin/bash\nset -eu\n"
        'if [[ "$1" == push && "$CHECK_MODE" == race-on-push && ! -e "$RACE_SENTINEL" ]]; then\n'
        '  touch "$RACE_SENTINEL"\n'
        '  "$REAL_GIT" -C "$OTHER_REPO" push -q origin main\n'
        'fi\nexec "$REAL_GIT" "$@"\n'
    )
    shim.chmod(0o700)
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["release"]["steps"]
    step = next(s for s in steps if s.get("name") == "Commit the nightly candidate to main")
    command = (
        step["run"]
        .replace("${{ steps.prepare.outputs.version }}", "2.1.0.3")
        .replace("${{ steps.prepare.outputs.day }}", "2026-01-01")
    )
    proc = subprocess.run(
        ["bash", "-c", command], cwd=work, env=case_env, capture_output=True, text=True
    )
    assert (proc.returncode == 0) == accepted, proc.stdout + proc.stderr
    records = [json.loads(line) for line in Path(case_env["CHECK_LOG"]).read_text().splitlines()]
    assert len(records) == checks
    pushed = git(bare, "rev-parse", "main")
    output = Path(case_env["GITHUB_OUTPUT"])
    if accepted:
        assert output.read_text() == f"source_sha={pushed}\n"
        assert pushed != previous
        assert records[-1] == [pushed, git(bare, "rev-parse", "main^")]
        if mode == "race-on-push":
            assert records[0] != records[1]
    else:
        assert not output.exists()
        assert pushed == previous
        assert git(bare, "ls-tree", "--name-only", "main", "candidate") == ""


@pytest.mark.parametrize(("states", "merge_exit", "merge_requested", "returncode", "outputs"), [
    (["CLOSED"], 0, False, 0, "skip=true"),
    (["MERGED"], 0, False, 0, "number=42"),
    (["OPEN", "MERGED"], 0, True, 0, "number=42"),
    (["OPEN", "OPEN", "MERGED"], 0, True, 0, "number=42"),
    (["OPEN", "CLOSED"], 0, True, 0, "skip=true"),
    (["OPEN"], 0, True, 1, ""),
    (["OPEN", "MERGED"], 22, True, 0, "number=42"),
    (["OPEN", "CLOSED"], 22, True, 0, "skip=true"),
    (["OPEN"], 22, True, 22, ""),
    (["OPEN", "READ_ERROR"], 22, True, 23, ""),
])
def test_nightly_requires_merged_changelog(tmp_path, states, merge_exit, merge_requested, returncode, outputs):
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["release"]["steps"]
    step = next(s for s in steps if s.get("id") == "changelog")
    command = (step["run"].replace("${{ inputs.force }}", "false")
               .replace("${{ github.event.pull_request.number }}", "42"))
    (tmp_path / "states").write_text("\n".join(states) + "\n")
    # Model GitHub returning OPEN until a queued merge actually lands, or indefinitely.
    shell = """
gh() {
  case "$2" in
    view)
      if [[ "$*" == *'--json mergeable'* ]]; then
        echo MERGEABLE
      else
        [[ "$(head -n 1 states)" != READ_ERROR ]] || return 23
        head -n 1 states
        if [[ $(wc -l < states) -gt 1 ]]; then tail -n +2 states > remaining; mv remaining states; fi
      fi ;;
    merge) touch merge-requested; return "$MERGE_EXIT" ;;
    *) return 2 ;;
  esac
}
sleep() { :; }
"""
    output = tmp_path / "output"
    output.touch()
    env = {**os.environ, "GH_TOKEN": "fixture", "REPO": "owner/repo",
           "GITHUB_EVENT_NAME": "pull_request", "GITHUB_OUTPUT": str(output), "MERGE_EXIT": str(merge_exit)}
    run = subprocess.run(["bash", "-c", shell + command], cwd=tmp_path, env=env,
                         capture_output=True, text=True)
    assert run.returncode == returncode, run.stdout + run.stderr
    assert output.read_text().strip() == outputs
    assert (tmp_path / "merge-requested").exists() == merge_requested
