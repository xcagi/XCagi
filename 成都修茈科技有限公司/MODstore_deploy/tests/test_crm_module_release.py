"""Optional system Mods pass store checks using reproducible, signed build outputs."""

import asyncio
import hashlib
import io
import json
import zipfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from modman.manifest_util import validate_manifest_dict
from modstore_server.catalog_publication_policy import require_public_manifest
from modstore_server.catalog_store import package_manifest_alignment_errors
from modstore_server.customer_delivery_package import verify_delivery_package
from modstore_server.enterprise_entitlements import assert_enterprise_assignable_mod_id
from modstore_server.package_sandbox_audit import run_package_audit_async

ROOT = Path(__file__).resolve().parents[3]
CRM = "xcagi-crm"
SUPPORT = "xcagi-crm-after-sales"
PLANNING = "xcagi-crm-sales-planning"


@pytest.mark.parametrize(
    "mid",
    (
        "xcagi-qms",
        "xcagi-bi",
        CRM,
        "xcagi-hrm",
        SUPPORT,
        PLANNING,
        "xcagi-pms",
        "xcagi-fms",
        "xcagi-oa",
        "xcagi-mes",
    ),
)
def test_signed_system_mod_release_candidate(mid, monkeypatch, tmp_path, client):
    monkeypatch.syspath_prepend(str(ROOT / "xc"))
    from app.infrastructure.mods import trusted_keys

    from scripts.build_mod import build_xcemp
    from scripts.dev.mod_publish_plan import public_source_filter
    from scripts.dev.publish_modstore import _metadata

    source = ROOT / "xc/mods/system" / mid
    manifest = json.loads((source / "manifest.json").read_text())
    assert assert_enterprise_assignable_mod_id(mid) == mid
    require_public_manifest(manifest)
    assert public_source_filter(ROOT)(source.relative_to(ROOT).as_posix(), manifest)
    key = Ed25519PrivateKey.generate()
    keyfile = tmp_path / "test-only.pem"
    keyfile.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setattr(trusted_keys, "load_trusted_public_keys", lambda: [key.public_key()])
    first, meta = build_xcemp(source, tmp_path / "one", sign=True, private_key=keyfile)
    second, _ = build_xcemp(source, tmp_path / "two", sign=True, private_key=keyfile)
    assert first.read_bytes() == second.read_bytes()
    assert package_manifest_alignment_errors(meta, first) == []
    verify_delivery_package(first.read_bytes())
    with zipfile.ZipFile(first) as package:
        assert package.read(f"backend/{manifest['backend']['entry']}.py")
        assert package.read(manifest["frontend"]["runtime"]["entry"])
    digest = hashlib.sha256(first.read_bytes()).hexdigest()
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_TOKEN", "test-only-token")
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_REPOSITORY", "fixture/crm")
    # No external embeddings or network; the review, SQL listing, hash check and
    # archive download go through the production HTTP handlers on a local TestClient.
    monkeypatch.setattr(
        "modstore_server.api.catalog_public_routes.insert_embedding", lambda **kw: ""
    )
    record = _metadata(
        manifest,
        package_sha256=digest,
        source_repository="fixture/crm",
        source_sha="a" * 40,
        workflow_run_id="123",
    )
    upload = client.post(
        "/v1/packages",
        headers={"Authorization": "Bearer test-only-token"},
        data={"metadata": json.dumps(record)},
        files={"file": (first.name, first.read_bytes(), "application/zip")},
    )
    assert upload.status_code == 200, upload.text
    review = upload.json()["review"]
    result = client.get("/api/market/catalog", params={"q": mid}).json()
    assert any(item["pkg_id"] == mid for item in result["items"])
    version_url = f"/v1/packages/{mid}/{manifest['version']}"
    assert client.get(version_url).json()["sha256"] == digest
    assert client.get(version_url + "/download").content == first.read_bytes()
    assert review["summary"]["pass"], review
    assert all(row["ok"] for row in review["functional_tests"] if not row.get("skipped")), review


@pytest.mark.parametrize(
    "property,value",
    [
        ("entry", "frontend/runtime/../outside.js"),
        ("sdk_version", 2),
        ("routes", [{"path": "/admin"}]),
        ("routes", []),
    ],
)
def test_runtime_release_requires_host_scoped_entry_and_routes(property, value):
    manifest = json.loads((ROOT / "xc/mods/system" / SUPPORT / "manifest.json").read_text())
    manifest["frontend"]["runtime"][property] = value
    assert validate_manifest_dict(manifest)


def test_store_review_rejects_runtime_without_compiled_entry():
    manifest = json.loads((ROOT / "xc/mods/system" / SUPPORT / "manifest.json").read_text())
    package = io.BytesIO()
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
    result = asyncio.run(run_package_audit_async(package.getvalue(), {"artifact": "mod"}))
    assert result["summary"]["pass"] is False
