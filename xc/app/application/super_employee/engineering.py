"""One approved management engineering operation and its independently readable Git evidence."""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from app.application.super_employee.cli import CliExecutionError, CliExecutor
from app.application.super_employee.engineering_pr import (
    ensure_draft_pr,
    github_repository,
    read_open_draft_pr,
    verify_pr,
)
from app.application.super_employee.policy import EmployeePolicy
from app.application.super_employee.profiles import CODEX_PROFILE
from app.application.super_employee.protocols import CliPorts
from app.application.workspaces import WorkspaceError, get_workspace_registry
from app.security.log_redaction import redact_log_text

_ERRORS = (OSError, ValueError, WorkspaceError, subprocess.SubprocessError, CliExecutionError)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _git(cwd: Path, *args: str, optional: bool = False, input_text: str | None = None) -> str:
    env = {key: val for key, val in os.environ.items() if not key.startswith("GIT_")}
    result = subprocess.run(
        ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false", *args],
        cwd=cwd,
        env={**env, "GIT_TERMINAL_PROMPT": "0"},
        capture_output=True,
        input=input_text,
        encoding="utf-8",
        errors="replace",
        timeout=180,
        check=not optional,
    )
    return result.stdout.rstrip("\n") if result.returncode == 0 else ""


def _verify_command() -> str:
    return (
        os.environ.get("XCMAX_ENGINEERING_VERIFY_CMD")
        or os.environ.get("XCMAX_CLAUDE_VERIFY_CMD")
        or ""
    ).strip()


def engineering_workspace_binding(workspace_id: str) -> dict:
    """Bind host-owned inputs before approval, including the effective push destination."""
    try:
        return _workspace_binding(workspace_id)
    except (WorkspaceError, OSError, subprocess.SubprocessError) as exc:
        raise ValueError("登记的 Git 工作区不可用") from exc


def _workspace_binding(workspace_id: str) -> dict:
    ws = get_workspace_registry().get(workspace_id)
    if ws.id != workspace_id or ws.vcs_kind != "git":
        raise WorkspaceError("需要已登记的 Git 工作区")
    root = ws.root.resolve(strict=True)
    if Path(_git(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise WorkspaceError("登记目录必须是 Git 项目根目录")
    branch = ws.default_branch
    _git(root, "check-ref-format", "--branch", branch)
    base = _git(root, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}")
    common = _git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")
    origin = _git(root, "remote", "get-url", "--push", "--all", "origin", optional=True)
    if "\n" in origin:
        raise WorkspaceError("工作区 origin 包含多个推送目标")
    return {
        "workspace_id": ws.id,
        "root": str(root),
        "git_dir": common,
        "base_commit": base,
        "default_branch": branch,
        "verify_sha256": _digest(_verify_command()),
        "origin_sha256": _digest(origin),
    }


def _paths(binding: dict, request_id: str) -> tuple[str, Path, Path]:
    key = _digest(json.dumps([binding["workspace_id"], request_id], ensure_ascii=False))
    branch = f"xiaox/engineering/{key[:32]}"
    record = Path(binding["git_dir"]) / "xcagi-engineering" / key
    worktree = Path(binding["root"]).parent / ".xcmax-worktrees" / f"engineering-{key}"
    return branch, record, worktree


def _child_env() -> dict[str, str]:
    keys = ("PATH", "SystemRoot", "WINDIR", "LANG", "LC_ALL", "HOME", "USERPROFILE")
    return {
        **{k: os.environ[k] for k in keys if k in os.environ},
        "CI": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


_SANDBOX_CONFIG = (
    "sandbox_workspace_write.network_access=false",
    "sandbox_workspace_write.writable_roots=[]",
    "sandbox_workspace_write.exclude_slash_tmp=true",
    "sandbox_workspace_write.exclude_tmpdir_env_var=true",
)


def _config_args(settings: tuple[str, ...]) -> list[str]:
    return [arg for setting in settings for arg in ("-c", setting)]


def _edit(cli: str, cwd: Path, task: str) -> None:
    policy = EmployeePolicy(CODEX_PROFILE)

    def restricted(command: list[str]) -> list[str]:
        command[command.index("--sandbox") + 1] = "workspace-write"
        index = command.index("exec") + 1
        command[index:index] = [
            "--ignore-rules",
            "--ignore-user-config",
            *_config_args(
                (*_SANDBOX_CONFIG, 'shell_environment_policy.inherit="core"', "mcp_servers={}")
            ),
        ]
        return command

    env = _child_env()
    # Only the Codex process needs its model authentication. Its child shells use core env.
    for key in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_HOME"):
        if key in os.environ:
            env[key] = os.environ[key]
    executor = CliExecutor(
        CODEX_PROFILE,
        CliPorts(
            runner=lambda: subprocess.run,
            apply_scope=restricted,
            environment=lambda: env,
            idle_timeout=policy.cli_idle_timeout_seconds,
            hard_cap=policy.cli_hard_cap_seconds,
            run_idle=lambda *args: executor.run_cli_idle(*args),
        ),
    )
    executor.run_cli_once(
        cli,
        "你在本次授权的隔离 Git 工作树中。先阅读项目并查明相关的测试、构建命令；实现需求并补充测试。"
        "在本次任务内运行相关检查，定位失败原因、修复并复测，直到通过或能给出具体阻塞原因。"
        "宿主会独立验证并提交改动，请将改动保留在工作树，不提交、不推送。\n\n" + task,
        str(cwd),
    )


def _python_project(directory: Path) -> bool:
    return (
        (directory / "pyproject.toml").is_file()
        or (directory / "pytest.ini").is_file()
        or (directory / "tests").is_dir()
    )


def _node_checks(directory: Path) -> list[list[str]]:
    manifest = directory / "package.json"
    if not manifest.is_file() or manifest.is_symlink():
        return []
    scripts = json.loads(manifest.read_text(encoding="utf-8")).get("scripts", {})
    if not isinstance(scripts, dict):
        raise ValueError("项目 package.json 中的 scripts 无效")
    return [["npm", "run", script] for script in ("test", "build") if script in scripts]


_CARGO_TEST = ["cargo", "test", "--frozen"]
_WEB = set(".js .mjs .cjs .ts .tsx .jsx .css .html .vue .json .scss .svelte .yaml .yml".split())


def _rust_project(directory: Path) -> bool:
    manifest = directory / "Cargo.toml"
    if manifest.is_symlink():
        raise ValueError("Cargo 清单不能是链接")
    return manifest.is_file()


def _rust_passed(log: Path) -> bool:
    import re

    with log.open("rb") as stream:
        return any(re.match(rb"test result: ok[.] [1-9][0-9]* passed; 0 failed;", line) for line in stream)


def _checks(worktree: Path, paths: list[str] | None) -> list[tuple[Path, list[str]]]:
    custom = _verify_command()
    if custom:
        return [(worktree, shlex.split(custom))]
    checks = []
    pytest = [sys.executable, "-m", "pytest", "-q"]
    missing = "未找到项目测试或构建入口，请在宿主配置 XCMAX_ENGINEERING_VERIFY_CMD"
    if paths is None:
        # Run the root project, or its top-level projects for a container-only monorepo.
        directories = [worktree]
        if not (_python_project(worktree) or (worktree / "package.json").is_file() or _rust_project(worktree)):
            directories = [
                path
                for name in _git(worktree, "ls-tree", "-d", "--name-only", "-z", "HEAD").split("\0")
                if name and (path := worktree / name).is_dir() and not path.is_symlink()
            ]
        for directory in directories:
            if _rust_project(directory):
                checks.append((directory, _CARGO_TEST.copy()))
            if _python_project(directory):
                checks.append((directory, pytest))
            checks.extend((directory, command) for command in _node_checks(directory))
    else:
        for name in paths:
            path = worktree / name
            parent = path.parent
            while parent.is_relative_to(worktree):
                if parent.resolve() != parent:
                    raise ValueError("项目测试目录越出登记的工作树")
                if path.suffix == ".py":
                    commands = [pytest] if _python_project(parent) else []
                elif path.suffix == ".rs" or path.name in {"Cargo.toml", "Cargo.lock"}:
                    commands = [_CARGO_TEST.copy()] if _rust_project(parent) else []
                elif path.suffix in _WEB:
                    commands = _node_checks(parent)
                    if not commands and (parent / "package.json").is_file():
                        raise ValueError(missing)
                else:
                    commands = []
                if commands:
                    checks.extend((parent, cmd) for cmd in commands if (parent, cmd) not in checks)
                    break
                parent = parent.parent
            else:
                if path.suffix.lower() not in {".md", ".rst", ".txt"}:
                    raise ValueError(missing)
    if not checks:
        raise ValueError(missing)
    return checks


def _verify_process(cli: str, cwd: Path, command: list[str], output) -> int:
    # The project owns its test/build scripts. Execute them inside the same CLI sandbox.
    args = [
        cli,
        "sandbox",
        *_config_args(('sandbox_mode="workspace-write"', *_SANDBOX_CONFIG)),
        "--",
        *command,
    ]
    with (
        tempfile.TemporaryDirectory(prefix="xcagi-check-config-") as config,
        tempfile.TemporaryDirectory(dir=cwd, prefix=".xcagi-check-") as scratch,
    ):
        env = {
            **_child_env(),
            "HOME": scratch,
            "USERPROFILE": scratch,
            "CODEX_HOME": config,
            "TMPDIR": scratch,
            "TEMP": scratch,
            "TMP": scratch,
        }
        if command == _CARGO_TEST:
            from app.application.super_employee.engineering_cargo import cargo_environment

            cargo_environment(cwd, scratch, config, env)
        return subprocess.run(
            args,
            cwd=cwd,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
            timeout=1800,
            check=False,
        ).returncode


def _log_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _changed(root: Path, base: str, target: str) -> list[str]:
    return [
        p
        for p in _git(root, "diff", "--name-only", "-z", "--no-renames", base, target).split("\0")
        if p
    ]


def run_engineering(
    *,
    workspace_id: str,
    task: str,
    request_id: str,
    publish: bool,
    operation: str = "change",
    open_pr: bool = False,
    expected_binding: dict | None = None,
    before_publish: Callable[[], None] | None = None,
    patch: str | None = None,
    ticket_id: int | None = None,
    revision: dict | None = None,
    revision_source: dict | None = None,
) -> dict:
    result = {
        "success": False,
        "workspace_id": workspace_id,
        "request_id": request_id,
        "operation": operation,
        "open_pr": open_pr,
        "execution_started": False,
        "execution_state": "not_started",
        "retryable": False,
    }
    stage = "workspace"
    try:
        if not request_id or not task.strip() or type(publish) is not bool:
            raise ValueError("无效的工程任务参数")
        if operation not in {"change", "verify"} or (operation == "verify" and publish):
            raise ValueError("只验证已有提交时不能推送")
        if type(open_pr) is not bool or (open_pr and (not publish or operation != "change")):
            raise ValueError("创建草稿 PR 需要同时授权代码变更和推送")
        if patch is not None and (
            operation != "change"
            or not isinstance(patch, str)
            or not patch.strip()
            or len(patch) > 16000
            or "\x00" in patch
        ):
            raise ValueError("工程补丁无效或不适用于当前操作")
        binding = engineering_workspace_binding(workspace_id)
        if expected_binding is not None and binding != expected_binding:
            raise ValueError("工作区、验证命令或发布目标已变化，需要重新审批")
        root, base = Path(binding["root"]), binding["base_commit"]
        branch, record, worktree = _paths(binding, request_id)
        if open_pr:
            repository = github_repository(_git(root, "remote", "get-url", "--push", "origin"))
        cli = EmployeePolicy(CODEX_PROFILE).cli_path()
        if not cli:
            try:
                from codex_cli_bin import bundled_codex_path

                cli = str(bundled_codex_path())
            except (ImportError, OSError, RuntimeError) as exc:
                raise ValueError("宿主未安装 Codex 工程执行器") from exc
        signature_data = [binding, task, operation, publish, open_pr]
        if ticket_id is not None:
            if type(ticket_id) is not int or ticket_id <= 0 or not open_pr:
                raise ValueError("工单关联仅限正式草稿 PR 交付")
            result["ticket_id"] = ticket_id
            signature_data.append(ticket_id)
        published_branch = branch
        prior_pr = None
        if revision is not None:
            if (
                ticket_id is None
                or patch is None
                or not isinstance(revision_source, dict)
                or revision.get("expected_head_sha") is None
            ):
                raise ValueError("草稿 PR 修订需要原工单、原已批准回执及限定补丁")
            prior = revision_source["result"]
            prior_request = revision_source["request_id"]
            prior_pr = prior["pull_request"]
            if (
                prior["ticket_id"] != ticket_id
                or prior["commit"] != revision["expected_head_sha"]
                or prior_pr["number"] != revision["expected_pr_number"]
                or prior_pr["base_commit"] != binding["base_commit"]
                or prior_pr["repository"] != repository
                or not verify_engineering(
                    workspace_id=workspace_id,
                    request_id=prior_request,
                    result=prior,
                    publish=True,
                    open_pr=True,
                    patch=revision_source["patch"],
                    ticket_id=ticket_id,
                    revision=revision_source["revision"],
                )
            ):
                raise ValueError("原已批准草稿 PR 回执或远端 HEAD 已变化")
            published_branch = prior_pr["head"]
            base = prior["commit"]
            read_open_draft_pr(
                prior_pr,
                repository=repository,
                head=published_branch,
                base=binding["default_branch"],
                base_commit=binding["base_commit"],
                commit=base,
            )
            result.update(
                revision=revision,
                prior_request_id=prior_request,
                published_branch=published_branch,
            )
            signature_data.extend([revision, prior_request])
        elif revision_source is not None:
            raise ValueError("修订必须由原工程审批明确提出")
        if patch is not None:
            result["patch_sha256"] = _digest(patch)
            signature_data.append(result["patch_sha256"])
        signature = _digest(json.dumps(signature_data, sort_keys=True))
        record.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            record.mkdir(mode=0o700)
        except FileExistsError:
            stage = "reconciliation"
            result.pop("execution_started", None)
            result.update(execution_state="unknown", reconciliation_required=True)
            stored = json.loads((record / "receipt.json").read_text())
            saved = stored["result"]
            if stored["signature"] == signature and verify_engineering(
                workspace_id=workspace_id,
                request_id=request_id,
                result=saved,
                publish=publish,
                operation=operation,
                open_pr=open_pr,
                patch=patch,
                ticket_id=ticket_id,
                revision=revision,
            ):
                return saved
            raise ValueError("已有原任务记录，需要核对")
        result.update(branch=branch, workspace=str(worktree), base_commit=base)
        worktree.parent.mkdir(parents=True, exist_ok=True)
        _git(root, "worktree", "add", "-b", branch, str(worktree), base)
        result.update(
            execution_started=True,
            workspace_preserved=True,
            execution_state="failed",
            reconciliation_required=True,
        )
        if operation == "change":
            stage = "coding"
            if patch is None:
                _edit(cli, worktree, task)
            else:
                # Apply the model-authored patch within the original isolated worktree.
                _git(worktree, "apply", "--index", "--whitespace=error-all", "-", input_text=patch)
        stage = "verification"
        if (
            _git(worktree, "symbolic-ref", "HEAD") != f"refs/heads/{branch}"
            or _git(worktree, "rev-parse", "HEAD") != base
        ):
            raise ValueError("工程执行器更改了原分支或提交")
        if patch is None:
            _git(worktree, "add", "-A", "--", ".")
        else:
            _git(worktree, "diff", "--quiet", "--no-ext-diff", "--")
        tree = _git(worktree, "write-tree")
        if operation == "change" and tree == _git(root, "rev-parse", f"{base}^{{tree}}"):
            raise ValueError("工作树没有可交付的代码变更")
        changed = _changed(root, base, tree)
        result.update(verification=[], changed_files=changed, tree=tree)
        for index, (cwd, command) in enumerate(
            _checks(worktree, changed if operation == "change" else None)
        ):
            log = record / f"check-{index}.log"
            with log.open("xb") as output:
                code = _verify_process(cli, cwd, command, output)
            with log.open("rb") as output:
                output.seek(max(0, log.stat().st_size - 3000))
                summary = redact_log_text(output.read().decode(errors="replace"))
            result["verification"].append(
                {
                    "cwd": cwd.relative_to(worktree).as_posix(),
                    "command": command,
                    "exit_code": code,
                    "log_sha256": _log_digest(log),
                    "output_tail": summary,
                }
            )
            if code:
                raise ValueError(f"项目验证失败（退出码 {code}）")
            if command == _CARGO_TEST and not _rust_passed(log):
                raise ValueError("Cargo 没有可核验的通过用例")
        # The original index identifies the verified sources. Do not add files emitted by tests.
        _git(worktree, "diff", "--quiet", "--no-ext-diff", "--")
        if _git(worktree, "write-tree") != tree:
            raise ValueError("验证后源码发生变化，需要重新验证")
        commit = base
        if operation == "change":
            stage = "commit"
            _git(
                worktree,
                "commit",
                "--no-gpg-sign",
                "-m",
                "小 X：更新 " + changed[0].splitlines()[0][:100],
            )
            commit = _git(worktree, "rev-parse", "HEAD")
        result.update(commit=commit, published=False)
        if _git(root, "rev-parse", f"{commit}^{{tree}}") != tree:
            raise ValueError("提交与已验证的源代码不同")
        if publish:
            stage = "publication"
            if engineering_workspace_binding(workspace_id) != binding:
                raise ValueError("发布前工作区或推送目标发生变化")
            if before_publish is not None:
                before_publish()
            if prior_pr is not None:
                # Exact prior head and draft state again, after tests and live approval.
                origin = _git(root, "remote", "get-url", "--push", "origin")
                ref = f"refs/heads/{published_branch}"
                if (
                    _git(root, "ls-remote", "--refs", "--", origin, ref) != f"{base}\t{ref}"
                    or _git(root, "rev-parse", f"{commit}^") != base
                ):
                    raise ValueError("原草稿 PR 分支已变化，停止修订")
                read_open_draft_pr(
                    prior_pr,
                    repository=repository,
                    head=published_branch,
                    base=binding["default_branch"],
                    base_commit=binding["base_commit"],
                    commit=base,
                )
                # Ordinary fast-forward push only. Never force, rewrite or merge.
                if before_publish is not None:
                    before_publish()
            _git(root, "push", "origin", f"{commit}:refs/heads/{published_branch}")
            result["published"] = True
        if open_pr:
            stage = "pull_request"
            if engineering_workspace_binding(workspace_id) != binding:
                raise ValueError("创建 PR 前登记仓库或基线已变化")
            if prior_pr is not None:
                result["pull_request"] = read_open_draft_pr(
                    prior_pr,
                    repository=repository,
                    head=published_branch,
                    base=binding["default_branch"],
                    base_commit=binding["base_commit"],
                    commit=commit,
                )
            else:
                if before_publish is not None:
                    before_publish()
                result["pull_request"] = ensure_draft_pr(
                    repository=repository,
                    head=branch,
                    base=binding["default_branch"],
                    base_commit=base,
                    commit=commit,
                    before_create=before_publish,
                )
        # The branch/objects and host logs survive worktree removal; keep a dirty tree for inspection.
        try:
            _git(root, "worktree", "remove", str(worktree))
            result.update(workspace_preserved=False)
        except (OSError, subprocess.SubprocessError):
            pass
        result.update(success=True, execution_state="completed", reconciliation_required=False)
        receipt = {"signature": signature, "binding": binding, "result": result}
        temporary = record / "receipt.tmp"
        temporary.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
        temporary.replace(record / "receipt.json")
        return result
    except (*_ERRORS, KeyError, IndexError, TypeError) as exc:
        message = str(exc) if type(exc) is ValueError else f"工程步骤失败（{stage}）"
        return {
            **result,
            "success": False,
            "error_code": f"engineering_{stage}_failed",
            "message": message,
            "retryable": False,
        }


def verify_engineering(
    *,
    workspace_id: str,
    request_id: str,
    result: dict,
    publish: bool,
    operation: str = "change",
    open_pr: bool = False,
    patch: str | None = None,
    ticket_id: int | None = None,
    revision: dict | None = None,
    historical: bool = False,
) -> bool:
    """Read the host-owned validation logs, local object/ref and optional remote ref again."""
    try:
        binding = engineering_workspace_binding(workspace_id)
        branch, record, _ = _paths(binding, request_id)
        root = Path(binding["root"])
        receipt = json.loads((record / "receipt.json").read_text(encoding="utf-8"))
        stored = receipt["result"]
        if (
            result != stored
            or result["workspace_id"] != workspace_id
            or result["request_id"] != request_id
            or result["open_pr"] is not open_pr
            or result["operation"] != operation
            or result.get("patch_sha256") != (_digest(patch) if patch is not None else None)
            or result["success"] is not True
            or result.get("ticket_id") != ticket_id
            or result.get("revision") != revision
            or result["branch"] != branch
            or result["published"] is not publish
            or not result["verification"]
        ):
            return False
        commit = _git(root, "rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}")
        if (
            commit != result["commit"]
            or _git(root, "rev-parse", f"{commit}^{{tree}}") != result["tree"]
            or (commit if operation == "verify" else _git(root, "rev-parse", f"{commit}^"))
            != result["base_commit"]
            or _changed(root, result["base_commit"], commit) != result["changed_files"]
        ):
            return False
        for index, check in enumerate(result["verification"]):
            if (
                check["exit_code"] != 0
                or (check["command"] == _CARGO_TEST and not _rust_passed(record / f"check-{index}.log"))
                or _log_digest(record / f"check-{index}.log") != check["log_sha256"]
            ):
                return False
        if publish:
            # The Push URL can differ from origin's fetch URL.
            origin = _git(root, "remote", "get-url", "--push", "origin")
            if _digest(origin) != receipt["binding"]["origin_sha256"]:
                return False
            published_branch = result.get("published_branch", branch)
            if revision is not None and (
                result["pull_request"]["head"] != published_branch
                or result.get("prior_request_id") is None
                or result["base_commit"] != revision["expected_head_sha"]
                or result["pull_request"]["number"] != revision["expected_pr_number"]
            ):
                return False
            # Historical evidence is accepted only by the SQL successor verifier,
            # which must separately verify the exact current PR and its receipt chain.
            if historical:
                return bool(ticket_id and open_pr and result.get("pull_request"))
            remote = _git(
                root, "ls-remote", "--refs", "--", origin, f"refs/heads/{published_branch}"
            )
            if remote and remote != f"{commit}\trefs/heads/{published_branch}":
                return False
            if open_pr:
                return verify_pr(
                    result["pull_request"],
                    repository=github_repository(origin),
                    head=published_branch,
                    base=receipt["binding"]["default_branch"],
                    commit=commit,
                    require_merged=not remote,
                )
            return bool(remote)
        return True
    except (*_ERRORS, KeyError, IndexError, TypeError):
        return False
