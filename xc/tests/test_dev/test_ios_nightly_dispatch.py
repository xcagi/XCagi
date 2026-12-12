import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[3]
NIGHTLY = ROOT / ".github/workflows/nightly-release.yml"
PRODUCT = "2.1.0.3"
SOURCE = "c" * 40
STORE = {"marketing_version": "2.1.0", "build_number": "010"}


def _derived(product):
    major, minor, patch, revision = (int(part) for part in product.split("."))
    return f"{major}.{minor}.{patch}", str(major * 1_000_000 + minor * 10_000 + patch * 100 + revision)


@pytest.mark.parametrize(
    ("mapping", "expected"),
    [
        (json.dumps({PRODUCT: STORE}), ("2.1.0", "10")),
        (json.dumps({"0.9.0.1": STORE}), "derive"),
        ("", "derive"),
        ("invalid", None),
        (json.dumps({PRODUCT: STORE}) * 2, None),
        (json.dumps({PRODUCT: {"marketing_version": "2.1.0"}}), None),
        (json.dumps({PRODUCT: {**STORE, "build_number": 10}}), None),
        (json.dumps({PRODUCT: {**STORE, "build_number": "10\n-f"}}), None),
        (json.dumps({PRODUCT: {**STORE, "marketing_version": PRODUCT}}), None),
    ],
)
@pytest.mark.parametrize("product", [PRODUCT, "1.0.0.9", "1.0.1.0"])
@pytest.mark.parametrize("windows_mode", ["", "unsigned", "signed"])
def test_nightly_dispatch_binds_approved_store_inputs_to_product(tmp_path, mapping, expected, product, windows_mode):
    mapping = mapping.replace(PRODUCT, product)
    workflow = yaml.safe_load(NIGHTLY.read_text())
    steps = workflow["jobs"]["release"]["steps"]
    dispatch = next(s for s in steps if s.get("name") == "Dispatch the verified product candidate")
    assert (
        "inputs.ios_candidate_versions || vars.NIGHTLY_IOS_CANDIDATE_VERSIONS"
        in (dispatch["env"]["APPROVED_IOS_VERSIONS"])
    )
    assert dispatch["env"]["SOURCE_SHA"] == "${{ steps.publish_candidate.outputs.source_sha }}"
    gh = tmp_path / "gh"
    gh.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$ARGV_LOG"\nprintf \'%s\\n\' \'{"workflow_run_id":123}\'\n')
    gh.chmod(0o700)
    argv_log = tmp_path / "argv"
    summary = tmp_path / "summary"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "ARGV_LOG": str(argv_log),
        "GITHUB_STEP_SUMMARY": str(summary),
        "GITHUB_OUTPUT": str(tmp_path / "outputs"),
        "REPO": "example/test",
        "APPROVED_IOS_VERSIONS": mapping,
        "PRODUCT_VERSION": product,
        "SOURCE_SHA": SOURCE,
        "WINDOWS_SIGNING_MODE": windows_mode,
    }
    subprocess.run(["bash", "-c", dispatch["run"]], env=env, cwd=ROOT, check=True)
    argv = argv_log.read_text().splitlines()
    assert (tmp_path / "outputs").read_text().splitlines() == ["run_id=123"]
    assert argv[:8] == [
        "api", "--method", "POST", "-H", "X-GitHub-Api-Version: 2026-03-10",
        "repos/example/test/actions/workflows/build-all-packages.yml/dispatches", "-f", "ref=main",
    ]
    assert argv[8:14] == [
        "-f", f"inputs[version]={product}", "-f", f"inputs[source_sha]={SOURCE}",
        "-f", "inputs[ios_signing_mode]=xcode-managed",
    ]
    assert argv[-2:] == ["-f", f"inputs[windows_signing_mode]={windows_mode or 'unsigned'}"]
    if expected is None:
        assert argv[14:-2] == []
        assert "iOS BLOCKED" in summary.read_text()
    else:
        marketing, build = _derived(product) if expected == "derive" else expected
        assert argv[14:-2] == ["-f", f"inputs[ios_marketing_version]={marketing}", "-f", f"inputs[ios_build_number]={build}"]
        assert "BLOCKED" not in summary.read_text()


@pytest.mark.parametrize(("mode", "allowed"), [("", True), ("unsigned", True), ("signed", True),
                                              ("invalid", False), ("signed\n-f malicious", False)])
def test_nightly_windows_signing_mode_validated_before_candidate_mutation(mode, allowed):
    workflow = yaml.safe_load(NIGHTLY.read_text())
    release = workflow["jobs"]["release"]
    steps = release["steps"]
    names = [step.get("name") for step in steps]
    validate = names.index("Validate Windows candidate signing mode")
    assert validate < names.index("Merge the daily changelog PR")
    assert validate < names.index("Prepare the release candidate")
    # A scheduled or changelog-triggered build must never inherit a legacy signing override.
    assert release["env"]["WINDOWS_SIGNING_MODE"] == (
        "${{ github.event_name == 'workflow_dispatch' && inputs.windows_signing_mode || 'unsigned' }}"
    )
    assert '${WINDOWS_SIGNING_MODE:-unsigned}' in steps[validate]["run"]
    input_spec = yaml.load(NIGHTLY.read_text(), Loader=yaml.BaseLoader)["on"]["workflow_dispatch"]["inputs"]["windows_signing_mode"]
    assert input_spec["default"] == "unsigned"
    assert input_spec["options"] == ["unsigned", "signed"]
    proc = subprocess.run(["bash", "-c", steps[validate]["run"]], env={**os.environ, "WINDOWS_SIGNING_MODE": mode},
                          capture_output=True, text=True)
    assert (proc.returncode == 0) is allowed


@pytest.mark.parametrize(("previous", "next_number", "permitted"), [
    ("09", "0010", True), ("10", "010", False), ("010", "9", False), ("9", "000", False),
])
def test_allocations_are_numeric_across_marketing_and_product_rollovers(previous, next_number, permitted):
    from scripts.release.ios_candidate_versions import approved_tuple

    raw = json.dumps({"1.0.0.9": {"marketing_version": "1.0.0", "build_number": previous},
                      "1.0.1.0": {"marketing_version": "1.1.0", "build_number": next_number,
                                  "source_sha": SOURCE}})
    for manual in (None, ("1.1.0", next_number)):
        if permitted:
            for _ in range(2):
                assert approved_tuple("1.0.1.0", SOURCE, raw, manual=manual) == ("1.1.0", "10")
        else:
            with pytest.raises(ValueError):
                approved_tuple("1.0.1.0", SOURCE, raw, manual=manual)


def test_missing_allocation_derives_a_unique_increasing_build():
    from scripts.release.ios_candidate_versions import approved_tuple

    assert approved_tuple("1.0.1.0", SOURCE, "") == ("1.0.1", "1000100")
    assert approved_tuple("1.0.1.1", SOURCE, "") == ("1.0.1", "1000101")
    assert approved_tuple("1.0.2.0", SOURCE, "") == ("1.0.2", "1000200")
    assert approved_tuple("1.1.0.0", SOURCE, "") == ("1.1.0", "1010000")


def test_allocations_reject_conflicting_source_and_manual_numbers():
    from scripts.release.ios_candidate_versions import approved_tuple

    raw = json.dumps({PRODUCT: {**STORE, "source_sha": SOURCE}})
    for sha, manual in (("f" * 40, None), (SOURCE, ("2.1.0", "11")), ("", None)):
        with pytest.raises(ValueError):
            approved_tuple(PRODUCT, sha, raw, manual=manual)
    with pytest.raises(ValueError):
        approved_tuple(PRODUCT, SOURCE, '{"x": {}, "x": {}}')


@pytest.mark.parametrize(("mapping", "manual", "expected"), [
    ("", ("", ""), ("1.0.1", "1000100")),
    (json.dumps({"1.0.1.0": {"marketing_version": "2.3.4", "build_number": "123"}}),
     ("", ""), ("2.3.4", "123")),
    ("", ("2.3.4", "123"), ("2.3.4", "123")),
    ("", ("2.3.4", ""), None),
    ("invalid", ("", ""), None),
])
def test_build_ios_step_exports_complete_validated_pair(tmp_path, mapping, manual, expected):
    workflow = yaml.safe_load((ROOT / ".github/workflows/build-all-packages.yml").read_text())
    step = next(s for s in workflow["jobs"]["mobile-ios"]["steps"]
                if s.get("name") == "Verify iOS store version inputs")
    env_file = tmp_path / "github-env"
    env_file.touch()
    env = {**os.environ, "PRODUCT_VERSION": "1.0.1.0", "SOURCE_SHA": SOURCE,
           "APPROVED_IOS_VERSIONS": mapping, "IOS_MARKETING_VERSION": manual[0],
           "IOS_BUILD_NUMBER": manual[1], "GITHUB_ENV": str(env_file)}
    proc = subprocess.run(["bash", "-c", step["run"]], cwd=ROOT / "xc", env=env)
    if expected is None:
        assert proc.returncode != 0 and not env_file.read_text()
    else:
        assert proc.returncode == 0
        assert env_file.read_text().splitlines() == [
            f"IOS_MARKETING_VERSION={expected[0]}", f"IOS_BUILD_NUMBER={expected[1]}",
        ]


@pytest.mark.parametrize(("marketing", "build", "actual_marketing", "actual_build", "fail", "ok"), [
    ("1.0.1", "1000100", "1.0.1", "1000100", "", True),
    ("", "1000100", "", "1000100", "marketing", False),
    ("1.0.1", "1000100", "", "1000100", "marketing", False),
    ("1.0.1", "1000100", "1.0.1", "", "build", False),
    ("1.0.1", "1000100", "1.0.1", "1000100", "marketing", False),
    ("1.0.1", "1000100", "1.0.2", "1000100", "", False),
    ("1.0.1", "1000100", "1.0.1", "1000101", "", False),
    ("1.0.1", "", "1.0.1", "", "", False),
    ("1.0.1", "1000100", "1.0.1", "1000100", "build", False),
])
def test_shared_signed_ipa_readback_fails_closed(
    tmp_path, marketing, build, actual_marketing, actual_build, fail, ok,
):
    workflow = yaml.safe_load((ROOT / ".github/workflows/build-all-packages.yml").read_text())
    step = next(s for s in workflow["jobs"]["mobile-ios"]["steps"]
                if s.get("name") == "Verify signed IPA")
    version_checks = step["run"].split('[[ "$IOS_MARKETING_VERSION"', 1)[1].split("codesign --verify", 1)[0]
    script = 'set -euo pipefail\n[[ "$IOS_MARKETING_VERSION"' + version_checks
    stub = tmp_path / "PlistBuddy"
    stub.write_text("""#!/bin/bash
case "$2" in
  *CFBundleShortVersionString) printf '%s' "$ACTUAL_MARKETING"; [[ "$FAIL" != marketing ]];;
  *CFBundleVersion) printf '%s' "$ACTUAL_BUILD"; [[ "$FAIL" != build ]];;
esac
""")
    stub.chmod(0o700)
    env = {**os.environ, "app": str(tmp_path), "IOS_MARKETING_VERSION": marketing,
           "IOS_BUILD_NUMBER": build, "ACTUAL_MARKETING": actual_marketing,
           "ACTUAL_BUILD": actual_build, "FAIL": fail}
    proc = subprocess.run(["bash", "-c", script.replace("/usr/libexec/PlistBuddy", str(stub))], env=env)
    assert (proc.returncode == 0) is ok
