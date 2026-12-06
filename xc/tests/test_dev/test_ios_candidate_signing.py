import datetime as dt
import hashlib
from pathlib import Path

import pytest

from scripts.release.ios_candidate_signer import BUNDLE_ID, select_signer


NOW = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
CERT = b"synthetic signing identity"
IDENTITIES = f'1) {hashlib.sha1(CERT, usedforsecurity=False).hexdigest().upper()} "Apple Distribution: Example (TEAM)"'


def existing_profile():
    return {
        "UUID": "aadf90eb-8d24-42a7-8941-410decbe6ad6",
        "Name": "Existing offline distribution",
        "TeamIdentifier": ["TEAM"],
        "ApplicationIdentifierPrefix": ["PREFIX"],
        "Entitlements": {
            "application-identifier": f"PREFIX.{BUNDLE_ID}",
            "com.apple.developer.team-identifier": "TEAM",
            "get-task-allow": False,
        },
        "DeveloperCertificates": [CERT],
        "ExpirationDate": dt.datetime(2027, 1, 1),
    }


def test_existing_distribution_identity_matches_exact_profile():
    signer = select_signer(existing_profile(), IDENTITIES, "TEAM", NOW)
    assert signer["IOS_PROFILE_UUID"] == existing_profile()["UUID"].upper()
    assert signer["IOS_PROFILE_NAME"] == existing_profile()["Name"]
    assert signer["IOS_CERTIFICATE_NAME"] == "Apple Distribution: Example (TEAM)"


@pytest.mark.parametrize(
    "change",
    [
        {"IsXcodeManaged": True},
        {"Name": f"iOS Team Store Provisioning Profile: {BUNDLE_ID}"},
        {"ExpirationDate": NOW.replace(tzinfo=None)},
        {"TeamIdentifier": ["ANOTHER"]},
        {
            "Entitlements": {
                "com.apple.developer.team-identifier": "TEAM",
                "application-identifier": "PREFIX.other",
            }
        },
        {"DeveloperCertificates": [b"other certificate"]},
        {"ProvisionedDevices": ["example"]},
        {"ProvisionsAllDevices": True},
        {"Name": "invalid\nIOS_PROFILE_NAME=other"},
    ],
)
def test_incompatible_signing_asset_prevents_build(change):
    with pytest.raises(ValueError):
        select_signer({**existing_profile(), **change}, IDENTITIES, "TEAM", NOW)


def test_ios_candidate_reuses_runner_only_signing_and_checks_real_ipa():
    root = Path(__file__).resolve().parents[3]
    workflow = (root / ".github/workflows/build-all-packages.yml").read_text()
    ios = workflow.split("\n  mobile-ios:", 1)[1].split("\n  mobile-ohos:", 1)[0]
    assert "PROVISIONING_PROFILE_SPECIFIER=" not in ios
    assert "CODE_SIGN_STYLE=Manual" not in ios
    assert "-allowProvisioningUpdates" not in ios
    assert "IOS_PROVISION_PROFILE_ENTERPRISE_BASE64:-" in ios
    assert "bundle exec fastlane ios build_installed_ipa" in ios
    assert 'codesign --verify --deep --strict "$app"' in ios
    assert "github.ref == 'refs/heads/main'" in ios
    raw_upload = ios.split("- name: Preserve signed IPA in the private repository", 1)[1]
    assert raw_upload.index("if: github.event.repository.private == true") < raw_upload.index("name: xcagi-ios-ipa")
    assert "xcagi-ios-signing-receipt-" in ios
    assert "if-no-files-found: error" in ios
    fastfile = (root / "xc/mobile-flutter-poc/ios/fastlane/Fastfile").read_text()
    installed = fastfile.split("lane :build_installed_ipa do", 1)[1].split(
        "private_lane", 1
    )[0]
    assert "build_local_distribution(" in installed and "match(" not in installed
    signing = fastfile.split("private_lane :build_local_distribution", 1)[1].split(
        "  desc ", 1
    )[0]
    assert (
        'targets: ["Runner"]' in signing
        and 'build_configurations: ["Release"]' in signing
    )
    assert "upload_to_app_store" not in signing
