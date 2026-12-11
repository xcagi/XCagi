"""Read one original Apple submission after verifying its original Actions provenance."""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

REPO = "xcagi/XCagi"
REPO_ID = 1484367460
ORIGINAL_RUN = 48640462586
ORIGINAL_JOB = 149492818911
ORIGINAL_SHA = "54ceb4f622bccf40546e9f5f31ab1515f07c4ea7"
SUBMISSION = "6314614c-2fbf-4739-a7a0-cce9de464044"
APPLE_ENV = (
    "APP_STORE_CONNECT_API_KEY_ID",
    "APP_STORE_CONNECT_API_ISSUER_ID",
    "APP_STORE_CONNECT_API_PRIVATE_KEY_BASE64",
)


def verify_origin(run: dict, job: dict, log: str) -> dict:
    if not (
        run.get("id") == ORIGINAL_RUN
        and run.get("head_sha") == ORIGINAL_SHA
        and run.get("repository", {}).get("id") == REPO_ID
        and run.get("head_repository", {}).get("id") == REPO_ID
        and run.get("event") == "workflow_dispatch"
        and run.get("path") == ".github/workflows/build-all-packages.yml"
        and job.get("id") == ORIGINAL_JOB
        and job.get("run_id") == ORIGINAL_RUN
        and job.get("name") == "macOS x64"
        and job.get("status") == "completed"
    ):
        raise ValueError("Original build identity did not match")
    ids = set(
        re.findall(
            r"https://appstoreconnect\.apple\.com/notary/v2/submissions/"
            r"([0-9a-fA-F-]{36})(?:\b|/)",
            log,
        )
    )
    if ids != {SUBMISSION}:
        raise ValueError("Original Apple submission is missing or ambiguous")
    return {
        "repository": REPO,
        "original_run_id": ORIGINAL_RUN,
        "original_job_id": ORIGINAL_JOB,
        "original_source_sha": ORIGINAL_SHA,
        "submission_id": SUBMISSION,
    }


def github_get(path: str) -> bytes:
    def read_complete(response):
        body = response.read(32 * 1024 * 1024 + 1)
        if len(body) > 32 * 1024 * 1024:
            raise ValueError("Original provenance exceeds the bounded read")
        return body

    request = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/actions/{path}",
        headers={
            "Authorization": "Bearer " + os.environ["GH_TOKEN"],
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )

    # The job log endpoint redirects to a signed download URL. urllib strips the
    # Authorization header only when explicitly instructed, so handle it here.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=45) as response:
            return read_complete(response)
    except urllib.error.HTTPError as error:
        if error.code != 302 or not path.endswith("/logs"):
            raise
        location = error.headers["Location"]
        if not location.startswith("https://"):
            raise ValueError("Invalid log transport") from None
        with urllib.request.urlopen(location, timeout=45) as response:
            return read_complete(response)


def query(provenance: dict) -> dict:
    expected = {
        "repository": REPO,
        "original_run_id": ORIGINAL_RUN,
        "original_job_id": ORIGINAL_JOB,
        "original_source_sha": ORIGINAL_SHA,
        "submission_id": SUBMISSION,
    }
    if provenance != expected:
        raise ValueError("Original provenance did not match")
    key_id, issuer, encoded = (os.environ[name] for name in APPLE_ENV)
    if not re.fullmatch(r"[A-Za-z0-9]{10,}", key_id):
        raise ValueError("Missing Apple key identity")
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", issuer):
        raise ValueError("Missing Apple issuer identity")
    private_key = base64.b64decode("".join(encoded.split()), validate=True)
    if not private_key.startswith(b"-----BEGIN PRIVATE KEY-----"):
        raise ValueError("Invalid Apple private key encoding")
    child_env = {
        key: value
        for key, value in os.environ.items()
        if key not in (*APPLE_ENV, "GH_TOKEN", "GITHUB_TOKEN")
    }
    with tempfile.TemporaryDirectory(prefix="original-notary-") as directory:
        key = Path(directory) / "AuthKey.p8"
        descriptor = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(private_key)
        result = subprocess.run(
            [
                "xcrun",
                "notarytool",
                "info",
                SUBMISSION,
                "--key",
                str(key),
                "--key-id",
                key_id,
                "--issuer",
                issuer,
                "--output-format",
                "json",
            ],
            env=child_env,
            capture_output=True,
            timeout=120,
            check=False,
        )
        if result.returncode:
            raise ValueError("Original Apple status query failed; status remains unknown")
        info = json.loads(result.stdout)
    if info.get("id") != SUBMISSION or info.get("status") not in (
        "Accepted",
        "Invalid",
        "Rejected",
        "In Progress",
    ):
        raise ValueError("Apple returned an unverified identity or status")
    return {
        **expected,
        "source_sha": os.environ["GITHUB_SHA"],
        "run_id": os.environ["GITHUB_RUN_ID"],
        "run_attempt": os.environ["GITHUB_RUN_ATTEMPT"],
        "status": info["status"],
        "query_only": True,
        "artifact_recovered": False,
        "release_accepted": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("verify-origin", "query"))
    parser.add_argument("--provenance", type=Path, required=True)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    if (
        os.environ.get("GITHUB_REPOSITORY") != REPO
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
    ):
        raise ValueError("Original submission readback requires the owning main branch")
    if args.operation == "verify-origin":
        proof = verify_origin(
            json.loads(github_get(f"runs/{ORIGINAL_RUN}")),
            json.loads(github_get(f"jobs/{ORIGINAL_JOB}")),
            github_get(f"jobs/{ORIGINAL_JOB}/logs").decode(errors="strict"),
        )
        args.provenance.write_text(json.dumps(proof) + "\n")
        args.provenance.chmod(0o600)
    else:
        receipt = query(json.loads(args.provenance.read_text()))
        if args.receipt is None:
            raise ValueError("Missing receipt destination")
        args.receipt.write_text(json.dumps(receipt, sort_keys=True) + "\n")
        print("Original Apple submission status: " + receipt["status"])
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        # Neither raw Apple responses, signed log URLs nor credential diagnostics
        # belong in public workflow logs.
        print("Original Apple readback failed; submission status is unverified")
        raise SystemExit(1) from None
