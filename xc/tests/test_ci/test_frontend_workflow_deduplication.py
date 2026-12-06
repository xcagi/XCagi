"""Check the active web builds and the retained frontend gate implementations."""

import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "xc/.github/workflows/ci-cd.yml"
HYGIENE = ROOT / "xc/scripts/ci/check_repo_hygiene.sh"


@pytest.fixture
def pipeline():
    return yaml.safe_load(SOURCE.read_text())["jobs"]


def test_product_entry_gate_runs_the_registered_suites_once():
    frontend = ROOT / "xc/frontend"
    scripts = json.loads((frontend / "package.json").read_text())["scripts"]
    admin_check, vitest = scripts["test:product-entries"].split(" && ")
    assert shlex.split(admin_check) == [
        "node",
        "--test",
        "../admin-console/tests/vite-config.test.mjs",
    ]
    command = shlex.split(vitest)
    assert command[:3] == ["npm", "test", "--"]
    suites = command[3:]
    assert len(suites) == len(set(suites))
    assert all((frontend / suite).is_file() for suite in suites)
    assert {
        "tests/productEntrypoints.test.ts",
        "tests/siteMarketNavigation.test.ts",
        "tests/downloadPage.test.ts",
        "src/components/Sidebar.test.ts",
        "src/components/DutyRunPanel.admin-console.test.ts",
        "src/components/chat/EnterpriseIntelligencePicker.test.ts",
        "src/views/ChatTaskNavigation.mod.test.ts",
    } <= set(suites)


@pytest.mark.parametrize("failing_script", ["", "test:product-entries", "tokens:check", "build:strict"])
def test_root_web_builds_run_product_scripts_and_propagate_failure(tmp_path, failing_script):
    workflow = yaml.safe_load((ROOT / ".github/workflows/engineering-checks.yml").read_text())
    job = workflow["jobs"]["web-builds"]
    assert not job.get("if") and not job.get("continue-on-error")
    steps = [step for step in job["steps"] if "run" in step]
    expected = [
        ("xc/frontend", "ci"),
        ("xc/frontend", "test:product-entries"),
        ("xc/admin-console", "build"),
        ("xc/frontend", "tokens:check"),
        ("xc/frontend", "build:strict"),
        ("xc/sunbird-console", "build"),
    ]
    setup = next(
        step for step in job["steps"] if step.get("uses", "").startswith("actions/setup-node@")
    )
    assert setup["with"]["cache-dependency-path"] == "xc/frontend/package-lock.json"
    assert (ROOT / setup["with"]["cache-dependency-path"]).is_file()
    calls = tmp_path / "calls"
    npm = tmp_path / "npm"
    npm.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = run ]; then shift; fi\n'
        'echo "$PWD $1" >> "$CALLS"\n'
        'test "$1" != "$FAIL_SCRIPT"\n'
    )
    npm.chmod(0o755)
    for step in steps:
        assert not step.get("if") and not step.get("continue-on-error")
        result = subprocess.run(
            ["bash", "-e", "-c", step["run"]],
            cwd=ROOT / step["working-directory"],
            env={
                **os.environ,
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
                "CALLS": str(calls),
                "FAIL_SCRIPT": failing_script,
            },
            capture_output=True,
        )
        if result.returncode:
            break
    got = []
    for line in calls.read_text().splitlines():
        folder, script = line.rsplit(" ", 1)
        got.append((str(Path(folder).relative_to(ROOT)), script))
    if failing_script:
        assert result.returncode != 0
        expected = expected[: expected.index(("xc/frontend", failing_script)) + 1]
    else:
        assert result.returncode == 0
    assert got == expected
    for folder, script in got:
        if script != "ci":
            assert script in json.loads((ROOT / folder / "package.json").read_text())["scripts"]


@pytest.mark.parametrize("name", ["vitest", "frontend-smoke"])
@pytest.mark.parametrize("result", ["success", "failure", "cancelled", "skipped", "", "unknown"])
def test_compatibility_contexts_follow_the_verified_gate(pipeline, name, result):
    job = pipeline[name]
    assert job["needs"] == "frontend-test"
    # Still run on upstream failure; a cancelled superseded workflow must release its slot.
    assert job["if"] == "${{ !cancelled() }}"
    assert job.get("name", name) == (
        "Vitest (173 文件 · jsdom)" if name == "vitest" else "frontend-smoke"
    )
    assert not job.get("continue-on-error", False)
    step = job["steps"][0]
    assert step["working-directory"] == "."
    assert step["env"]["FRONTEND_RESULT"] == "${{ needs.frontend-test.result }}"
    outcome = subprocess.run(
        ["bash", "-c", step["run"]],
        env={**os.environ, "FRONTEND_RESULT": result},
        capture_output=True,
    )
    assert (outcome.returncode == 0) == (result == "success")
    assert not any("npm" in item.get("run", "") for item in job["steps"])


def test_shared_quality_and_reports_preserve_unique_standalone_guards(pipeline):
    quality = pipeline["frontend-quality"]["steps"]
    assert any(step.get("run") == 'npx eslint src/ "tests/**/*.test.{js,ts}"' for step in quality)
    assert any(
        "count_frontend_coverage_stubs.py --check" in step.get("run", "") for step in quality
    )
    reports = [
        step
        for step in pipeline["frontend-test"]["steps"]
        if step.get("uses", "").startswith("actions/upload-artifact@")
    ]
    junit = next(
        step for step in reports if step["with"]["name"] == "vitest-junit-${{ github.run_id }}"
    )
    assert junit["if"].startswith("always()")
    assert junit["with"]["path"] == "xc/frontend/test-results/junit.xml"
    shard_upload = pipeline["frontend-test-shard"]["steps"][-1]
    assert shard_upload["if"] == "always()"
    assert shard_upload["with"]["path"] == "xc/frontend/shard-evidence/"


def test_suite_and_mock_run_once_while_real_e2e_and_hygiene_remain(pipeline):
    assert not (ROOT / ".github/workflows/frontend-unit.yml").exists()
    smoke = yaml.safe_load((ROOT / "xc/.github/workflows/test.yml").read_text())["jobs"]
    assert "frontend-smoke" not in smoke
    assert "repo-hygiene" not in smoke
    smoke_steps = smoke["backend-smoke"]["steps"]
    assert (
        len([step for step in smoke_steps if step.get("uses", "").startswith("actions/checkout@")])
        == 1
    )
    hygiene_step = next(step for step in smoke_steps if "run" in step)
    assert hygiene_step["run"] == "bash scripts/ci/check_repo_hygiene.sh"
    assert smoke_steps[1] is hygiene_step
    assert "if" not in hygiene_step and not hygiene_step.get("continue-on-error", False)
    assert pipeline["frontend-smoke"]["steps"][-1]["run"] == hygiene_step["run"]
    owner = [
        step for step in pipeline["frontend-e2e"]["steps"] if "test:e2e:p0" in step.get("run", "")
    ]
    assert len(owner) == 1 and owner[0]["env"]["E2E_VITE_MOCK_API"] == "1"
    assert "npm run build:strict" in (ROOT / "xc/scripts/dev/e2e-full.sh").read_text()


@pytest.mark.parametrize(
    "filename",
    [
        "app/.env",
        "app/secret.yaml",
        "frontend/node_modules/pkg/index.js",
        "app/vector_data/cache.sqlite",
    ],
)
def test_shared_hygiene_still_rejects_tracked_private_or_generated_files(tmp_path, filename):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    path = tmp_path / filename
    path.parent.mkdir(parents=True)
    path.write_text("test fixture")
    subprocess.run(["git", "add", "--", filename], cwd=tmp_path, check=True)
    result = subprocess.run(["bash", str(HYGIENE)], cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode == 1
    assert f"Tracked path that must stay out of Git: {filename}" in result.stderr.splitlines()


def test_shared_hygiene_accepts_example_config_but_not_unknown_git_state(tmp_path):
    unknown = subprocess.run(["bash", str(HYGIENE)], cwd=tmp_path, capture_output=True)
    assert unknown.returncode != 0
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for filename in (
        ".env.example",
        "frontend/.env.example",
        "app/main.py",
    ):
        path = tmp_path / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("test fixture")
        subprocess.run(["git", "add", "--", filename], cwd=tmp_path, check=True)
    assert subprocess.run(["bash", str(HYGIENE)], cwd=tmp_path, capture_output=True).returncode == 0
