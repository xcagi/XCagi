"""Match an installed signing identity to the app's existing distribution profile."""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import plistlib
import re
import subprocess
import sys
import uuid
from pathlib import Path

BUNDLE_ID = "com.xiuci.xcagi.mobile.enterprise"


def verify_distribution_profile(profile: dict, team: str, now: dt.datetime) -> str:
    entitlements = profile.get("Entitlements", {})
    if (
        profile.get("TeamIdentifier") != [team]
        or entitlements.get("com.apple.developer.team-identifier") != team
    ):
        raise ValueError("existing profile belongs to a different Apple team")
    prefixes = profile.get("ApplicationIdentifierPrefix", [])
    if entitlements.get("application-identifier") not in {
        f"{prefix}.{BUNDLE_ID}" for prefix in prefixes
    }:
        raise ValueError("existing profile does not match the enterprise app bundle")
    if profile["ExpirationDate"].replace(tzinfo=dt.timezone.utc) <= now:
        raise ValueError("existing provisioning profile has expired")
    if (
        entitlements.get("get-task-allow")
        or profile.get("ProvisionsAllDevices")
        or "ProvisionedDevices" in profile
    ):
        raise ValueError("existing profile is not an App Store distribution profile")
    return str(uuid.UUID(profile["UUID"])).upper()


def verify_embedded_profile(
    profile: dict, team: str, now: dt.datetime, mode: str, installed_uuid: str | None
) -> None:
    actual_uuid = verify_distribution_profile(profile, team, now)
    if mode == "offline":
        if actual_uuid != installed_uuid:
            raise ValueError("embedded profile differs from the selected offline profile")
    elif mode != "xcode-managed":
        raise ValueError("unknown iOS signing mode")


def select_signer(
    profile: dict, identities: str, team: str, now: dt.datetime
) -> dict[str, str]:
    profile_uuid = verify_distribution_profile(profile, team, now)
    name = profile["Name"]
    if not name or any(char in name for char in "\r\n"):
        raise ValueError("invalid profile name")
    if profile.get("IsXcodeManaged") or name.startswith(
        "iOS Team Store Provisioning Profile:"
    ):
        raise ValueError(
            "Xcode-managed profile cannot be used for offline manual distribution; supply the existing manually managed App Store profile"
        )
    # Apple's security tool identifies identities by SHA-1 fingerprint.
    fingerprints = {
        hashlib.sha1(cert, usedforsecurity=False).hexdigest().upper()
        for cert in profile["DeveloperCertificates"]
    }
    for fingerprint, certificate in re.findall(
        r'^\s*\d+\) ([A-Fa-f0-9]{40}) "((?:Apple Distribution|iPhone Distribution): [^"\r\n]+)"\s*$',
        identities,
        re.MULTILINE,
    ):
        if fingerprint.upper() in fingerprints:
            return {
                "IOS_PROFILE_UUID": profile_uuid,
                "IOS_PROFILE_NAME": name,
                "IOS_CERTIFICATE_NAME": certificate,
            }
    raise ValueError(
        "no valid installed distribution identity matches this provisioning profile"
    )


def main() -> None:
    with Path(sys.argv[1]).open("rb") as source:
        profile = plistlib.load(source)
    now = dt.datetime.now(dt.timezone.utc)
    team = os.environ["IOS_TEAM_ID"]
    if sys.argv[2:] == ["--verify-embedded"]:
        verify_embedded_profile(
            profile, team, now, os.environ["IOS_SIGNING_MODE"], os.environ.get("IOS_PROFILE_UUID")
        )
        return
    identities = subprocess.check_output(
        ["security", "find-identity", "-v", "-p", "codesigning", "build.keychain"],
        text=True,
    )
    signer = select_signer(profile, identities, team, now)
    with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as output:
        for key, value in signer.items():
            print(f"{key}={value}", file=output)
    print(signer["IOS_PROFILE_UUID"])


if __name__ == "__main__":
    try:
        main()
    except (KeyError, ValueError) as error:
        raise SystemExit(f"iOS candidate signing blocked: {error}") from None
