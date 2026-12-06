"""Check the signed APK against its Gradle release variant before candidate upload."""

import argparse
import hashlib
import json
import re
from pathlib import Path


def verify(gradle_report: str, signer_report: str, release_certificate: Path | None) -> dict:
    variants = re.split(r"(?m)^Variant:[ \t]*", gradle_report)
    releases = [v for v in variants[1:] if v.partition("\n")[0].strip() == "release"]
    if len(releases) != 1:
        raise ValueError("Expected exactly one Gradle release variant")
    props = dict(re.findall(r"(?m)^([\w-]+):[ \t]*(.*)$", releases[0]))
    config = "release" if release_certificate is not None else "debug"
    if props.get("Config", "").strip() != config:
        raise ValueError(f"Expected the Gradle {config} signing configuration")
    digest = props.get("SHA-256", "").strip().replace(":", "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Missing Gradle certificate SHA-256")
    counts = re.findall(r"(?mi)^Number of signers:[ \t]*(\d+)[ \t]*$", signer_report)
    if counts != ["1"]:
        raise ValueError("Expected exactly one APK signer")
    # Build-tools versions report either a single signer or one line per scheme.
    pattern = re.compile(
        r"(?:Signer #1|V[1-4](?:\.\d+)? Signer(?: #1)?:)"
        r" certificate SHA-256 digest:[ \t]*([a-f0-9]{64})[ \t]*", re.I,
    )
    rows = [line for line in signer_report.splitlines()
            if re.search(r"\bsigner\b.*\bcertificate SHA-256 digest:", line, re.I)]
    if not rows:
        raise ValueError("Missing APK certificate SHA-256")
    for line in rows:
        match = pattern.fullmatch(line)
        if not match or match.group(1).lower() != digest:
            raise ValueError("APK signer does not match the Gradle certificate")

    if release_certificate is not None:
        certificate = release_certificate.read_bytes()
        if not certificate or hashlib.sha256(certificate).hexdigest() != digest:
            raise ValueError("APK signer does not match the configured release key alias")
        subjects = [line for line in signer_report.splitlines()
                    if re.search(r"\bsigner\b.*\bcertificate DN:", line, re.I)]
        if not subjects:
            raise ValueError("Missing release signer subject")
        for line in subjects:
            match = re.fullmatch(
                r"(?:Signer #1|V[1-4](?:\.\d+)? Signer(?: #1)?:)"
                r" certificate DN:[ \t]*(.+)", line, re.I,
            )
            if not match or not match.group(1).strip() or "android debug" in match.group(1).lower():
                raise ValueError("Invalid release signer subject or unexpected Android debug key")
    return {"signing": f"{config}-signed", "signer_sha256": digest}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gradle_report", type=Path)
    parser.add_argument("signer_report", type=Path)
    parser.add_argument("--release-certificate", type=Path, help="DER export of the configured key alias")
    args = parser.parse_args()
    try:
        receipt = verify(args.gradle_report.read_text(), args.signer_report.read_text(),
                         args.release_certificate)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    main()
