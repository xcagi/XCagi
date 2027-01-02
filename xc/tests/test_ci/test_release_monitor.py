import json
import os
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.ci import ai_self_heal as heal
from scripts.ci import native_ci_retry as native
from scripts.ci import self_heal_freshness as fr

REPO = "fixture/xcagi"
SHA = "a" * 40
BUILD_PATH = ".github/workflows/build-all-packages.yml"
RUN = {
    "id": 15,
    "name": "Build All Packages",
    "workflow_id": 7,
    "path": BUILD_PATH,
    "head_sha": SHA,
    "head_branch": "main",
    "head_repository": {"full_name": REPO, "id": 6},
    "repository": {"full_name": REPO, "id": 6},
    "event": "workflow_dispatch",
    "created_at": "2026-11-01T00:00:00Z",
    "status": "completed",
    "conclusion": "failure",
    "run_attempt": 1,
}


def get_source(run=RUN, *, head=SHA, newer_success=None):
    def get(path, params):
        if path.endswith("/actions/runs/15"):
            return 200, run
        if path.endswith("/actions/workflows/7/runs"):
            return 200, {"workflow_runs": [newer_success] if newer_success else []}
        if path.endswith("/branches/main"):
            return 200, {"commit": {"sha": head}}
        raise AssertionError(path)

    return get


def test_current_release_failure_admitted_but_never_rerun():
    decision = fr.evaluate(
        workflow=RUN["name"], run_id=15, repo=REPO, get=get_source(), event_run=RUN
    )
    assert (decision.action, decision.disposition) == (fr.PROCEED, "current")
    write = Mock(side_effect=AssertionError("must not rerun/release"))
    assert native.retry(RUN, REPO, get_source(), write) == "failure"
    write.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        {"event": "pull_request"},
        {"head_branch": "feature"},
        {"head_repository": {"full_name": "other/xcagi", "id": 9}},
        {"repository": {"full_name": REPO, "id": 7}},
        {"head_repository": {}},
        {"conclusion": "cancelled"},
    ],
)
def test_release_source_identity_and_cancellation_do_not_dispatch(change):
    run = {**RUN, **change}
    d = fr.evaluate(workflow=run["name"], run_id=15, repo=REPO, get=get_source(run), event_run=run)
    assert d.action in {fr.BLOCK, fr.SKIP}
    write = Mock()
    if d.action == fr.BLOCK:
        with pytest.raises(ValueError):
            native.retry(run, REPO, get_source(run), write)
    else:
        assert native.retry(run, REPO, get_source(run), write) == "skipped"
    write.assert_not_called()


def test_stale_release_is_not_a_recovery_or_retry():
    d = fr.evaluate(
        workflow=RUN["name"], run_id=15, repo=REPO, get=get_source(head="b" * 40), event_run=RUN
    )
    assert (d.action, d.disposition) == (fr.SKIP, "superseded")
    write = Mock()
    assert native.retry(RUN, REPO, get_source(head="b" * 40), write) == "skipped"
    write.assert_not_called()


@pytest.mark.parametrize(
    "latest_status,latest_conclusion,expected",
    [
        ("completed", "failure", True),
        ("in_progress", None, False),
        ("completed", "success", False),
        ("completed", "cancelled", False),
    ],
)
def test_periodic_release_failure_backstop_only_actual_latest_failure(
    monkeypatch, latest_status, latest_conclusion, expected
):
    newer = {
        **RUN,
        "id": 16,
        "created_at": "2026-11-01T11:00:00Z",
        "status": latest_status,
        "conclusion": latest_conclusion,
    }

    def get(path, params):
        if path.endswith("/branches/main"):
            return 200, {"commit": {"sha": SHA}}
        if path.endswith("/actions/workflows/build-all-packages.yml/runs"):
            return 200, {"workflow_runs": [RUN, newer]}
        raise AssertionError(path)

    monkeypatch.setattr(heal, "_github_getter", lambda token, repo: get)
    main = Mock(return_value=0)
    monkeypatch.setattr(heal, "main", main)
    assert heal.scan_release_build("synthetic-test-token", REPO, dry_run=True) == 0
    assert main.call_count == int(expected)
    if expected:
        assert main.call_args.args[0] == [
            "--run-id",
            "16",
            "--workflow",
            "Build All Packages",
            "--branch",
            "main",
            "--head-repo",
            REPO,
            "--dry-run",
        ]


def test_release_incident_retains_original_owner_and_no_publish_instruction():
    response = Mock(status_code=201)
    response.json.return_value = {"html_url": "https://github.com/fixture/xcagi/issues/42"}
    client = Mock()
    client.post.return_value = response
    result = heal.create_remediation_issue(
        run_id=15,
        workflow="Build All Packages",
        branch="main",
        head_repo=REPO,
        fingerprint="f" * 64,
        log_excerpt="synthetic compiler failure",
        errors=[],
        token="synthetic-test-token",
        repo=REPO,
        client=client,
        markers=["Self-Heal-Workflow: `7@.github/workflows/build-all-packages.yml`"],
    )
    assert result.endswith("/42")
    body = client.post.call_args.kwargs["json"]["body"]
    assert "Release-Owner: `deploy-release-officer`" in body
    assert "不得重跑发布流水线、执行发布或替换现有签名制品" in body
    assert "Run ID: `15`" in body


def test_original_workflow_watches_build_not_publish_and_scheduled_backstop():
    from pathlib import Path

    yaml = (
        Path(__file__).resolve().parents[3] / ".github/workflows/fhd-ai-self-heal.yml"
    ).read_text()
    listener = next(line for line in yaml.splitlines() if "workflows:" in line)
    assert "Build All Packages" in listener
    assert "Publish Release" not in listener
    assert "--scan-release-build" in yaml


@pytest.mark.parametrize("changes", [None, {"status": "queued"}, {"conclusion": "cancelled"},
                                     {"conclusion": "success", "repository": {"id": 5}},
                                     {"head_sha": "b" * 40}, {"conclusion": "success"}])
def test_release_monitor_requires_current_build(monkeypatch, changes):
    def get(path, params):
        if path.endswith("/branches/main"):
            return 200, {"commit": {"sha": SHA}}
        return 200, {"workflow_runs": [{**RUN, **changes}] if changes else []}

    monkeypatch.setattr(heal, "_github_getter", lambda *_: get)
    monkeypatch.setattr(heal, "main", lambda *_: pytest.fail("unexpected dispatch"))
    assert heal.scan_release_build("fixture", REPO) == (0 if changes == {"conclusion": "success"} else 2)


BOT = {"login": "github-actions[bot]", "type": "Bot"}
OWNER = {"author_association": "OWNER", "body": "确认实现"}


def incident(run):
    source = fr.evaluate(workflow=run["name"], run_id=15, repo=REPO, get=get_source(run, head=run["head_sha"]))
    body = [f"Workflow: `{run['name']}`", "Run ID: `15`", "Branch: `main`",
            f"Head Repository: `{REPO}`", *fr.source_markers(source)]
    return {"number": 42, "state": "open", "user": BOT,
            "labels": [{"name": "ai-implement"}, {"name": "auto-incident"}],
            "body": "".join(f"- {field}\n" for field in body)}


CANDIDATES = ("draft", "changed", "wrong-owner", "wrong-base", "no-base", "wrong-subtask",
              "wrong-task", "conflict", "protected", "oversize", "skip-ci", "diverged",
              "version", "binary", "too-many", "hidden-protected", "multicommit",
              "lost-receipt", "approval-removed", "task-changed", "wrong-attempt-proof",
              "cancelled-subtask", "service-conflict", "get-conflict", "unapplied", "wrong-control",
              "not-native", "prior-pr", "missing-hash", "missing-hold", "wrong-issue", "plain-model")


def candidate_fixture(monkeypatch, root, case):
    pub = heal.recovery.para.repair.publication
    original = pub.run_command
    repo = root / "origin"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid", *args],
            cwd=repo, text=True,
        ).strip()

    git("init", "-qb", "main")
    git("remote", "add", "origin", f"https://github.com/{REPO}.git")
    git("commit", "--allow-empty", "-qm", "base")
    base = git("rev-parse", "HEAD")
    git("checkout", "-qb", "devfleet/fixture")
    if case == "diverged":
        git("checkout", "-q", "main")
        git("commit", "--allow-empty", "-qm", "other")
        base = git("rev-parse", "HEAD")
        git("checkout", "-q", "devfleet/fixture")
    if case in {"hidden-protected", "multicommit"}:
        extra = repo / ("extra.py" if case == "multicommit" else ".github/guard.py")
        extra.parent.mkdir(exist_ok=True)
        extra.write_text("first")
        git("add", "--", extra.name if case == "multicommit" else ".github/guard.py")
        git("commit", "-qm", "first")
        extra.unlink()
        git("add", "-u")
    path = repo / {"version": "xc/config/release_train.json",
                   "protected": "xc/scripts/ci/guard.py"}.get(case, "fixture.py")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" if case == "binary" else b"x\n" * (101 if case == "oversize" else 1))
    if case == "too-many":
        for i in range(5):
            (repo / f"other{i}.py").touch()
    git("add", "--", ".")
    git("commit", "-qm", "[skip ci]" if case == "skip-ci" else "candidate")

    sink = root / "sink"
    git("clone", "-q", "--bare", "--single-branch", "-b", "main", str(repo), str(sink))
    git("--git-dir", str(sink), "config", "uploadpack.allowFilter", "true")

    def local(args, *, cwd, env):
        assert "push" not in args
        argv = [sink.as_uri() if arg == f"https://github.com/{REPO}.git" else arg for arg in args]
        return original(argv, cwd=cwd, env={**env, "GIT_ALLOW_PROTOCOL": "file"})

    monkeypatch.setattr(pub, "run_command", local)
    return base, git("rev-parse", "HEAD")


def agent_report(root, request, control_id):
    # Exercise the installed agent functions with only local file transport and an offline Para ACK.
    request = dict(request, source="github_issue_dispatch", mode="code")
    script = r"""
      import vm from 'node:vm';
      import { readFileSync } from 'node:fs';
      import { execFileSync } from 'node:child_process';
      import { sourceIdentity } from './control_git_handoff.mjs';
      import { createParaReportOutbox, parseControlTaskTitle } from './control_receipt_outbox.mjs';
      import { parseGithubRepoFull } from './pushed_branch_pr.mjs';
      const {task, dir} = JSON.parse(readFileSync(0)), reports = [];
      const paraReports = createParaReportOutbox({ directory: dir+'/out', enabled:true, url:'offline', token:'fixture',
        fetcher: async (_, {body}) => { reports.push(JSON.parse(body)); return {ok:true, json:async()=>({accepted:true})}; } });
      paraReports.bind(task);
      const src = readFileSync('para_e2e_agent.mjs','utf8');
      const part = (a,b) => src.slice(src.indexOf(a),src.indexOf(b,src.indexOf(a)));
      const ctx = vm.createContext({ sourceIdentity, parseControlTaskTitle, parseGithubRepoFull, paraReports,
        candidateMode:()=>false, controlReceipts:{check:async()=>{},record:()=>{}}, taskSignal:()=>new AbortController().signal,
        taskExecutionReceipts:new WeakMap(), taskRuns:new Map(), executionKey:()=>'', credentialVault:{finishAttempt(){},redact:x=>x},
        git:(cwd,args)=>execFileSync('git',args.map(x=>x==='origin' && ['ls-remote','push'].includes(args[0])
          ? dir+'/sink' : x),{cwd,encoding:'utf8',stdio:['ignore','pipe','pipe']}).trim() });
      vm.runInContext(part('async function gitMaybe(', 'let cachedGuestToken') +
        part('async function headMovedFromBase(', 'async function waitForMeaningfulChanges(') +
        part('function mainRepairBinding(', 'async function settleCandidate(') +
        part('async function reportCodeIdentity(', 'async function reportCancellation('), ctx);
      const base=task.base_branch;
      await ctx.postTaskReport(task,{content:'checking workspace'});
      await ctx.finalizeTask(null,task,dir+'/origin',base,ctx.mainRepairBinding(task,base));
      process.stdout.write(JSON.stringify(reports));
    """
    task = {
        "task_id": "worker", "subtask_id": "job", "work_branch": "devfleet/fixture", "auto_merge": False,
        "title": f"[xcmax:{control_id}:{'b'*32}] {request['message'][:120]}", "base_branch": request["source_sha"],
        "repo_url": f"https://github.com/{REPO}.git", "description": json.dumps({"task_id": control_id, "request": request}),
    }
    rows = json.loads(subprocess.check_output(["node", "--input-type=module", "-e", script],
        input=json.dumps({"task": task, "dir": str(root)}), text=True, env={"PATH": os.environ["PATH"],
        "GIT_ALLOW_PROTOCOL": "file", "GIT_CONFIG_NOSYSTEM": "1", "HOME": str(root)},
        cwd=Path(__file__).resolve().parents[2] / "scripts/autonomy/runtime_tools"))
    running, final = rows
    assert running["status"] == "running" and final["status"] == "completed"
    return [running, dict(final, applied=1)]  # Para-side application flag, never supplied by the executor.


@pytest.mark.parametrize("case", ["build", "push", "no-owner", "foreign", "cancelled", "stale",
                                  *CANDIDATES, "wrong-sha", "pr-only", "no-source", "unbound",
                                  "pr", "wrong-attempt", "unprotected", "untrusted", "duplicate"])
def test_main_incident_route(monkeypatch, tmp_path, case):
    import sys
    p = heal.recovery.para
    run = dict(RUN)
    if case in CANDIDATES:
        run["head_sha"], head = candidate_fixture(monkeypatch, tmp_path, case)
        monkeypatch.setattr(sys.modules[__name__], "SHA", run["head_sha"])
    if case in {"push", "cancelled", "foreign"}:
        run.update(event="push", path=".github/workflows/engineering-checks.yml",
                   name="XCagi engineering checks")
    issue = incident(run)
    if case == "pr":
        issue["pull_request"] = {"url": "fixture"}
    if case == "untrusted":
        issue["user"] = {"login": "outsider", "type": "User"}
    if case == "wrong-sha":
        issue["body"] = issue["body"].replace(SHA, "b" * 40)
    if case == "no-source":
        issue["body"] = issue["body"].split("- Self-Heal-Source")[0]
    if case == "wrong-attempt":
        issue["body"] = issue["body"].replace("15/1", "15/2")
    if case == "foreign":
        run["repository"] = {"id": 9, "full_name": REPO}
    if case == "cancelled":
        run["conclusion"] = "cancelled"
    comments = [] if case == "no-owner" else [OWNER]
    output = tmp_path / "outputs"
    for key, val in {"GITHUB_OUTPUT": str(output), "GITHUB_REF_PROTECTED": "true", "GITHUB_SHA": SHA,
                         "GITHUB_REPOSITORY": REPO, "GITHUB_REPOSITORY_ID": "6", "GITHUB_ACTIONS": "true",
                         "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "workflow_dispatch",
                         "MODSTORE_PARA_DISPATCH_TOKEN": "fixture", "GITHUB_TOKEN": "fixture"}.items():
        monkeypatch.setenv(key, val)
    if case == "unprotected":
        monkeypatch.setenv("GITHUB_REF_PROTECTED", "false")
    monkeypatch.setattr(p, "REPORT_DIR", tmp_path)
    monkeypatch.setattr(p.impl, "_fetch_issue", lambda *_: issue)
    monkeypatch.setattr(p.impl, "_fetch_issue_comments", lambda *_: comments)
    monkeypatch.setattr(p, "_read_github", lambda _: get_source(run, head="b"*40 if case == "stale" else SHA))
    monkeypatch.setattr(p, "_comment", lambda r, t, body: comments.append({"user": BOT, "body": body}))
    calls = []
    task = {"id": "ctl", "state": "failed", "para_task_id": "worker"}

    if case in CANDIDATES:
        monkeypatch.setenv("PR_CREATE_TOKEN", "fixture")
        branch = "devfleet/fixture"
        task.update(id="c"*32, state="execution_completed", execution={
            "id": "bad" if case == "wrong-task" else "worker", "source": "para:/api/tasks", "status": "completed",
            "subtasks": [{"id": "job", "status": "cancelled" if case == "cancelled-subtask" else "completed",
                          "branch_name": "other" if case == "wrong-owner" else branch}],
        })
        pr = {"number": 88, "draft": True, "state": "open", "merged": False,
              "head": {"sha": head, "repo": RUN["repository"], "ref": branch},
              "base": {"sha": SHA, "repo": RUN["repository"], "ref": "main"}}
        monkeypatch.setattr(p, "_branch_head", lambda _, ref, token: head if ref == branch else SHA)
        def existing(*_):
            if case == "approval-removed":
                comments.remove(OWNER)
            if case == "lost-receipt":
                comments[:] = [OWNER]
            return {}
        monkeypatch.setattr(p, "_existing_pr", existing)
        monkeypatch.setattr(p.impl, "_gh_get", lambda url, _: pr if url.endswith("/pulls/88") else pytest.fail(url))
        def post(url, token, body):
            if url.endswith("/pulls"):
                assert case in {"draft", "multicommit", "missing-hold"} and body["draft"] and body["base"] == "main"
                return pr
            assert url.endswith("/labels") and "hold-merge" in body["labels"]
            return [] if case == "missing-hold" else [{"name": "hold-merge"}]
        monkeypatch.setattr(p.impl, "_gh_post", post)

    def service(self, method, path, body=None):
        if method == "POST":
            assert path == "/api/service/mac-control/tasks"
            calls.append(body)
            if case in CANDIDATES:
                original = dict(body)
                if case == "diverged":
                    original["source_sha"] = subprocess.check_output(["git", "merge-base", "main", "HEAD"],
                        cwd=tmp_path / "origin", text=True).strip()
                    original["message"] = original["message"].replace(SHA, original["source_sha"], 1)
                reports = agent_report(tmp_path, original, task["id"])
                last = reports[-1]
                data = json.loads(last["report"])
                assert data["base_sha"] == original["source_sha"] and data["commit_sha"] == head
                data.update({"wrong-base": {"base_sha": "b"*40}, "diverged": {"base_sha": SHA},
                             "wrong-attempt-proof": {"source_run_attempt": 2}, "wrong-control": {"control_task_id": "other"},
                             "not-native": {"source": "model"}, "wrong-issue": {"github_issue": 43},
                             "prior-pr": {"pr_url": "unapproved"}}.get(case, {}))
                if case in {"no-base", "missing-hash"}:
                    del data["base_sha" if case == "no-base" else "archive_sha256"]
                if case == "plain-model":
                    data = {k: data[k] for k in ("branch", "commit_sha", "pushed")}
                last.update({"unapplied": {"applied": 0}, "wrong-subtask": {"subtask_id": "bad"}}.get(case, {}))
                if data != json.loads(last["report"]):
                    last["report"] = json.dumps(data)
                if case == "conflict":
                    reports.append(dict(last, report=json.dumps(dict(data, commit_sha="b"*40))))
                task["execution"]["reports"] = reports
            if case == "changed":
                run["conclusion"] = "success"
            return {"success": True, "accepted": True, "task": task}
        if calls and case == "get-conflict" and "/tasks/" in path:
            return {"success": True, "task": dict(task, github_issue=99)}
        if calls and case == "service-conflict" and "/issues/" in path:
            return {"success": True, "task": dict(task, source_sha="b" * 40)}
        if calls and case == "task-changed" and "/issues/" in path:
            return {"success": True, "task": dict(task, para_task_id="other")}
        return {"success": True, "task": task if calls or case == "unbound" else None}

    monkeypatch.setattr(p.DispatchClient, "_call", service)
    args = ["dispatch", "--repo", REPO, "--issue-number", "42"]
    monkeypatch.setattr(sys, "argv", args + ["--resolve-only"])
    p.main()
    assert "repair_route=main" in output.read_text()
    monkeypatch.setenv("PARA_MAIN_INCIDENT_ONLY", "0" if case == "pr-only" else "1")
    monkeypatch.setenv("PARA_ORIGINAL_PR_ONLY", "1" if case == "pr-only" else "0")
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit) as exc:
        p.main()
    if case in CANDIDATES:
        allowed = case in {"draft", "multicommit"}
        assert len(calls) == 1 and exc.value.code == (0 if allowed else 6)
        assert ("pr_created" in comments[-1]["body"]) == allowed
        return
    if case not in {"build", "push", "duplicate"}:
        assert exc.value.code in {2, 6} and not calls
        return
    assert exc.value.code == 7  # failed execution must not turn green
    assert calls[0]["source_sha"] == SHA and calls[0]["base_branch"] == "main"
    assert calls[0]["request_key"] == p._issue_request_key(REPO, 42)
    assert '"source_run_id": 15' in comments[-1]["body"] and '"control_task_id": "ctl"' in comments[-1]["body"]
    if case == "duplicate":
        monkeypatch.setattr(sys, "argv", args + ["--control-task-id", "ctl"])
        with pytest.raises(SystemExit) as retried:
            p.main()
        assert retried.value.code == 7 and len(calls) == 1


@pytest.mark.parametrize("outcome", ["success", "failure", "active", "no-owner", "unknown"])
def test_main_recovers_observer_without_rerunning_build(outcome):
    recovery = heal.recovery
    key = "6e8921e0-4a0c-44ec-9ab1-4387fd253cb9"
    record = {"repo": REPO, "issue_number": 42, "base_branch": "main", "dispatch_run_id": 36,
                  "dispatch_request_id": key, "status": "unknown" if outcome == "unknown" else "accepted"}
    observer = dict(RUN, id=36, path=recovery.IMPLEMENT_PATH,
                    display_title=f"AI Issue Implement #42 [dispatch:{key}]",
                    status="in_progress" if outcome == "active" else "completed",
                    conclusion="success" if outcome == "success" else "failure")

    def get(path, params):
        if path.endswith("/comments"):
            return 200, [{"user": BOT, "body": recovery.receipt_body(record)},
                         {} if outcome == "no-owner" else OWNER]
        if path.endswith("/runs/36"):
            return 200, observer
        return get_source()(path, params)

    dispatch = Mock(return_value=True)
    result = recovery.reconcile_one(incident(RUN), repo=REPO, get=get, dispatch=dispatch,
                                    write=lambda *_: pytest.fail("rerun/closure"), dry_run=False)
    if outcome in {"success", "failure"}:
        dispatch.assert_called_once_with(f"https://github.com/{REPO}/issues/42", target_branch="main",
                                         control_task_id="")
        assert result["state"] == "resumed"
    else:
        dispatch.assert_not_called()
