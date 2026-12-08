"""Stage only the original installers cleared for the official website channel."""

import argparse
import hashlib
import json
import os
import plistlib
import re
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packages/xcagi_common"))
from xcagi_common.release_catalog import release_inventory_errors


def packages(version):
    base = "XCAGI-Enterprise"
    windows = f"{base}-Setup-{version}-x64.exe"
    yield "windows", "x64", "windows", windows, windows
    for arch in ("arm64", "x64"):
        mac = f"{base}-{version}-mac-{arch}.dmg"
        yield "macos", arch, f"macos-{arch}", mac, mac
    yield (
        "android",
        "universal",
        "android",
        f"XCAGI-Android-{version}.apk",
        f"{base}-Android-{version}.apk",
    )
    yield "ios", "arm64", "ios", "XCAGI.ipa", f"{base}-iOS-{version}.ipa"
    yield (
        "harmonyos",
        "arm64",
        "harmony",
        "XCAGI-harmony-signed.hap",
        f"{base}-HarmonyOS-{version}.hap",
    )


def verify_ipa_versions(source, info):
    marketing = info.get("marketing_version", "")
    build = info.get("build_number", "")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", marketing) or not re.fullmatch(r"[1-9][0-9]*", build):
        raise ValueError("invalid iOS version receipt")
    try:
        with zipfile.ZipFile(source) as ipa:
            members = [name for name in ipa.namelist() if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", name)]
            if len(members) != 1:
                raise ValueError("missing or ambiguous iOS app Info.plist")
            metadata = plistlib.loads(ipa.read(members[0]))
    except (OSError, zipfile.BadZipFile, plistlib.InvalidFileException) as exc:
        raise ValueError("unreadable iOS app Info.plist") from exc
    if not isinstance(metadata, dict) or any(metadata.get(key) != value for key, value in (
        ("CFBundleIdentifier", "com.xiuci.xcagi.mobile.enterprise"),
        ("CFBundleShortVersionString", marketing),
        ("CFBundleVersion", build),
    )):
        raise ValueError("iOS original version or application identity mismatch")


def verify_original(platform, source, receipt, version, sha, run, attempt, digest, *, require_signed=False):
    """Read native build evidence from the same Actions attempt as the installer."""
    if platform == "windows":
        proof = json.loads((source.parent / "windows-signing-receipt.json").read_text())
        expected = dict(
            version=version,
            git_sha=sha,
            build_run_id=run,
            build_run_attempt=attempt,
            filename=source.name,
            sha256=digest,
            size=source.stat().st_size,
        )
        if any(proof.get(k) != v for k, v in expected.items()):
            raise ValueError("Windows Authenticode receipt mismatch")
        status, authenticode = proof.get("signature_status"), proof.get("authenticode_status")
        if (status, authenticode) not in {("signed", "Valid"), ("unsigned", "NotSigned")}:
            raise ValueError("Windows Authenticode receipt mismatch")
        if require_signed and status != "signed":
            raise ValueError("automatic publication requires signed Windows original")
        if status == "signed" and not all(
            re.fullmatch(r"[0-9a-fA-F]{40}", proof.get(key) or "")
            for key in ("signer_thumbprint", "timestamp_thumbprint")
        ):
            raise ValueError("Windows Authenticode receipt mismatch")
        return
    if platform == "android":
        signing = json.loads((source.parent / "signing.json").read_text())
        if signing.get("signing") != "release-signed":
            raise ValueError("Android official download requires a release-signed APK")
        receipt = source.parent
    checksums = {"ios": "ios-candidate.sha256", "harmonyos": "XCAGI-harmony-signed.hap.sha256"}
    proof = (receipt / checksums.get(platform, "SHA256SUMS")).read_text().splitlines()
    # The original Android archive also supported an app-release.apk alias.
    filenames = {source.name, "app-release.apk"} if platform == "android" else {source.name}
    digests = [
        row.split()[0] for row in proof if len(row.split()) == 2 and row.split()[1] in filenames
    ]
    if not digests or any(item != digest for item in digests):
        raise ValueError(f"native digest mismatch: {source.name}")
    if platform in {"macos", "android"}:
        if (receipt / "source-commit.txt").read_text().strip() != sha:
            raise ValueError(f"native source mismatch: {source.name}")
        info = dict(
            line.split("=", 1) for line in (receipt / "build-info.txt").read_text().splitlines()
        )
        expected = dict(version=version, run_id=run, run_attempt=attempt)
    elif platform == "ios":
        info = dict(
            line.split("=", 1) for line in (receipt / "ios-candidate.txt").read_text().splitlines()
        )
        expected = dict(
            product_version=version,
            source_sha=sha,
            run_id=run,
            run_attempt=attempt,
            codesign="verified",
            embedded_profile="verified",
        )
    else:
        return  # The signed HAP digest is emitted by the upstream signing verification.
    if any(info.get(k) != v for k, v in expected.items()):
        raise ValueError(f"native identity mismatch: {source.name}")
    if platform == "ios":
        verify_ipa_versions(source, info)


def select_approved_build(catalog):
    """Resolve a single complete, authorized official-download cohort, never a candidate guess."""
    errors = release_inventory_errors(catalog)
    if errors:
        raise ValueError("; ".join(errors))
    release = catalog["release_history"][0]
    version = release["version"]
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", version):
        raise ValueError("invalid product version")
    if (catalog.get("version_lock"), catalog.get("download_version")) != (version, version):
        raise ValueError("catalog version identity mismatch")
    if release["publication_state"] not in {"candidate", "accepted", "published"}:
        return None
    expected = {(platform, arch) for platform, arch, *_ in packages(version)}
    groups = {}
    for row in release.get("deliveries") or []:
        platform_arch = (row.get("platform"), row.get("arch"))
        if ((row.get("product"), row.get("sku"), row.get("channel"))
                != ("xcagi", "enterprise", "official-download")
                or platform_arch not in expected):
            continue
        identity = (row.get("source_sha"), str(row.get("build_run_id", "")),
                    str(row.get("build_run_attempt", "")))
        if not all(re.fullmatch(pattern, value or "") for pattern, value in zip(
            (r"[0-9a-f]{40}", r"[1-9][0-9]*", r"[1-9][0-9]*"), identity
        )):
            continue
        groups.setdefault(identity, []).append(row)
    complete = []
    for identity, rows in groups.items():
        if len(rows) != len(expected) or {(r["platform"], r["arch"]) for r in rows} != expected:
            continue
        if not all(
            row.get("state") in {"accepted", "published"}
            and row.get("signature") == "signed"
            and (row["platform"] != "macos" or row.get("notarization") == "accepted")
            and all(isinstance((row.get("evidence") or {}).get(key), str)
                    and row["evidence"][key].strip() for key in ("acceptance", "authorization"))
            for row in rows
        ):
            continue
        complete.append((version, *identity))
    if len(complete) > 1:
        raise ValueError("multiple authorized builds for one version; reconcile the catalog")
    return complete[0] if complete else None


def public_cohort_matches(catalog, identity, pointer, manifest):
    """Detect already published original bytes without trusting history prose."""
    version, sha, run, attempt = identity
    if not all(
        obj.get("git_sha") == sha
        and str(obj.get("build_workflow_run_id")) == run
        and obj.get("release_ready") is True
        for obj in (pointer, manifest)
    ) or pointer.get("download_version") != version or manifest.get("version") != version:
        return False
    names = {(p, a): name for p, a, _, _, name in packages(version)}
    expected = {
        names[row["platform"], row["arch"]]: row["artifact_sha256"]
        for row in catalog["release_history"][0]["deliveries"]
        if (row.get("product"), row.get("sku"), row.get("channel")) ==
           ("xcagi", "enterprise", "official-download")
        and (row.get("source_sha"), str(row.get("build_run_id")), str(row.get("build_run_attempt")))
            == (sha, run, attempt)
        and (row.get("platform"), row.get("arch")) in names
    }
    entries = (manifest.get("channels") or {}).get("official_download", {}).get("enterprise", {})
    actual = {}
    for key in ("win", "mac", "android", "ios", "harmony"):
        value = entries.get(key)
        for entry in value if isinstance(value, list) else [value]:
            if not isinstance(entry, dict) or entry.get("filename") in actual:
                return False
            name = entry.get("filename")
            if entry.get("url") != f"https://xiu-ci.com/xcagi-v{version}/enterprise/{name}":
                return False
            actual[name] = entry.get("sha256")
    return len(expected) == len(names) and actual == expected


def stage_approved(catalog, artifacts, stage, version, sha, run, attempt, *, require_approved=False, native_release=False):
    if require_approved and native_release:
        raise ValueError("choose one publication policy")
    if require_approved and select_approved_build(catalog) != (version, sha, run, attempt):
        raise ValueError("automatic publication requires complete original acceptance and authorization")
    errors = release_inventory_errors(catalog)
    if errors:
        raise ValueError("; ".join(errors))
    release = catalog["release_history"][0]
    if (catalog.get("version_lock"), catalog.get("download_version"), release["version"]) != (
        version,
    ) * 3:
        raise ValueError("catalog does not authorize this product version")
    if release["publication_state"] == "withdrawn":
        raise ValueError("version has been withdrawn")
    if any(stage.iterdir()):
        raise ValueError("staging directory must be empty")
    originals = []
    for platform, arch, directory, source_name, public_name in packages(version):
        matches = list((artifacts / directory).rglob(source_name))
        if (
            len(matches) != 1
            or matches[0].is_symlink()
            or not matches[0].is_file()
            or not matches[0].stat().st_size
        ):
            raise ValueError(f"missing, empty or ambiguous original: {public_name}")
        source = matches[0]
        with source.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        recorded = release.get("deliveries") or []
        if native_release:
            # The standing owner policy permits native signed builds without claiming device acceptance.
            channel_rows = [
                row for row in recorded
                if (row["product"], row["sku"], row["platform"], row["arch"], row["channel"])
                == ("xcagi", "enterprise", platform, arch, "official-download")
            ]
            if any(row["state"] == "withdrawn" and row["artifact_sha256"] == digest
                   for row in channel_rows):
                raise ValueError(f"withdrawn installer: {public_name}")
            same_build = [
                row for row in channel_rows if row["source_sha"] == sha
                and str(row["build_run_id"]) == run
                and str(row.get("build_run_attempt", "")) == attempt
            ]
            if same_build and (len(same_build) != 1 or any(
                row["artifact_sha256"] != digest or row["state"] == "withdrawn"
                or row["signature"] != "signed"
                or (platform == "macos" and row["notarization"] != "accepted")
                for row in same_build
            )):
                raise ValueError(f"recorded native installer identity mismatch: {public_name}")
        elif recorded:
            deliveries = [
                row
                for row in recorded
                if (row["product"], row["sku"], row["platform"], row["arch"], row["channel"])
                == ("xcagi", "enterprise", platform, arch, "official-download")
                and row["source_sha"] == sha
                and str(row["build_run_id"]) == run
                and str(row.get("build_run_attempt", "")) == attempt
                and row["artifact_sha256"] == digest
                and row["state"] in {"accepted", "published"}
            ]
            if len(deliveries) != 1:
                raise ValueError(f"missing or ambiguous approved delivery: {platform}/{arch}")
            delivery = deliveries[0]
            proof = delivery.get("evidence") or {}
            if (
                delivery["signature"] != "signed"
                or (platform == "macos" and delivery["notarization"] != "accepted")
                or not all(
                    isinstance(proof.get(key), str) and proof[key].strip()
                    for key in ("acceptance", "authorization")
                )
            ):
                raise ValueError(
                    f"installer differs from its signed, approved delivery: {platform}/{arch}"
                )
        # A version with no recorded deliveries accepts the installer only when the
        # native build receipt below proves the same run produced this exact digest.
        verify_original(
            platform, source, artifacts / "receipts" / directory, version, sha, run, attempt, digest,
            require_signed=require_approved or native_release,
        )
        originals.append((source, stage / public_name))
    for source, target in originals:
        os.link(source, target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("catalog", "artifacts", "stage"):
        parser.add_argument(f"--{key}", required=True, type=Path)
    for key in ("version", "sha", "run", "attempt"):
        parser.add_argument(f"--{key}", required=True)
    policy = parser.add_mutually_exclusive_group()
    policy.add_argument("--require-approved", action="store_true")
    policy.add_argument("--native-release", action="store_true")
    args = parser.parse_args()
    stage_approved(
        json.loads(args.catalog.read_text()),
        args.artifacts,
        args.stage,
        args.version,
        args.sha,
        args.run,
        args.attempt,
        require_approved=args.require_approved,
        native_release=args.native_release,
    )
