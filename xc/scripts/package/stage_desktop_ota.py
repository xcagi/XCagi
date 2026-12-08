"""Adapt the existing desktop build feeds to the single all-platform publisher.

No rebuild or installation acceptance is required here. Only immutable native
build receipts, exact payload hashes, platform signatures and the client trust
anchor authorize publication. The existing receipt reconciliation runs afterward.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import plistlib
import re
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from cryptography.hazmat.primitives import serialization

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.dev.sign_update_metadata import load_private_key, sign_file
from scripts.release.prepare_mac_candidate_pair import desktop_public_key, digest
from stage_approved_downloads import verify_original


def original(root, name):
    found = list(root.rglob(name))
    if len(found) != 1 or found[0].is_symlink() or not found[0].is_file() or not found[0].stat().st_size:
        raise ValueError(f"missing or ambiguous desktop original: {name}")
    return found[0]


def verify_mac_zip(path, version, sha, arch):
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if len(names) != len(set(names)) or any(
            Path(name).is_absolute() or ".." in Path(name).parts for name in names
        ):
            raise ValueError("unsafe or duplicate macOS ZIP members")
        root = "XCAGI.app/Contents/"
        info = json.loads(archive.read(root + "Resources/build-info.json"))
        plist = plistlib.loads(archive.read(root + "Info.plist"))
        with archive.open(root + "MacOS/XCAGI") as executable:
            cpu = struct.unpack("<II", executable.read(8))
        if (info.get("gitSha"), info.get("version"), plist.get("CFBundleIdentifier"), cpu) != (
            sha, version, "com.xcagi.desktop.enterprise",
            (0xFEEDFACF, {"arm64": 0x100000C, "x64": 0x1000007}[arch]),
        ):
            raise ValueError("macOS ZIP embedded identity or architecture differs")
    # Reuse the old frozen-pair publication's static native checks; no installation
    # or customer data is touched. A ZIP needs its own verification, not just DMG.
    with tempfile.TemporaryDirectory(prefix="xcagi-ota-signature-") as tmp:
        subprocess.run(["ditto", "-x", "-k", str(path), tmp], check=True)
        app = str(Path(tmp) / "XCAGI.app")
        subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
        subprocess.run(["xcrun", "stapler", "validate", app], check=True)
        subprocess.run(["spctl", "-a", "-t", "exec", app], check=True)
        result = subprocess.run(["codesign", "-dv", "--verbose=4", app],
                                text=True, capture_output=True, check=True)
        if "TeamIdentifier=G26WSH472M" not in result.stderr.splitlines():
            raise ValueError("macOS ZIP signing team differs from the existing trust policy")


def sha512(path):
    return base64.b64encode(bytes.fromhex(digest(path, "sha512"))).decode()


def read_feed(source, feed_name, version, sha, stage):
    raw = yaml.safe_load((source.parent / feed_name).read_text())
    if (raw.get("version"), raw.get("productVersion"), raw.get("buildSha"), raw.get("releaseId")) != (
        version.rsplit(".", 1)[0], version, sha, f"xcagi-{version}-{sha}"
    ):
        raise ValueError("original desktop metadata identity differs")
    if not isinstance(raw.get("files"), list):
        raise ValueError("original desktop metadata has no files")
    allowed = {source.name: source}
    blockmap = source.with_name(source.name + ".blockmap")
    if blockmap.is_file() and not blockmap.is_symlink():
        allowed[blockmap.name] = blockmap
    result = {}
    for entry in raw["files"]:
        url = entry.get("url", "")
        parsed = urlsplit(url)
        name = Path(parsed.path).name
        if (name not in allowed or name in result or parsed.query or parsed.fragment
                or (parsed.scheme and (parsed.scheme != "https" or parsed.netloc != "xiu-ci.com"))
                or (not parsed.scheme and url != name)):
            raise ValueError("unexpected desktop feed entry")
        payload = allowed[name]
        if entry.get("sha512") != sha512(payload) or entry.get("size") != payload.stat().st_size:
            raise ValueError(f"original desktop metadata digest mismatch: {name}")
        result[name] = dict(url=f"https://xiu-ci.com/xcagi-v{version}/enterprise/{name}",
                            sha512=entry["sha512"], size=entry["size"])
    if source.name not in result or raw.get("sha512") != result[source.name]["sha512"]:
        raise ValueError("original feed does not bind the primary artifact")
    for name, payload in allowed.items():
        if name not in result:
            continue
        target = stage / name
        if target.exists():
            if target.is_symlink() or digest(target) != digest(payload):
                raise ValueError("OTA original differs from staged installer")
        else:
            os.link(payload, target)
    return raw, [result[source.name], *(row for name, row in result.items() if name != source.name)]


def stage_ota(artifacts, stage, version, sha, run, attempt, built_at, private_key, public_key=None):
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", version) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("invalid frozen release identity")
    from datetime import datetime
    timestamp = datetime.fromisoformat(built_at.replace("Z", "+00:00"))
    if timestamp.tzinfo is None:
        raise ValueError("release timestamp must include timezone")
    trusted = serialization.load_pem_public_key((public_key or desktop_public_key()).encode())
    if trusted.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw) != (
        private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ):
        raise ValueError("OTA signing key differs from installed client trust anchor")

    feeds = {}
    for platform, arch, directory, name, feed_name in (
        ("windows", "x64", "windows", f"XCAGI-Enterprise-Setup-{version}-x64.exe", "latest.yml"),
        ("macos", "arm64", "macos-arm64", f"XCAGI-Enterprise-{version}-mac-arm64.zip", "latest-mac.yml"),
        ("macos", "x64", "macos-x64", f"XCAGI-Enterprise-{version}-mac-x64.zip", "latest-mac.yml"),
    ):
        source = original(artifacts / directory, name)
        verify_original(platform, source, artifacts / "receipts" / directory,
                        version, sha, run, attempt, digest(source), require_signed=True)
        if platform == "macos":
            verify_mac_zip(source, version, sha, arch)
        raw, rows = read_feed(source, feed_name, version, sha, stage)
        if feed_name not in feeds:
            primary = rows[0]
            feeds[feed_name] = {
                "version": raw["version"], "productVersion": version, "buildSha": sha,
                "releaseId": f"xcagi-{version}-{sha}", "files": [],
                "path": primary["url"], "sha512": primary["sha512"], "releaseDate": built_at,
                "stagingPercentage": 100, "forceUpgrade": False,
                **{key: raw[key] for key in ("releaseNotes", "releaseMedia") if key in raw},
            }
        feeds[feed_name]["files"].extend(rows)
    for name, feed in feeds.items():
        path = stage / name
        if path.exists():
            raise ValueError("feed already staged")
        path.write_text(yaml.safe_dump(feed, sort_keys=False, allow_unicode=True), encoding="utf-8")
        sign_file(path, private_key)
        body, signature = path.read_text().rstrip().rsplit("\nsignature: ed25519:", 1)
        trusted.verify(base64.b64decode(signature, validate=True), body.encode())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("artifacts", "stage"):
        parser.add_argument("--" + field, required=True, type=Path)
    for field in ("version", "sha", "run", "attempt", "built-at"):
        parser.add_argument("--" + field, required=True)
    args = parser.parse_args()
    stage_ota(args.artifacts, args.stage, args.version, args.sha, args.run, args.attempt,
              args.built_at, load_private_key())


if __name__ == "__main__":
    main()
