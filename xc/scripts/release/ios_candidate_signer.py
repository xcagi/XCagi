"""Match an installed signing identity to the app's existing distribution profile."""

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


def select_signer(
    profile: dict, identities: str, team: str, now: dt.datetime
) -> dict[str, str]:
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
    name = profile["Name"]
    if not name or any(char in name for char in "\r\n"):
        raise ValueError("invalid profile name")
    if profile.get("IsXcodeManaged") or name.startswith(
        "iOS Team Store Provisioning Profile:"
    ):
        raise ValueError(
            "Xcode-managed profile cannot be used for offline manual distribution; supply the existing manually managed App Store profile"
        )
    if (
        entitlements.get("get-task-allow")
        or profile.get("ProvisionsAllDevices")
        or "ProvisionedDevices" in profile
    ):
        raise ValueError("existing profile is not an App Store distribution profile")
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
                "IOS_PROFILE_UUID": str(uuid.UUID(profile["UUID"])).upper(),
                "IOS_PROFILE_NAME": name,
                "IOS_CERTIFICATE_NAME": certificate,
            }
    raise ValueError(
        "no valid installed distribution identity matches this provisioning profile"
    )


if __name__ == "__main__":
    identities = subprocess.check_output(
        ["security", "find-identity", "-v", "-p", "codesigning", "build.keychain"],
        text=True,
    )
    with Path(sys.argv[1]).open("rb") as source:
        profile = plistlib.load(source)
    try:
        signer = select_signer(
            profile,
            identities,
            os.environ["IOS_TEAM_ID"],
            dt.datetime.now(dt.timezone.utc),
        )
    except (KeyError, ValueError) as error:
        raise SystemExit(f"iOS candidate signing blocked: {error}") from None
    with Path(os.environ["GITHUB_ENV"]).open("a", encoding="utf-8") as output:
        for key, value in signer.items():
            print(f"{key}={value}", file=output)
    print(signer["IOS_PROFILE_UUID"])
