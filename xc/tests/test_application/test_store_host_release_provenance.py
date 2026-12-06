"""Signed release identity for the host/store receipt contract."""

from __future__ import annotations

import base64
import hashlib
import importlib
from pathlib import Path

import httpx
import pytest
import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from scripts.dev.modstore_contract import STORE_RELATIVE_ROOT

HOST_SHA = "c" * 40


@pytest.fixture
def provenance(monkeypatch, tmp_path):
    root = Path(__file__).resolve().parents[3] / STORE_RELATIVE_ROOT
    monkeypatch.syspath_prepend(str(root))
    provider = importlib.import_module(
        "modstore_server.customer_issue_release_provenance"
    )
    assert Path(provider.__file__).resolve().is_relative_to(root)
    key = Ed25519PrivateKey.generate()
    pem = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    monkeypatch.setattr(provider, "UPDATE_PUBLIC_KEY", pem.decode())
    monkeypatch.setattr(provider, "_CACHE", {})
    archive = tmp_path / "verified" / "release.yml"
    monkeypatch.setattr(provider, "_archive_path", lambda sha: archive)
    monkeypatch.setenv("XCMAX_GITHUB_TOKEN", "test-only")
    manifest = yaml.safe_dump(
        {
            "productVersion": "1.0.0.8",
            "buildSha": HOST_SHA,
            "releaseId": "unit-release",
            "files": [
                {
                    "url": "release.zip",
                    "size": 7,
                    "sha512": base64.b64encode(
                        hashlib.sha512(b"payload").digest()
                    ).decode(),
                }
            ],
        }
    ).rstrip()
    signed = (
        manifest
        + "\nsignature: ed25519:"
        + base64.b64encode(key.sign(manifest.encode())).decode()
    )
    comparison = {"status": "behind", "merge_base_commit": {"sha": HOST_SHA}}
    state = {"feed": signed, "comparison": comparison}
    calls = []
    client = httpx.Client

    def respond(request):
        url = str(request.url)
        calls.append(url)
        assert "authorization" not in request.headers
        if url in provider._FEEDS:
            return httpx.Response(200, text=state["feed"])
        assert (
            url == f"https://api.github.com/repos/xcagi/XCagi/compare/main...{HOST_SHA}"
        )
        return httpx.Response(200, json=state["comparison"])

    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: client(transport=httpx.MockTransport(respond), **kw),
    )
    return provider, state, calls, archive


def test_signed_ancestor_can_reuse_verified_feed_if_network_feed_is_unavailable(
    provenance,
):
    provider, state, calls, archive = provenance
    first = provider.resolve_host_release(HOST_SHA)
    assert first is not None and first["git_sha"] == HOST_SHA
    assert archive.read_text() == state["feed"]
    provider._CACHE.clear()
    state["feed"] = ""
    calls.clear()
    assert provider.resolve_host_release(HOST_SHA) == first
    assert calls == [
        f"https://api.github.com/repos/xcagi/XCagi/compare/main...{HOST_SHA}"
    ]


@pytest.mark.parametrize(
    "reason", ["tampered_feed", "off_main", "wrong_ancestor", "malformed"]
)
def test_unverified_evidence_never_produces_running_release(provenance, reason):
    provider, state, calls, archive = provenance
    if reason == "tampered_feed":
        state["feed"] = state["feed"].replace("release.zip", "other.zip")
    elif reason == "off_main":
        state["comparison"]["status"] = "diverged"
    elif reason == "wrong_ancestor":
        state["comparison"]["merge_base_commit"]["sha"] = "a" * 40
    else:
        state["comparison"]["merge_base_commit"] = "malformed"
    assert provider.resolve_host_release(HOST_SHA) is None
    assert not provider._CACHE and not archive.exists()
    if reason == "tampered_feed":
        assert all(url in provider._FEEDS for url in calls)
