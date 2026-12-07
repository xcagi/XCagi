"""Execute the required aggregate gates against success, skip, and failure states."""

import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


CI_SOURCE = ROOT / "xc/.github/workflows/ci-cd.yml"


def test_root_runtime_checks_run_the_host_archive_and_postgres_suites():
    root = yaml.safe_load((ROOT / ".github/workflows/engineering-checks.yml").read_text())
    job = root["jobs"]["runtime-contracts"]
    assert not job.get("if") and not job.get("continue-on-error")
    directory = ROOT / job["defaults"]["run"]["working-directory"]
    assert directory == ROOT / "xc"
    steps = {step.get("name"): step for step in job["steps"]}
    archive = steps["Verify product employee archives"]
    assert not archive.get("if") and not archive.get("continue-on-error")
    assert archive["env"]["PYTHONPATH"] == "packages/xcagi_common"
    assert archive["run"] == "uv run --no-sync pytest -q packages/xcagi_common/tests"
    assert (directory / "packages/xcagi_common/tests").is_dir()
    postgres = steps["Verify PostgreSQL history and transactional recovery"]
    assert not postgres.get("if") and not postgres.get("continue-on-error")
    assert postgres["env"]["PGHOST"] == "127.0.0.1"
    assert postgres["env"]["PGPORT"] == "${{ job.services.postgres.ports[5432] }}"
    assert postgres["env"]["XCMAX_MIGRATION_TEST_ONLY"] == "1"
    commands = postgres["run"]
    assert commands.index("verify_pg_history_upgrade.py") < commands.index(
        "uv run --no-sync pytest"
    )
    assert "XCAGI_TEST_AGENT_POSTGRES_URL=" in commands
    assert 'XCAGI_TEST_POSTGRES_URL="$XCAGI_TEST_AGENT_POSTGRES_URL"' in commands
    selected = next(
        line for line in commands.splitlines() if line.startswith("uv run --no-sync pytest -q ")
    )
    targets = [directory / path for path in selected.split()[5:]]
    assert targets and all(path.exists() for path in targets)
    for required in (
        "tests/test_application/test_cross_module_execution_transactions.py",
        "tests/test_db/test_agent_schema_concurrency.py",
        "tests/test_db/test_finance_archive_postgres.py",
    ):
        test_file = directory / required
        assert test_file.is_file() and any(
            test_file == target or target in test_file.parents for target in targets
        )


def test_root_business_workflow_requires_the_original_junit(tmp_path):
    job = yaml.safe_load((ROOT / ".github/workflows/engineering-checks.yml").read_text())["jobs"][
        "runtime-contracts"
    ]
    step = next(
        step
        for step in job["steps"]
        if step.get("name") == "Run business scenarios and verify receipts"
    )
    assert not step.get("if") and not step.get("continue-on-error")
    commands = step["run"].splitlines()
    collect = next(
        line for line in commands if "check_business_contract_evidence.py test-nodes" in line
    )
    execute = next(line for line in commands if "pytest" in line)
    verify = next(
        line for line in commands if "check_business_contract_evidence.py ci-gate" in line
    )
    assert commands.index(collect) < commands.index(execute) < commands.index(verify)
    assert '"@$RUNNER_TEMP/business-nodes"' in execute
    assert '--junitxml="$RUNNER_TEMP/business-evidence/full.xml"' in execute
    assert '--source-sha "$GITHUB_SHA"' in verify and '--run-id "$GITHUB_RUN_ID"' in verify
    assert '--run-attempt "$GITHUB_RUN_ATTEMPT"' in verify
    prefix = "uv run --no-sync python "
    assert verify.startswith(prefix)
    result = subprocess.run(
        ["bash", "-e", "-c", shlex.quote(sys.executable) + " " + verify.removeprefix(prefix)],
        cwd=ROOT / job["defaults"]["run"]["working-directory"],
        env={
            **os.environ,
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_SHA": "a" * 40,
            "GITHUB_RUN_ID": "37",
            "GITHUB_RUN_ATTEMPT": "2",
        },
        text=True,
        capture_output=True,
    )
    assert result.returncode == 1 and "no junit evidence" in result.stderr
    assert not (tmp_path / "business-evidence/scenarios.json").exists()


@pytest.fixture(scope="module", params=["backend-test", "frontend-test"])
def gate(request):
    jobs = yaml.safe_load(CI_SOURCE.read_text())["jobs"]
    job = jobs[request.param]
    assert job["if"] == "always()"
    return job["steps"][0]["run"]


def run_gate(gate, **changes):
    env = {
        **os.environ,
        "GUARD": "success",
        "SSOT": "success",
        "VALID": "true",
        "SOURCE_SHA": "a" * 40,
        "EXPECTED_SOURCE_SHA": "a" * 40,
        "QUALITY": "success",
        "SHARDS": "success",
        "AGENT_TRANSACTIONS": "success",
        "SHOULD_RUN": "true",
        "SKIP": "false",
        **changes,
    }
    return subprocess.run(["bash", "-c", gate], env=env, capture_output=True).returncode


def test_gate_accepts_complete_execution_or_explicit_irrelevance(gate):
    assert run_gate(gate) == 0
    assert run_gate(gate, SHOULD_RUN="false", SKIP="true", SHARDS="skipped") == 0


@pytest.mark.parametrize("state", ["success", "failure", "cancelled", "skipped", "", "unknown"])
@pytest.mark.parametrize("irrelevant", [False, True])
def test_backend_gate_requires_joint_transaction_evidence(state, irrelevant):
    jobs = yaml.safe_load(CI_SOURCE.read_text())["jobs"]
    job = jobs["backend-test"]
    assert "agent-postgres-transactions" in job["needs"]
    prerequisite = job["steps"][0]
    assert (
        prerequisite["env"]["AGENT_TRANSACTIONS"]
        == "${{ needs.agent-postgres-transactions.result }}"
    )
    changes = {"AGENT_TRANSACTIONS": state}
    if irrelevant:
        changes.update(SHOULD_RUN="false", SKIP="true", SHARDS="skipped")
    assert (run_gate(prerequisite["run"], **changes) == 0) == (state == "success")


def test_transaction_suite_paths_exist_in_the_tested_tree():
    jobs = yaml.safe_load(CI_SOURCE.read_text())["jobs"]
    commands = "\n".join(
        step.get("run", "") for step in jobs["agent-postgres-transactions"]["steps"]
    )
    paths = set(re.findall(r"(?<![\w/])(tests/[A-Za-z0-9_./-]+\.py)", commands))
    assert paths
    assert {
        "tests/test_application/test_agent_state_snapshot.py",
        "tests/test_application/test_xiaox_lifecycle.py",
        "tests/test_application/test_xiaox_hierarchy_binding.py",
    } <= paths, "the original SQL recovery and hierarchy contracts must execute on PostgreSQL"
    assert not [name for name in sorted(paths) if not (ROOT / "xc" / name).is_file()]


def test_original_controls_are_blocking_and_share_the_candidate_identity():
    jobs = yaml.safe_load(CI_SOURCE.read_text())["jobs"]
    shard = jobs["backend-test-shard"]
    execution = next(
        step for step in shard["steps"] if "trusted_backend_controls.py run" in step.get("run", "")
    )
    command = execution["run"]
    assert command.index("trusted_backend_controls.py run") < command.index(
        "backend_shards.py seal"
    )
    assert not execution.get("continue-on-error", False)
    assert "trusted_backend_controls.py run shard-evidence\n" in command
    aggregate = "\n".join(step.get("run", "") for step in jobs["backend-test"]["steps"])
    assert "backend_shards.py verify shards" in aggregate
    postgres = jobs["agent-postgres-transactions"]
    assert postgres["needs"] == ["guard-temp-scripts"]
    assert not postgres.get("continue-on-error", False)
    assert postgres["env"]["XCAGI_TEST_AGENT_POSTGRES_URL"].startswith("postgresql+")
    checkout = next(
        step for step in postgres["steps"] if step.get("uses", "").startswith("actions/checkout@")
    )
    assert checkout["with"]["fetch-depth"] == "${{ github.event_name == 'push' && '0' || '2' }}"
    scope = next(
        step
        for step in postgres["steps"]
        if step.get("uses", "").startswith("actions/download-artifact@")
    )
    assert scope["if"] == "env.CI_TEST_SCOPE != ''"
    assert scope["with"] == {"name": "ci-classification-${{ github.run_attempt }}", "path": "xc"}
    control = next(
        step
        for step in postgres["steps"]
        if "trusted_backend_controls.py postgresql" in step.get("run", "")
    )
    assert control["if"] == "env.CI_TEST_SCOPE != ''"
    assert (
        control["env"]["BACKEND_SOURCE_SHA"] == "${{ needs.guard-temp-scripts.outputs.source_sha }}"
    )
    assert control["working-directory"] == "xc"
    assert not control.get("continue-on-error", False)
    assert control["run"].endswith(
        "trusted_backend_controls.py postgresql postgres-control-evidence\n"
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"VALID": ""},
        {"VALID": "false"},
        {"SOURCE_SHA": "b" * 40},
        {"SOURCE_SHA": "", "EXPECTED_SOURCE_SHA": ""},
        {"QUALITY": "failure"},
        {"QUALITY": "cancelled"},
        {"QUALITY": "skipped"},
        {"SHARDS": "failure"},
        {"SHARDS": "cancelled"},
        {"SHARDS": "skipped"},
        {"SKIP": ""},
        {"SKIP": "unknown"},
        {"SKIP": "true"},
        {"SHOULD_RUN": "", "SKIP": "true", "SHARDS": "skipped"},
        {"SHOULD_RUN": "unknown", "SKIP": "true", "SHARDS": "skipped"},
        {"SHOULD_RUN": "true", "SKIP": "true", "SHARDS": "skipped"},
        {"SHOULD_RUN": "false", "SKIP": "false"},
        {"SKIP": "true", "SHARDS": "skipped", "QUALITY": "failure"},
    ],
)
def test_gate_rejects_incomplete_or_inconsistent_evidence(gate, changes):
    assert run_gate(gate, **changes) != 0


def test_parallel_work_keeps_cheap_guards_and_publish_dependencies():
    jobs = yaml.safe_load(CI_SOURCE.read_text())["jobs"]
    prerequisites = {"guard-temp-scripts"}
    for name in (
        "backend-quality",
        "backend-test-shard",
        "frontend-quality",
        "frontend-test-shard",
        "frontend-e2e",
        "pack-verify",
    ):
        assert set(jobs[name]["needs"]) == prerequisites
    assert set(jobs["container-scan"]["needs"]) == {"guard-temp-scripts", "pack-verify"}
    assert {
        "backend-test",
        "frontend-test",
        "frontend-e2e",
        "security-scan",
        "container-scan",
    } <= set(jobs["docker-build-fhd-api"]["needs"])
    for name in ("backend-test", "frontend-test"):
        assert {"guard-temp-scripts", "ssot-drift-gate"} <= set(jobs[name]["needs"])
        assert not jobs[name].get("continue-on-error", False)
        prerequisite = jobs[name]["steps"][0]
        assert prerequisite["env"]["GUARD"] == "${{ needs.guard-temp-scripts.result }}"
        assert prerequisite["env"]["SSOT"] == "${{ needs.ssot-drift-gate.result }}"
        assert prerequisite["working-directory"] == "."
        assert (
            prerequisite["env"]["EXPECTED_SOURCE_SHA"] == "${{ inputs.release_sha || github.sha }}"
        )


def test_pr_and_push_collection_and_aggregation_share_the_original_scope():
    workflow = yaml.safe_load(CI_SOURCE.read_text())
    assert "github.event_name == 'pull_request'" in workflow["env"]["CI_TEST_SCOPE"]
    assert "github.event_name == 'push'" in workflow["env"]["CI_TEST_SCOPE"]
    assert "startsWith(github.ref, 'refs/heads/')" in workflow["env"]["CI_TEST_SCOPE"]
    jobs = workflow["jobs"]
    guard_commands = "\n".join(step.get("run", "") for step in jobs["guard-temp-scripts"]["steps"])
    assert '--scope-report "$CI_TEST_SCOPE"' in guard_commands
    for job in ("backend-test-shard", "backend-test", "frontend-test-shard", "frontend-test"):
        steps = jobs[job]["steps"]
        checkout = next(
            step for step in steps if step.get("uses", "").startswith("actions/checkout@")
        )
        assert checkout["with"]["fetch-depth"] == "${{ github.event_name == 'push' && '0' || '2' }}"
        scope = next(
            step
            for step in steps
            if step.get("name") == "Download the original affected test scope"
        )
        assert scope["if"] == "env.CI_TEST_SCOPE != ''"
        assert scope["with"] == {
            "name": "ci-classification-${{ github.run_attempt }}",
            "path": "xc",
        }
    global_gate = next(
        step
        for step in jobs["frontend-test"]["steps"]
        if "coverage_ratchet.py" in step.get("run", "")
    )
    assert "env.CI_TEST_SCOPE == ''" in global_gate["if"]
    guard_checkout = next(
        step
        for step in jobs["guard-temp-scripts"]["steps"]
        if step.get("uses", "").startswith("actions/checkout@")
    )
    assert (
        guard_checkout["with"]["fetch-depth"] == "${{ github.event_name == 'push' && '0' || '2' }}"
    )


def test_standalone_mobile_workflow_runs_the_full_flutter_suite_and_preserves_candidates():
    path = ".github/workflows/fhd-ci-mobile-flutter.yml"
    body = (ROOT / path).read_text()
    workflow = yaml.load(body, Loader=yaml.BaseLoader)
    assert workflow["permissions"] == {"contents": "read"}
    for event in ("pull_request", "push"):
        assert {path, "xc/mobile-flutter-poc/**", "xc/VERSION.md"} <= set(
            workflow["on"][event]["paths"]
        )
    assert (
        workflow["concurrency"]["cancel-in-progress"]
        == "${{ github.event_name == 'pull_request' }}"
    )
    assert "secrets." not in body
    jobs = workflow["jobs"]
    for name, runner in (
        ("test-and-apk", "ubuntu-latest"),
        ("test-and-ios", "macos-26"),
        ("harmony-hap-candidate", "ubuntu-latest"),
    ):
        job = jobs[name]
        assert job["runs-on"] == runner
        assert job["defaults"]["run"]["working-directory"] == "xc/mobile-flutter-poc"
        checkout = next(
            step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@")
        )
        assert checkout["with"]["persist-credentials"] == "false"
        assert any(
            step.get("uses", "").startswith("actions/upload-artifact@") for step in job["steps"]
        )
    for name in ("test-and-apk", "test-and-ios"):
        commands = "\n".join(step.get("run", "") for step in jobs[name]["steps"])
        steps = {step.get("name"): step for step in jobs[name]["steps"]}
        assert steps["Flutter pub get"]["id"] == "dependencies"
        assert (
            "steps.dependencies.outcome == 'success'"
            in steps["Test the complete Flutter suite"]["if"]
        )
        assert "flutter test --no-pub --machine >" in commands
        assert "pr_test_scope.py" not in commands
        assert "flutter build " in commands
        assert "source-commit.txt" in commands and "SHA256SUMS" in commands
    assert any(step.get("run") == "flutter analyze" for step in jobs["test-and-apk"]["steps"])
    assert "apksigner" in body and ":app:signingReport" in body
    assert "flutter build ios --release --no-codesign" in body


@pytest.mark.parametrize("guard", ["GUARD", "SSOT"])
@pytest.mark.parametrize("state", ["failure", "cancelled", "skipped", "", "unknown"])
@pytest.mark.parametrize("irrelevant", [False, True])
def test_parallel_guard_must_pass_even_when_suite_is_irrelevant(gate, guard, state, irrelevant):
    changes = {guard: state}
    if irrelevant:
        changes.update(SHOULD_RUN="false", SKIP="true", SHARDS="skipped")
    assert run_gate(gate, **changes) != 0

@pytest.mark.parametrize(
    "count, rows, config, expected",
    [
        ("1", ["Signer #1 certificate SHA-256 digest: {digest}"], "debug", True),
        ("1", ["V2 Signer: certificate SHA-256 digest: {digest}"], "debug", True),
        (
            "1",
            [
                "V2 Signer: certificate SHA-256 digest: {digest}",
                "V3.1 Signer: certificate SHA-256 digest: {digest}",
            ],
            "debug",
            True,
        ),
        ("1", ["V2 Signer: certificate SHA-256 digest: {other}"], "debug", False),
        ("2", ["V2 Signer: certificate SHA-256 digest: {digest}"], "debug", False),
        ("", ["V2 Signer: certificate SHA-256 digest: {digest}"], "debug", False),
        ("1", [], "debug", False),
        ("1", ["V2 Signer: public key SHA-256 digest: {digest}"], "debug", False),
        (
            "1",
            [
                "V2 Signer: certificate SHA-256 digest: {digest}",
                "V3 Signer: certificate SHA-256 digest: {other}",
            ],
            "debug",
            False,
        ),
        (
            "1",
            [
                "Signer #1 certificate SHA-256 digest: {digest}",
                "Signer #2 certificate SHA-256 digest: {digest}",
            ],
            "debug",
            False,
        ),
        (
            "1",
            [
                "V2 Signer: certificate SHA-256 digest: {digest}",
                "V3 Signer: certificate SHA-256 digest: malformed",
            ],
            "debug",
            False,
        ),
        ("1", ["V2 Signer: certificate SHA-256 digest: {digest}"], "release", False),
    ],
)
def test_android_candidate_signer_requires_matching_debug_certificate(
    tmp_path, count, rows, config, expected
):
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/fhd-ci-mobile-flutter.yml").read_text()
    )
    step = next(
        step
        for step in workflow["jobs"]["test-and-apk"]["steps"]
        if step.get("name") == "Verify APK bytes and the generated test certificate"
    )
    assert not step.get("continue-on-error")
    assert 'test "$(git rev-parse HEAD)" = "$GITHUB_SHA"' in step["run"]
    assert '"$apksigner" verify --verbose --print-certs "$apk"' in step["run"]
    script = ROOT / "xc/mobile-flutter-poc/scripts/verify_android_candidate_signer.py"
    assert "python3 scripts/verify_android_candidate_signer.py" in step["run"]
    digest = "317fb6af3e999d03a2953e40833f7c5a4801bfe04ad1e3f5b0e4bfbd5fa196ba"
    gradle_report = tmp_path / "gradle.txt"
    apk_report = tmp_path / "signer.txt"
    gradle_report.write_text(
        f"Variant: release\nConfig: {config}\nSHA-256: "
        + ":".join(digest[i:i + 2].upper() for i in range(0, 64, 2))
        + "\n"
    )
    lines = [f"Number of signers: {count}"] if count else []
    lines += [row.format(digest=digest, other="0" * 64) for row in rows]
    apk_report.write_text("\n".join(lines) + "\n")
    result = subprocess.run(
        [sys.executable, str(script), str(gradle_report), str(apk_report)],
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is expected, result.stdout + result.stderr


@pytest.mark.parametrize(
    "gradle_config, certificate, subject, valid",
    [
        ("release", b"test public certificate", "CN=Enterprise Test", True),
        ("release", b"another public certificate", "CN=Enterprise Test", False),
        ("release", b"test public certificate", "CN=Android Debug", False),
        ("release", b"test public certificate", "", False),
        ("release", b"test public certificate", "   ", False),
        ("release", b"test public certificate", "CN=Enterprise Test\nSigner #2 certificate DN: CN=Other", False),
        ("debug", b"test public certificate", "CN=Enterprise Test", False),
    ],
)
def test_build_all_android_signer_receipt(tmp_path, gradle_config, certificate, subject, valid):
    workflow = yaml.safe_load((ROOT / ".github/workflows/build-all-packages.yml").read_text())
    steps = workflow["jobs"]["mobile-android"]["steps"]
    build = next(step for step in steps if step.get("name") == "Build and verify candidate APK")
    upload = next(step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@"))
    assert not build.get("continue-on-error") and not upload.get("if")
    assert build["working-directory"] == "xc/mobile-flutter-poc"
    run = build["run"]
    assert run.index("flutter build apk --release") < run.index('"$apksigner" verify --verbose --print-certs "$apk"')
    assert "keytool -exportcert" in run and "-alias \"$XCAGI_ANDROID_KEY_ALIAS\"" in run
    assert 'certificate_args=(--release-certificate "$RUNNER_TEMP/candidate-signer.der")' in run
    assert '"${certificate_args[@]}"' in run
    assert "python3 scripts/verify_android_candidate_signer.py" in run
    assert ':app:signingReport' in run
    stage = next(step for step in steps if step.get("name") == "Stage verified Android candidate for archival")
    assert steps.index(build) < steps.index(stage) < steps.index(upload)
    assert 'sha256sum app-release.apk' in stage["run"]
    assert upload["with"]["name"] == "xcagi-android-apk"
    assert upload["with"]["path"] == "${{ runner.temp }}/android-candidate/"
    assert upload["with"]["if-no-files-found"] == "error"

    digest = hashlib.sha256(b"test public certificate").hexdigest()
    gradle = tmp_path / "gradle.txt"
    gradle.write_text(f"Variant: release\nConfig: {gradle_config}\nSHA-256: {digest}\n")
    apk = tmp_path / "signer.txt"
    apk.write_text(
        f"Number of signers: 1\nSigner #1 certificate SHA-256 digest: {digest}\n"
        + (f"Signer #1 certificate DN: {subject}\n" if subject else "")
    )
    cert = tmp_path / "alias.der"
    cert.write_bytes(certificate)
    script = ROOT / "xc/mobile-flutter-poc/scripts/verify_android_candidate_signer.py"
    result = subprocess.run(
        [sys.executable, str(script), str(gradle), str(apk), "--release-certificate", str(cert)],
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is valid, result.stderr
    if valid:
        assert json.loads(result.stdout) == {"signing": "release-signed", "signer_sha256": digest}


def test_root_mod_host_regressions_do_not_depend_on_external_checkout():
    root = yaml.safe_load((ROOT / ".github/workflows/engineering-checks.yml").read_text())
    job = root["jobs"]["mod-ecosystem"]
    assert not job.get("if") and not job.get("continue-on-error")
    steps = job["steps"]
    named = {step.get("name"): index for index, step in enumerate(steps) if step.get("name")}
    checkout = named["Verify the pinned local store contract"]
    assert steps[checkout]["run"] == (
        'python scripts/dev/modstore_contract.py --verify-repo "$GITHUB_WORKSPACE"'
    )
    assert not any(step.get("with", {}).get("repository") for step in steps)
    assert "sibling-xcmax" not in str(steps)
    host = named["Verify host Mod lifecycle without external contracts"]
    dashboard = named["Verify the published dashboard HTML and script"]
    install = named["Install the locked employee frontend compiler"]
    for name in (
        "Verify worksheet selection and submission receipts",
        "Verify LAN branding and registered duty roster labels",
        "Verify Mod store and rollback controls",
    ):
        index = named[name]
        assert install < index < checkout, name
        assert steps[index]["working-directory"] == "xc/frontend"
        assert not steps[index].get("if") and not steps[index].get("continue-on-error")
    assert install < host < dashboard < checkout
    assert not steps[host].get("if") and not steps[host].get("continue-on-error")
    assert not steps[dashboard].get("if") and not steps[dashboard].get("continue-on-error")
    assert not steps[checkout].get("if") and not steps[checkout].get("continue-on-error")
    assert not steps[host].get("env", {}).get("XCAGI_MODSTORE_CONTRACT_ROOT")
    host_targets = (
        "tests/release_gate/test_wave2_scaffold.py",
        "tests/test_dev/test_build_mod.py",
        "tests/test_infrastructure/test_mod_install_receipts.py",
        "tests/test_infrastructure/test_template_store_impl.py::TestSaveTemplateFile",
        "tests/test_infrastructure/test_mod_runtime_lifecycle.py",
        "tests/test_infrastructure/test_mod_bundle_lifecycle.py",
        "tests/test_deep_mods/test_mod_http_uninstall.py",
        "tests/test_deep_mods/test_mod_rollback.py",
        "tests/test_deep_mods/test_mod_uninstall_authorization.py",
        "tests/test_application/test_mod_update_discovery.py",
        "tests/test_application/test_mod_delivery_receipt_outbox.py",
        "tests/test_application/test_private_mod_delivery_artifacts_branch_cov.py",
    )
    external_targets = (
        "tests/test_application/test_mod_store_sibling_contract.py",
        "tests/test_application/test_market_wallet_cross_process_eval.py",
        "tests/domain/test_autonomy_guard.py::test_required_autonomous_actions_have_executable_activation_evidence",
        "tests/test_deep_mods/test_private_employee_delivery.py",
    )
    external = named["Verify signed Mod lifecycle and store receipts"]
    for target in host_targets:
        assert target in steps[host]["run"].split()
        assert target not in steps[external]["run"].split()
    for target in external_targets:
        assert target in steps[external]["run"].split()
        assert target not in steps[host]["run"].split()
    assert any(
        step.get("with", {}).get("name") == "host-mod-ecosystem-junit"
        and host < index < checkout and step.get("if") == "always()"
        for index, step in enumerate(steps)
    )
    assert checkout < external
    assert not steps[external].get("if") and not steps[external].get("continue-on-error")
    assert steps[external]["env"]["XCAGI_MODSTORE_CONTRACT_ROOT"] == (
        "${{ github.workspace }}/成都修茈科技有限公司/MODstore_deploy"
    )
    employee_job = root["jobs"]["workflow-employee-contracts"]
    assert not employee_job.get("if") and not employee_job.get("continue-on-error")
    assert not employee_job.get("needs")
    employee_steps = employee_job["steps"]
    employee_checkouts = [
        step for step in employee_steps if step.get("uses", "").startswith("actions/checkout@")
    ]
    assert len(employee_checkouts) == 1
    assert not employee_checkouts[0].get("with", {}).get("repository")
    assert not employee_checkouts[0].get("with", {}).get("ref")
    target = "tests/test_workflow_employee_blueprint_log_redaction.py"
    matches = [step for step in employee_steps if target in step.get("run", "").split()]
    assert len(matches) == 1
    verify = matches[0]
    signed = "tests/test_dev/test_signed_mod_build.py::test_workflow_employee_signed_install_and_dispatch"
    assert signed in verify["run"].split()
    assert not verify.get("if") and not verify.get("continue-on-error")
    assert verify["env"]["XCAGI_WORKFLOW_EMPLOYEE_MODS_ROOT"] == (
        "${{ github.workspace }}/xc/mods/employees"
    )
    assert all(target not in step.get("run", "").split() for step in steps)
    assert any(
        step.get("with", {}).get("name") == "workflow-employee-blueprints-junit"
        and step.get("with", {}).get("if-no-files-found") == "error"
        and step.get("if") == "always()"
        for step in employee_steps
    )
    runtime = root["jobs"]["runtime-contracts"]["steps"]
    for target in (
        "tests/test_ci/test_security_daily_evidence.py",
        "tests/test_application/test_xiaox_knowledge_authority.py",
    ):
        matches = [step for step in runtime if target in step.get("run", "")]
        assert len(matches) == 1 and not matches[0].get("continue-on-error")
        assert not matches[0].get("if")


def test_pinned_local_store_contract_rejects_missing_drift_and_extra_files(tmp_path, monkeypatch):
    from scripts.dev import modstore_contract as contract

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q")
    git("-c", "user.name=Contract test", "-c", "user.email=test@example.invalid",
        "commit", "--allow-empty", "-qm", "empty")
    with pytest.raises(ValueError, match="Missing or mismatched approved MODstore contract"):
        contract.verify_pinned_repo_contract(tmp_path)

    for name in contract.PINNED_STORE_TREES:
        directory = tmp_path / contract.STORE_RELATIVE_ROOT / name
        directory.mkdir(parents=True)
        (directory / "fixture.py").write_text("test_fixture = True\n", encoding="utf-8")
    git("add", "-f", ".")
    git("-c", "user.name=Contract test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "fixture contract")
    # Fixture identity is deliberately not the production pin.
    with pytest.raises(ValueError, match="Missing or mismatched approved MODstore contract"):
        contract.verify_pinned_repo_contract(tmp_path)
    expected = {
        name: git("rev-parse", f"HEAD:{(contract.STORE_RELATIVE_ROOT / name).as_posix()}")
        for name in contract.PINNED_STORE_TREES
    }
    monkeypatch.setattr(contract, "PINNED_STORE_TREES", expected)
    contract.verify_pinned_repo_contract(tmp_path)
    directory = tmp_path / contract.STORE_RELATIVE_ROOT / "modstore_server"
    fixture = directory / "fixture.py"
    fixture.write_text("test_fixture = False\n", encoding="utf-8")
    with pytest.raises(ValueError, match="working tree is not pristine"):
        contract.verify_pinned_repo_contract(tmp_path)
    git("checkout", "--", str(fixture.relative_to(tmp_path)))
    (directory / "untracked.py").write_text("unexpected = True\n", encoding="utf-8")
    with pytest.raises(ValueError, match="working tree is not pristine"):
        contract.verify_pinned_repo_contract(tmp_path)


@pytest.mark.parametrize(
    ("private", "signing", "include_apk"),
    [("false", "release-signed", False), ("true", "release-signed", True),
     ("false", "debug-signed", True), ("true", "debug-signed", True),
     ("", "release-signed", False), ("false", "unrecognized", False)],
)
def test_candidate_apk_archive_keeps_only_authorized_bytes(tmp_path, private, signing, include_apk):
    steps = yaml.safe_load((ROOT / ".github/workflows/build-all-packages.yml").read_text())["jobs"]["mobile-android"]["steps"]
    stage = next(step for step in steps if step.get("name") == "Stage verified Android candidate for archival")
    assert stage["env"]["PRIVATE_REPOSITORY"] == "${{ github.event.repository.private }}"
    uploads = [step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")]
    assert len(uploads) == 1 and steps.index(stage) < steps.index(uploads[0])
    assert uploads[0]["with"]["path"] == "${{ runner.temp }}/android-candidate/"
    assert not stage.get("continue-on-error") and not uploads[0].get("if")
    source = tmp_path / "build/app/outputs/flutter-apk/app-release.apk"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"selected candidate bytes")
    receipt = {"signing": signing, "signer_sha256": "b" * 64}
    (tmp_path / "android-candidate-signing.json").write_text(json.dumps(receipt))
    result = subprocess.run(
        ["bash", "-c", stage["run"]], cwd=tmp_path, capture_output=True, text=True,
        env={**os.environ, "PRIVATE_REPOSITORY": private, "RUNNER_TEMP": str(tmp_path),
             "PRODUCT_VERSION": "1.0.0.8", "GITHUB_SHA": "a" * 40,
             "GITHUB_RUN_ID": "123456", "GITHUB_RUN_ATTEMPT": "2"},
    )
    output = tmp_path / "android-candidate"
    if signing == "unrecognized":
        assert result.returncode != 0 and not (output / "app-release.apk").exists()
        return
    assert result.returncode == 0, result.stderr
    allowed = {"SHA256SUMS", "signing.json", "source-commit.txt", "build-info.txt"}
    if include_apk:
        allowed.add("app-release.apk")
        assert (output / "app-release.apk").read_bytes() == source.read_bytes()
    assert {p.name for p in output.iterdir()} == allowed
    assert (output / "SHA256SUMS").read_text() == f"{hashlib.sha256(source.read_bytes()).hexdigest()}  app-release.apk\n"
    assert json.loads((output / "signing.json").read_text()) == receipt
    assert (output / "source-commit.txt").read_text() == "a" * 40 + "\n"
    assert (output / "build-info.txt").read_text() == "version=1.0.0.8\nrun_id=123456\nrun_attempt=2\n"


@pytest.mark.parametrize("variant", ["valid", "wrong_product", "wrong_code", "wrong_package", "wrong_hash", "wrong_receipt"])
@pytest.mark.parametrize(("private", "signing"), [
    ("false", "release-signed"), ("true", "release-signed"), ("false", "debug-signed"),
])
def test_archived_android_identity_comes_from_the_original_apk(tmp_path, variant, private, signing):
    job = yaml.safe_load((ROOT / ".github/workflows/build-all-packages.yml").read_text())["jobs"]["mobile-android"]
    steps = job["steps"]
    build = next(s for s in steps if s.get("id") == "assemble")
    stage = next(s for s in steps if s.get("name") == "Stage verified Android candidate for archival")
    verify = next(s for s in steps if s.get("name") == "Verify the archived APK package and version")
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert steps.index(build) < steps.index(stage) < steps.index(verify) < steps.index(upload)
    assert build["env"]["XCAGI_ANDROID_VERSION_NAME"] == verify["env"]["EXPECTED_VERSION_NAME"]
    assert verify["env"]["EXPECTED_VERSION_CODE"] == "${{ steps.assemble.outputs.version_code }}"
    assert "export XCAGI_ANDROID_VERSION_CODE" in build["run"]
    assert not verify.get("continue-on-error") and not upload.get("if")

    apk = tmp_path / "build/app/outputs/flutter-apk/app-release.apk"
    apk.parent.mkdir(parents=True)
    apk.write_bytes(b"frozen apk fixture")
    output = tmp_path / "android-candidate"
    (tmp_path / "android-candidate-signing.json").write_text(json.dumps({"signing": signing}))
    stage_env = {**os.environ, "RUNNER_TEMP": str(tmp_path), "PRIVATE_REPOSITORY": private,
                 "PRODUCT_VERSION": "1.0.0.9", "GITHUB_SHA": "a" * 40,
                 "GITHUB_RUN_ID": "123456", "GITHUB_RUN_ATTEMPT": "1"}
    subprocess.run(["bash", "-c", stage["run"]], cwd=tmp_path, env=stage_env, check=True)
    if variant == "wrong_hash":
        apk.write_bytes(b"different apk")
    if variant == "wrong_receipt":
        (output / "build-info.txt").write_text("version=1.0.0.8\n")
    old = (output / "build-info.txt").read_text()
    app_id = "com.xiuci.xcagi.mobile.enterprise" if variant != "wrong_package" else "other.application"
    version = "1.0.0.8" if variant == "wrong_product" else "1.0.0.9"
    code = "1235" if variant == "wrong_code" else "1234"
    aapt = tmp_path / "build-tools/35.0.0/aapt"
    aapt.parent.mkdir(parents=True)
    aapt.write_text("#!/bin/sh\ncat <<'EOF'\n"
                    f"package: name='{app_id}' versionCode='{code}' versionName='{version}'\nEOF\n")
    aapt.chmod(0o755)
    result = subprocess.run(
        ["bash", "-c", verify["run"]], cwd=tmp_path, capture_output=True,
        env={**os.environ, "ANDROID_HOME": str(tmp_path), "RUNNER_TEMP": str(tmp_path),
             "EXPECTED_VERSION_NAME": "1.0.0.9", "EXPECTED_VERSION_CODE": "1234"},
    )
    assert (result.returncode == 0) == (variant == "valid")
    expected = old + ("application_id=com.xiuci.xcagi.mobile.enterprise\nversion_code=1234\n"
                      if variant == "valid" else "")
    assert (output / "build-info.txt").read_text() == expected
    if variant != "valid":
        return
    archive = tmp_path / "android.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        for path in output.iterdir():
            bundle.write(path, arcname=path.name)
    restored = tmp_path / "restored"
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(restored)
    apks = {"XCAGI-Android-1.0.0.9.apk"}
    if private == "true" or signing == "debug-signed":
        apks.add("app-release.apk")
    assert {path.name for path in restored.glob("*.apk")} == apks
    check = ["sha256sum", "--strict", "--check", "SHA256SUMS"]
    subprocess.run(check, cwd=restored, check=True)
    for name in apks:
        original = (restored / name).read_bytes()
        (restored / name).write_bytes(original + b"tamper")
        assert subprocess.run(check, cwd=restored).returncode != 0
        (restored / name).unlink()
        assert subprocess.run(check, cwd=restored).returncode != 0
        (restored / name).write_bytes(original)



@pytest.mark.parametrize("arch", ["arm64", "x64"])
@pytest.mark.parametrize("missing", ["", "dmg", "zip"])
def test_finalized_mac_candidate_archive_uses_exact_source_files(tmp_path, arch, missing):
    steps = yaml.safe_load((ROOT / ".github/workflows/build-all-packages.yml").read_text())["jobs"][f"desktop-macos-{arch}"]["steps"]
    build = next(step for step in steps if step.get("name") == "Build signed macOS installer")
    verify = next(
        step for step in steps if "scripts/package/verify-macos-release-dmg.sh" in step.get("run", "")
    )
    stage = next(step for step in steps if step.get("name") == "Record the finalized macOS candidate")
    assert 'bash scripts/package/build-installer.sh "${{ needs.candidate-version.outputs.version }}" enterprise' in build["run"]
    assert f'dmg="release/xcagi-v${{v}}/enterprise/XCAGI-Enterprise-${{v}}-mac-{arch}.dmg"' in verify["run"]
    check = 'bash scripts/package/verify-macos-release-dmg.sh "$dmg" "$v" "$GITHUB_SHA" "${CSC_NAME:?Imported Developer ID required}"'
    assert verify["run"].index(check) < verify["run"].index('node scripts/package/refresh-macos-dmg-blockmap.cjs "$dmg"')
    assert stage["env"]["CANDIDATE_ARCH"] == arch
    assert stage["env"]["PRODUCT_VERSION"] == "${{ needs.candidate-version.outputs.version }}"
    uploads = [step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")]
    assert len(uploads) == 2
    published, originals = uploads
    sequence = (build, verify, stage, published, originals)
    positions = [steps.index(step) for step in sequence]
    assert positions == sorted(positions)
    assert not any(step.get("continue-on-error") or step.get("if") for step in sequence)
    assert published["with"]["path"] == f"${{{{ runner.temp }}}}/macos-{arch}-receipt/"
    assert originals["with"]["name"] == f"xcagi-desktop-macos-{arch}"
    assert originals["with"]["path"] == "xc/release/xcagi-v${{ needs.candidate-version.outputs.version }}/enterprise/**"
    assert all(step["with"]["if-no-files-found"] == "error" for step in uploads)
    version = "1.0.0.8"
    root = tmp_path / f"release/xcagi-v{version}/enterprise"
    root.mkdir(parents=True)
    (root / "stray.dmg").write_bytes(b"other candidate")
    (root / "stray.zip").write_bytes(b"other candidate")
    checksums = []
    for ext in ("dmg", "zip"):
        artifact = root / f"XCAGI-Enterprise-{version}-mac-{arch}.{ext}"
        if ext != missing:
            artifact.write_bytes(f"selected {arch} {ext} bytes".encode())
            checksums.append(f"{hashlib.sha256(artifact.read_bytes()).hexdigest()}  {artifact.name}")
    result = subprocess.run(
        ["bash", "-c", stage["run"]], cwd=tmp_path, capture_output=True, text=True,
        env={**os.environ, "RUNNER_TEMP": str(tmp_path), "PRODUCT_VERSION": version,
             "CANDIDATE_ARCH": arch, "GITHUB_SHA": "a" * 40,
             "GITHUB_RUN_ID": "789", "GITHUB_RUN_ATTEMPT": "1"},
    )
    output = tmp_path / f"macos-{arch}-receipt"
    if missing:
        assert result.returncode != 0 and not (output / "SHA256SUMS").exists()
        return
    assert result.returncode == 0, result.stderr
    assert {p.name for p in output.iterdir()} == {"SHA256SUMS", "source-commit.txt", "build-info.txt"}
    assert (output / "SHA256SUMS").read_text().splitlines() == checksums
    assert (output / "source-commit.txt").read_text() == "a" * 40 + "\n"
    assert (output / "build-info.txt").read_text() == "version=1.0.0.8\nrun_id=789\nrun_attempt=1\n"


def test_management_native_workflow_runs_ops_panel_regression():
    workflow = yaml.load(
        (ROOT / ".github/workflows/xiaox-engineering-macos.yml").read_text(),
        Loader=yaml.BaseLoader,
    )
    required = {
        "xc/admin-console/src/components/admin/XCmaxAdminOpsTab.vue",
        "xc/admin-console/src/views/XCmaxAdminView.vue",
        "xc/frontend/src/components/XCmaxAdminOpsTab.admin-console.test.ts",
    }
    for event in ("pull_request", "push"):
        assert required <= set(workflow["on"][event]["paths"])
    assert workflow["on"]["push"]["branches"] == ["main"]
    job = workflow["jobs"]["native-worktree"]
    assert job["runs-on"] == "macos-latest"
    assert "if" not in job and "continue-on-error" not in job
    step = next(
        step for step in job["steps"]
        if step.get("name") == "Exercise the management sidebar and duty roster components"
    )
    assert "if" not in step and "continue-on-error" not in step
    assert step["working-directory"] == "xc/frontend"
    targets = shlex.split(step["run"])
    assert targets[:3] == ["npm", "test", "--"]
    assert targets.count("src/components/XCmaxAdminOpsTab.admin-console.test.ts") == 1
    assert "src/components/Duty*.admin-console.test.ts" in targets
    assert "src/components/Sidebar.test.ts" in targets
    assert "src/domain/yuangonDutyRoster.test.ts" in targets
