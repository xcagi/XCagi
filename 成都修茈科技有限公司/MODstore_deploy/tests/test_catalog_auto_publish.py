from __future__ import annotations

import hashlib
import io
import json
import threading
import uuid
import zipfile
from pathlib import Path

import pytest

from modstore_server.catalog_store import package_manifest_alignment_errors
from modstore_server.employee_config_v2 import validate_v2_config
from modstore_server.host_foundation_pack import is_host_foundation_pack


@pytest.fixture
def signing_key(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "xc"))
    from app.infrastructure.mods import trusted_keys
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    path = tmp_path / "synthetic-private.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setattr(
        trusted_keys,
        "TRUSTED_MOD_PUBLIC_KEYS_PEM",
        (
            key.public_key()
            .public_bytes(
                serialization.Encoding.PEM,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            .decode(),
        ),
    )
    monkeypatch.delenv("XCAGI_MOD_PUBLIC_KEY", raising=False)
    return path


def _package(
    pkg_id: str,
    version: str = "1.0.0",
    *,
    signing_key: Path,
    commerce: dict | None = None,
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {
                    "id": pkg_id,
                    "name": "Automated Listing",
                    "version": version,
                    "artifact": "mod",
                    "public_listing": True,
                    "backend": {"entry": "blueprints", "init": "mod_init"},
                    "frontend": {"routes": "routes"},
                    **({"commerce": commerce} if commerce is not None else {}),
                }
            ),
        )
        archive.writestr("backend/blueprints.py", "# route\n")
        archive.writestr("backend/mod_init.py", "def mod_init(): pass\n")
        archive.writestr("frontend/routes.js", "export default []\n")
    from app.infrastructure.mods.package_signing import sign_members

    with zipfile.ZipFile(io.BytesIO(buf.getvalue())) as archive:
        members = [(name, archive.read(name)) for name in archive.namelist()]
        manifest = json.loads(archive.read("manifest.json"))
    with zipfile.ZipFile(buf, "a") as archive:
        archive.writestr("META-INF/signature.json", sign_members(members, manifest, signing_key))
    return buf.getvalue()


async def _review_pass(*_args, **_kwargs):
    return {
        "ok": True,
        "dimensions": {"security_and_size": {"score": 100, "reasons": []}},
        "functional_tests": [{"name": "manifest", "ok": True}],
        "summary": {"average": 100, "pass": True},
    }


def test_auto_publish_is_public_verified_and_idempotent(
    client, monkeypatch, tmp_path, signing_key
) -> None:
    pkg_id = f"auto-listing-{uuid.uuid4().hex[:12]}"
    raw = _package(pkg_id, signing_key=signing_key)
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("MODSTORE_CATALOG_UPLOAD_TOKEN", "catalog-token-ordinary")
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_TOKEN", "auto-token-dedicated")
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_REPOSITORY", "owner/repo")
    monkeypatch.setattr(
        "modstore_server.package_sandbox_audit.run_package_audit_async", _review_pass
    )
    monkeypatch.setattr(
        "modstore_server.api.catalog_public_routes.insert_embedding",
        lambda **_kwargs: "",
    )
    metadata = {
        "id": pkg_id,
        "version": "1.0.0",
        "name": "Automated Listing",
        "artifact": "mod",
        "public_listing": True,
        "automation_provenance": {
            "source_repository": "owner/repo",
            "source_sha": "a" * 40,
            "workflow_run_id": "123",
            "package_sha256": digest,
        },
    }

    def upload(token: str):
        return client.post(
            "/v1/packages",
            headers={"Authorization": f"Bearer {token}"},
            data={"metadata": json.dumps(metadata)},
            files={"file": (f"{pkg_id}-1.0.0.xcmod", raw, "application/zip")},
        )

    forbidden = upload("catalog-token-ordinary")
    assert forbidden.status_code == 403

    internal_metadata = dict(metadata)
    internal_metadata.update({"id": "site-content-editor", "artifact": "employee_pack"})
    internal_metadata["automation_provenance"] = {
        **metadata["automation_provenance"],
        "package_sha256": digest,
    }
    internal = client.post(
        "/v1/packages",
        headers={"Authorization": "Bearer auto-token-dedicated"},
        data={"metadata": json.dumps(internal_metadata)},
        files={"file": ("site-content-editor-1.0.0.xcemp", raw, "application/zip")},
    )
    assert internal.status_code == 403
    assert "编制内" in internal.text

    first = upload("auto-token-dedicated")
    assert first.status_code == 200, first.text
    assert first.json()["idempotent"] is False
    assert first.json()["review"]["summary"]["pass"] is True
    market = client.get("/api/market/catalog", params={"q": pkg_id, "limit": 200})
    assert market.status_code == 200, market.text
    matches = [x for x in market.json()["items"] if x["pkg_id"] == pkg_id]
    assert len(matches) == 1
    detail = client.get(f"/v1/packages/{pkg_id}/1.0.0")
    assert detail.json()["sha256"] == digest
    download = client.get(f"/v1/packages/{pkg_id}/1.0.0/download")
    assert hashlib.sha256(download.content).hexdigest() == digest

    second = upload("auto-token-dedicated")
    assert second.status_code == 200, second.text
    assert second.json()["idempotent"] is True

    archive = tmp_path / "catalog" / "files" / detail.json()["stored_filename"]
    original_index = (archive.parent.parent / "packages.json").read_bytes()
    archive.write_bytes(b"corrupted release package")
    assert upload("auto-token-dedicated").status_code == 409
    assert archive.read_bytes() == b"corrupted release package"
    assert client.get("/api/market/catalog", params={"q": pkg_id}).json() == {
        "items": [],
        "total": 0,
    }
    assert client.get(f"/api/market/catalog/{matches[0]['id']}").status_code == 404
    assert client.get("/v1/index.json").json()["packages"] == []
    assert client.get(f"/v1/packages/{pkg_id}/1.0.0").status_code == 404
    assert client.get("/v1/packages", params={"q": pkg_id}).json()["total"] == 0
    assert client.get(f"/v1/packages/by-id/{pkg_id}/versions").json()["versions"] == []
    assert client.get(f"/v1/packages/{pkg_id}/1.0.0/download").status_code == 404
    archive.unlink()
    assert upload("auto-token-dedicated").status_code == 409
    assert not archive.exists()
    assert (archive.parent.parent / "packages.json").read_bytes() == original_index
    assert client.get("/api/market/catalog", params={"q": pkg_id}).json()["total"] == 0

    # A withdrawal between checking the reviewed upload and updating SQL must win.
    from modstore_server import catalog_store
    from modstore_server.api import catalog_public_routes
    from modstore_server.models import CatalogItem, get_session_factory

    archive.write_bytes(raw)
    sync = catalog_public_routes._upsert_market_listing

    def withdraw_then_sync(saved, *, public_listing):
        assert catalog_store.remove_package(pkg_id, "1.0.0", remove_files=False) == 1
        with get_session_factory()() as db:
            item = db.query(CatalogItem).filter_by(pkg_id=pkg_id).one()
            item.is_public = False
            item.compliance_status = "delisted"
            db.commit()
        return sync(saved, public_listing=public_listing)

    monkeypatch.setattr(catalog_public_routes, "_upsert_market_listing", withdraw_then_sync)
    assert upload("auto-token-dedicated").status_code == 409
    with get_session_factory()() as db:
        item = db.query(CatalogItem).filter_by(pkg_id=pkg_id).one()
        assert not item.is_public and item.compliance_status == "delisted"
    assert archive.read_bytes() == raw


def test_unlisted_upload_and_draft_remain_private_on_every_v1_read(
    client, monkeypatch, tmp_path, signing_key
) -> None:
    from modstore_server.catalog_store import append_package
    from modstore_server.models import CatalogItem, get_session_factory

    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("MODSTORE_CATALOG_UPLOAD_TOKEN", "ordinary-test-token")
    monkeypatch.setattr(
        "modstore_server.package_sandbox_audit.run_package_audit_async", _review_pass
    )
    monkeypatch.setattr(
        "modstore_server.api.catalog_public_routes.insert_embedding",
        lambda **_kwargs: "",
    )
    pkg_id = f"unlisted-{uuid.uuid4().hex[:10]}"
    raw = _package(pkg_id, signing_key=signing_key)
    uploaded = client.post(
        "/v1/packages",
        headers={"Authorization": "Bearer ordinary-test-token"},
        data={"metadata": json.dumps({"id": pkg_id, "version": "1.0.0", "artifact": "mod"})},
        files={"file": ("unlisted.xcmod", raw, "application/zip")},
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["package"]["public_listing"] is False
    draft_id = f"draft-{uuid.uuid4().hex[:10]}"
    source = tmp_path / "draft.xcmod"
    source.write_bytes(b"draft bytes")
    append_package(
        {
            "id": draft_id,
            "version": "draft-1.0.0",
            "release_channel": "draft",
            "public_listing": True,
        },
        source,
    )
    with get_session_factory()() as db:
        db.add(
            CatalogItem(
                pkg_id=draft_id,
                version="draft-1.0.0",
                name="Draft",
                is_public=True,
                compliance_status="approved",
            )
        )
        db.commit()
    for hidden_id, version in ((pkg_id, "1.0.0"), (draft_id, "draft-1.0.0")):
        assert client.get("/v1/packages", params={"q": hidden_id}).json()["total"] == 0
        assert client.get(f"/v1/packages/{hidden_id}/{version}").status_code == 404
        assert client.get(f"/v1/packages/by-id/{hidden_id}/versions").json()["versions"] == []
        assert client.get(f"/v1/packages/{hidden_id}/{version}/download").status_code == 404
    assert client.get("/v1/index.json").json()["packages"] == []


def test_publication_survives_vector_outage_and_idempotent_retry_recovers(
    client, monkeypatch, tmp_path, signing_key
) -> None:
    pkg_id = f"vector-outage-{uuid.uuid4().hex[:12]}"
    raw = _package(pkg_id, signing_key=signing_key)
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_TOKEN", "auto-token-dedicated")
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_REPOSITORY", "owner/repo")
    monkeypatch.setattr(
        "modstore_server.package_sandbox_audit.run_package_audit_async", _review_pass
    )

    attempts: list[str] = []

    def unavailable_index(**_kwargs):
        attempts.append("failed")
        raise TimeoutError("embedding provider unavailable")

    monkeypatch.setattr(
        "modstore_server.api.catalog_public_routes.insert_embedding",
        unavailable_index,
    )
    metadata = {
        "id": pkg_id,
        "version": "1.0.0",
        "name": "Vector Outage",
        "artifact": "mod",
        "public_listing": True,
        "automation_provenance": {
            "source_repository": "owner/repo",
            "source_sha": "b" * 40,
            "workflow_run_id": "456",
            "package_sha256": digest,
        },
    }

    def upload():
        return client.post(
            "/v1/packages",
            headers={"Authorization": "Bearer auto-token-dedicated"},
            data={"metadata": json.dumps(metadata)},
            files={"file": (f"{pkg_id}-1.0.0.xcmod", raw, "application/zip")},
        )

    first = upload()
    assert first.status_code == 200, first.text
    assert first.json()["idempotent"] is False
    assert first.json()["semantic_indexed"] is False
    assert attempts == ["failed"]
    assert client.get(f"/v1/packages/{pkg_id}/1.0.0").json()["sha256"] == digest

    monkeypatch.setattr(
        "modstore_server.api.catalog_public_routes.insert_embedding",
        lambda **_kwargs: attempts.append("recovered"),
    )
    second = upload()
    assert second.status_code == 200, second.text
    assert second.json()["idempotent"] is True
    assert second.json()["semantic_indexed"] is True
    assert attempts == ["failed", "recovered"]


def test_publication_bounds_slow_vector_index(client, monkeypatch, tmp_path, signing_key) -> None:
    pkg_id = f"vector-slow-{uuid.uuid4().hex[:12]}"
    raw = _package(pkg_id, signing_key=signing_key)
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_TOKEN", "auto-token-dedicated")
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_REPOSITORY", "owner/repo")
    monkeypatch.setenv("MODSTORE_CATALOG_INDEX_TIMEOUT_SECONDS", "0.05")
    monkeypatch.setattr(
        "modstore_server.package_sandbox_audit.run_package_audit_async", _review_pass
    )

    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    attempts: list[str] = []

    def slow_index(**_kwargs):
        attempts.append("started")
        started.set()
        release.wait(timeout=2)
        finished.set()
        return "indexed-late"

    monkeypatch.setattr(
        "modstore_server.api.catalog_public_routes.insert_embedding",
        slow_index,
    )
    metadata = {
        "id": pkg_id,
        "version": "1.0.0",
        "name": "Slow Vector Provider",
        "artifact": "mod",
        "public_listing": True,
        "automation_provenance": {
            "source_repository": "owner/repo",
            "source_sha": "c" * 40,
            "workflow_run_id": "789",
            "package_sha256": digest,
        },
    }

    response = client.post(
        "/v1/packages",
        headers={"Authorization": "Bearer auto-token-dedicated"},
        data={"metadata": json.dumps(metadata)},
        files={"file": (f"{pkg_id}-1.0.0.xcmod", raw, "application/zip")},
    )

    assert started.is_set()
    assert response.status_code == 200, response.text
    assert response.json()["semantic_indexed"] is False
    assert client.get(f"/v1/packages/{pkg_id}/1.0.0").json()["sha256"] == digest

    second_id = f"vector-concurrent-{uuid.uuid4().hex[:12]}"
    second_raw = _package(second_id, signing_key=signing_key)
    second_metadata = dict(metadata)
    second_metadata["id"] = second_id
    second_metadata["automation_provenance"] = {
        **metadata["automation_provenance"],
        "package_sha256": hashlib.sha256(second_raw).hexdigest(),
    }
    concurrent = client.post(
        "/v1/packages",
        headers={"Authorization": "Bearer auto-token-dedicated"},
        data={"metadata": json.dumps(second_metadata)},
        files={"file": (f"{second_id}-1.0.0.xcmod", second_raw, "application/zip")},
    )
    assert concurrent.status_code == 200, concurrent.text
    assert concurrent.json()["semantic_indexed"] is False
    assert attempts == ["started"]

    release.set()
    assert finished.wait(timeout=1)


def test_direct_python_employee_does_not_require_workflow_heart() -> None:
    config = {
        "identity": {"id": "direct", "name": "Direct", "version": "1.0.0"},
        "collaboration": {"workflow": {"workflow_id": 0}},
        "actions": {"handlers": ["direct_python"], "direct_python": {}},
    }
    assert validate_v2_config(config, require_workflow_heart=True) == []


def test_host_foundation_is_the_only_workflow_heart_exempt_bundle() -> None:
    assert is_host_foundation_pack("xcagi-host-foundation-employee")
    assert not is_host_foundation_pack("word-full-read-employee")
    assert not is_host_foundation_pack("xcagi-workflow-employee-label-print")


@pytest.fixture
def foundation_manifest_bytes():
    source = (
        Path(__file__).resolve().parents[3]
        / "xc/mods/_employees/xcagi-host-foundation-employee/manifest.json"
    )
    return source.read_bytes()


def test_real_host_foundation_keeps_sandbox_validation_and_signed_bytes(
    client, monkeypatch, tmp_path, signing_key, foundation_manifest_bytes
):
    from app.infrastructure.mods.package_signing import sign_members

    from modstore_server.api import catalog_public_routes

    manifest = json.loads(foundation_manifest_bytes)
    assert manifest["id"] == "xcagi-host-foundation-employee"
    assert manifest["employee"]["id"] == "host_foundation"
    members = [("manifest.json", foundation_manifest_bytes)]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(*members[0])
        archive.writestr("META-INF/signature.json", sign_members(members, manifest, signing_key))
    raw = buf.getvalue()
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_TOKEN", "auto-token-dedicated")
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_REPOSITORY", "owner/repo")
    monkeypatch.setattr(catalog_public_routes, "insert_embedding", lambda **_: "")
    calls = []

    def validate(config, **kwargs):
        assert kwargs["require_workflow_sandbox"] is True
        errors = validate_v2_config(config, **kwargs)
        assert errors == []
        calls.append((kwargs["require_workflow_heart"], kwargs["require_workflow_sandbox"]))
        return errors

    monkeypatch.setattr(catalog_public_routes, "validate_v2_config", validate)
    metadata = {
        **manifest,
        "automation_provenance": {
            "source_repository": "owner/repo",
            "source_sha": "a" * 40,
            "workflow_run_id": "123",
            "package_sha256": digest,
        },
    }
    for retry in (False, True):
        response = client.post(
            "/v1/packages",
            headers={"Authorization": "Bearer auto-token-dedicated"},
            data={"metadata": json.dumps(metadata)},
            files={"file": ("foundation.xcemp", raw, "application/zip")},
        )
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["idempotent"] is retry
        assert result["review"]["summary"]["pass"] is True
        assert result["package"]["version"] == manifest["version"]
        assert result["package"]["sha256"] == digest
        archive = tmp_path / "catalog/files" / result["package"]["stored_filename"]
        assert archive.read_bytes() == raw
        with zipfile.ZipFile(archive) as stored:
            assert stored.read("manifest.json") == foundation_manifest_bytes
    assert calls == [(False, True), (False, True)]


@pytest.mark.parametrize("pkg_id", ["xcagi-host-foundation-employee", "word-full-read-employee"])
def test_employee_upload_keeps_current_workflow_sandbox_gate(client, monkeypatch, tmp_path, pkg_id):
    from modstore_server.models import User, Workflow, get_session_factory

    with get_session_factory()() as db:
        owner = User(
            username=uuid.uuid4().hex,
            email=f"{uuid.uuid4().hex}@test.local",
            password_hash="fixture",
        )
        db.add(owner)
        db.flush()
        workflow = Workflow(user_id=owner.id, name="review-pending-workflow")
        db.add(workflow)
        db.flush()
        workflow_id = workflow.id
        db.commit()
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("MODSTORE_CATALOG_UPLOAD_TOKEN", "catalog-token-ordinary")
    metadata = {
        "id": pkg_id,
        "version": "1.0.0",
        "artifact": "employee_pack",
        "employee_config_v2": {
            "identity": {"id": pkg_id, "name": "Pending workflow", "version": "1.0.0"},
            "collaboration": {"workflow": {"workflow_id": workflow_id}},
        },
    }
    response = client.post(
        "/v1/packages",
        headers={"Authorization": "Bearer catalog-token-ordinary"},
        data={"metadata": json.dumps(metadata)},
        files={"file": ("pending.xcemp", b"", "application/zip")},
    )
    assert response.status_code == 400, response.text
    assert "尚未通过沙箱测试" in response.text
    assert not (tmp_path / "catalog/packages.json").exists()


@pytest.mark.parametrize(
    "case,error",
    [
        ("canonical", None),
        ("record_id", "metadata.id="),
        ("manifest_id", "metadata.id="),
        ("employee_id", "employee.id="),
        ("version", "metadata.version="),
        ("marker", "employee.id="),
        ("artifact", "employee.id="),
        ("workflow_id", "workflow_employees[0].id="),
        ("ordinary_alias", "employee.id="),
        ("ordinary_equal", None),
    ],
)
def test_foundation_alias_preserves_other_manifest_identity_checks(
    tmp_path, foundation_manifest_bytes, case, error
):
    manifest = json.loads(foundation_manifest_bytes)
    record = {key: manifest[key] for key in ("id", "version", "artifact")}
    if case == "record_id":
        record["id"] = "ordinary-employee"
    elif case == "manifest_id":
        manifest["id"] = "ordinary-employee"
    elif case == "employee_id":
        manifest["employee"]["id"] = "other-employee"
    elif case == "version":
        record["version"] = "different-version"
    elif case == "marker":
        manifest["config"]["host_foundation_pack"] = False
    elif case == "artifact":
        manifest["artifact"] = "mod"
    elif case == "workflow_id":
        manifest["workflow_employees"] = [{"id": "other-employee"}]
    elif case.startswith("ordinary_"):
        record["id"] = manifest["id"] = "ordinary-employee"
        if case == "ordinary_equal":
            manifest["employee"]["id"] = record["id"]
    package = tmp_path / "identity.xcemp"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
    before = package.read_bytes()
    errors = package_manifest_alignment_errors(record, package)
    assert package.read_bytes() == before
    if error is None:
        assert errors == []
    else:
        assert any(error in message for message in errors)


def test_root_manifest_is_valid_for_employee_alignment(tmp_path) -> None:
    package = tmp_path / "employee.xcemp"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {
                    "id": "employee",
                    "version": "1.0.0",
                    "artifact": "employee_pack",
                }
            ),
        )
    assert (
        package_manifest_alignment_errors(
            {"id": "employee", "version": "1.0.0", "artifact": "employee_pack"},
            package,
        )
        == []
    )


def test_public_upload_is_immutable_and_old_retry_cannot_downgrade_market(
    client, monkeypatch, tmp_path, signing_key
):
    from modstore_server.catalog_store import get_package

    pkg_id = f"immutable-api-{uuid.uuid4().hex[:12]}"
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_TOKEN", "auto-test")
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_REPOSITORY", "owner/repo")
    monkeypatch.setattr(
        "modstore_server.package_sandbox_audit.run_package_audit_async", _review_pass
    )
    monkeypatch.setattr(
        "modstore_server.api.catalog_public_routes.insert_embedding",
        lambda **_kwargs: "",
    )

    def upload(raw, version="1.0.0", sha="a"):
        metadata = {
            "id": pkg_id,
            "version": version,
            "artifact": "mod",
            "public_listing": True,
            "automation_provenance": {
                "source_repository": "owner/repo",
                "source_sha": sha * 40,
                "workflow_run_id": "123",
                "package_sha256": hashlib.sha256(raw).hexdigest(),
            },
        }
        return client.post(
            "/v1/packages",
            headers={"Authorization": "Bearer auto-test"},
            data={"metadata": json.dumps(metadata)},
            files={"file": ("package.xcmod", raw, "application/zip")},
        )

    raw = _package(pkg_id, signing_key=signing_key)
    first = upload(raw)
    assert first.status_code == 200, first.text
    altered = io.BytesIO(raw)
    with zipfile.ZipFile(altered, "a") as archive:
        archive.writestr("new-source.py", "changed")
    refused = upload(altered.getvalue(), sha="b")
    assert refused.status_code == 409, refused.text
    assert client.get(f"/v1/packages/{pkg_id}/1.0.0/download").content == raw
    newer = upload(_package(pkg_id, "1.2.0", signing_key=signing_key), "1.2.0", "c")
    assert newer.status_code == 200, newer.text
    stale = upload(_package(pkg_id, "1.1.0", signing_key=signing_key), "1.1.0", "d")
    assert stale.status_code == 409, stale.text
    retry = upload(raw, sha="e")
    assert retry.status_code == 200 and retry.json()["idempotent"]
    assert get_package(pkg_id, "1.0.0")["automation_provenance"]["source_sha"] == "a" * 40
    market = client.get("/api/market/catalog", params={"q": pkg_id, "limit": 200})
    assert [row["version"] for row in market.json()["items"] if row["pkg_id"] == pkg_id] == [
        "1.2.0"
    ]


@pytest.mark.parametrize(
    "classification",
    [
        {},
        {"public_listing": False},
        {"public_listing": True, "owner_user_id": 42},
        {"public_listing": True, "artifact": "customer_delivery_seed"},
        {"public_listing": True, "visibility": "private"},
    ],
)
def test_public_metadata_cannot_disguise_private_archive(
    client, monkeypatch, tmp_path, classification
):
    from modstore_server.catalog_store import load_store

    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_TOKEN", "auto-test")
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_REPOSITORY", "owner/repo")
    package = io.BytesIO()
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps({"id": "private-test", "version": "1.0.0", **classification}),
        )
    raw = package.getvalue()
    metadata = {
        "id": "private-test",
        "version": "1.0.0",
        "artifact": "mod",
        "public_listing": True,
        "automation_provenance": {
            "source_repository": "owner/repo",
            "source_sha": "a" * 40,
            "workflow_run_id": "1",
            "package_sha256": hashlib.sha256(raw).hexdigest(),
        },
    }
    response = client.post(
        "/v1/packages",
        headers={"Authorization": "Bearer auto-test"},
        data={"metadata": json.dumps(metadata)},
        files={"file": ("package.xcmod", raw, "application/zip")},
    )
    assert response.status_code == 403, response.text
    assert load_store()["packages"] == []


@pytest.mark.parametrize(
    "classification",
    [
        {"artifact": "customer_delivery_seed"},
        {"owner_user_id": 42},
        {"visibility": "private"},
        {"public_listing": False},
    ],
)
def test_existing_private_rows_are_not_publicly_readable(
    client, monkeypatch, tmp_path, classification
):
    from modstore_server.catalog_public_index import (
        package_row_eligible_for_public_index,
    )
    from modstore_server.catalog_store import append_package

    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    package = tmp_path / "private.xcmod"
    package.write_bytes(b"private customer bytes")
    saved = append_package(
        {"id": "private-existing", "version": "1.0.0", **classification}, package
    )
    assert not package_row_eligible_for_public_index(saved, public_pkg_ids={"private-existing"})
    assert client.get("/v1/packages/private-existing/1.0.0").status_code == 404
    assert client.get("/v1/packages/private-existing/1.0.0/download").status_code == 404
    assert client.get("/v1/packages/by-id/private-existing/versions").json()["versions"] == []
    assert client.get("/v1/packages").json()["packages"] == []


def test_public_unsigned_archive_is_rejected_even_with_valid_automation_token(
    client, monkeypatch, tmp_path
):
    from modstore_server.catalog_store import load_store

    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_TOKEN", "auto-test")
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_REPOSITORY", "owner/repo")
    monkeypatch.setenv("XCAGI_REQUIRE_SIGNED_MODS", "0")
    package = io.BytesIO()
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps({"id": "unsigned-public", "version": "1.0.0", "public_listing": True}),
        )
    raw = package.getvalue()
    metadata = {
        "id": "unsigned-public",
        "version": "1.0.0",
        "artifact": "mod",
        "public_listing": True,
        "automation_provenance": {
            "source_repository": "owner/repo",
            "source_sha": "a" * 40,
            "workflow_run_id": "1",
            "package_sha256": hashlib.sha256(raw).hexdigest(),
        },
    }
    response = client.post(
        "/v1/packages",
        headers={"Authorization": "Bearer auto-test"},
        data={"metadata": json.dumps(metadata)},
        files={"file": ("package.xcmod", raw, "application/zip")},
    )
    assert response.status_code == 400, response.text
    assert load_store()["packages"] == []


def test_auto_publish_repository_defaults_to_current_monorepo(monkeypatch):
    from fastapi import HTTPException

    from modstore_server.api.catalog_public_helpers import validated_automation_provenance

    monkeypatch.delenv("MODSTORE_AUTO_PUBLISH_REPOSITORY", raising=False)
    payload = {
        "source_repository": "xcagi/XCagi",
        "source_sha": "a" * 40,
        "workflow_run_id": "123",
        "package_sha256": "b" * 64,
    }
    assert validated_automation_provenance(payload, package_sha256="b" * 64) == payload
    with pytest.raises(HTTPException) as exc:
        validated_automation_provenance(
            {**payload, "source_repository": "42433422/XCMAX"}, package_sha256="b" * 64
        )
    assert exc.value.status_code == 403
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_REPOSITORY", "owner/repo")
    custom = {**payload, "source_repository": "owner/repo"}
    assert validated_automation_provenance(custom, package_sha256="b" * 64) == custom


@pytest.mark.parametrize("record_state", ["new_invalid", "legacy_invalid", "legacy_object"])
def test_public_industry_validation_preserves_immutable_source(
    client, monkeypatch, tmp_path, signing_key, record_state
):
    from modstore_server import catalog_store
    from modstore_server.models import CatalogItem, get_session_factory

    pkg_id = f"industry-api-{uuid.uuid4().hex[:12]}"
    raw = _package(pkg_id, signing_key=signing_key)
    digest = hashlib.sha256(raw).hexdigest()
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_TOKEN", "auto-test")
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_REPOSITORY", "owner/repo")
    monkeypatch.setattr(
        "modstore_server.package_sandbox_audit.run_package_audit_async", _review_pass
    )
    monkeypatch.setattr(
        "modstore_server.api.catalog_public_routes.insert_embedding", lambda **_kwargs: ""
    )
    metadata = {
        "id": pkg_id,
        "version": "1.0.0",
        "artifact": "mod",
        "industry": "行" * 65 if record_state == "new_invalid" else "考勤",
        "public_listing": True,
        "automation_provenance": {
            "source_repository": "owner/repo",
            "source_sha": "a" * 40,
            "workflow_run_id": "123",
            "package_sha256": digest,
        },
    }
    saved = None
    if record_state.startswith("legacy_"):
        source = tmp_path / "original.xcmod"
        source.write_bytes(raw)
        saved = catalog_store.append_package(
            {
                **metadata,
                "industry": (
                    {"id": "考勤", "description": "x" * 3205}
                    if record_state == "legacy_object"
                    else "行" * 65
                ),
                "review": {"summary": {"pass": True, "average": 100}},
            },
            source,
        )
    index = catalog_store.packages_path()
    before = index.read_bytes() if index.exists() else None
    files_before = {path.name: path.read_bytes() for path in catalog_store.files_dir().iterdir()}

    response = client.post(
        "/v1/packages",
        headers={"Authorization": "Bearer auto-test"},
        data={"metadata": json.dumps(metadata)},
        files={"file": ("package.xcmod", raw, "application/zip")},
    )
    assert response.status_code == (200 if record_state == "legacy_object" else 400), response.text
    assert (index.read_bytes() if index.exists() else None) == before
    assert {
        path.name: path.read_bytes() for path in catalog_store.files_dir().iterdir()
    } == files_before
    with get_session_factory()() as session:
        row = session.query(CatalogItem).filter_by(pkg_id=pkg_id).first()
        if record_state == "legacy_object":
            assert response.json()["idempotent"] is True
            assert response.json()["package"] == saved
            assert row is not None
            assert (
                row.version,
                row.sha256,
                row.industry,
                row.is_public,
                row.compliance_status,
            ) == ("1.0.0", digest, "考勤", True, "approved")
            assert catalog_store.get_package(pkg_id, "1.0.0") == saved
        else:
            assert "at most 64" in response.json()["detail"]
            assert row is None


def test_employee_promotion_rejects_industry_before_creating_release(client, monkeypatch, tmp_path):
    from modstore_server import catalog_store
    from modstore_server.models import CatalogItem, get_session_factory

    pkg_id = f"industry-promotion-{uuid.uuid4().hex[:12]}"
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("MODSTORE_CATALOG_UPLOAD_TOKEN", "promotion-test")
    original = catalog_store.append_package(
        {
            "id": pkg_id,
            "version": "draft-1.0.0",
            "artifact": "employee_pack",
            "industry": {"name": "行" * 65},
        },
        None,
    )
    before = catalog_store.packages_path().read_bytes()
    response = client.post(
        f"/v1/packages/{pkg_id}/promote",
        headers={"Authorization": "Bearer promotion-test"},
        json={"from_version": "draft-1.0.0"},
    )
    assert response.status_code == 400, response.text
    assert "at most 64" in response.json()["detail"]
    assert catalog_store.packages_path().read_bytes() == before
    assert catalog_store.list_versions(pkg_id) == [original]
    with get_session_factory()() as session:
        assert session.query(CatalogItem).filter_by(pkg_id=pkg_id).first() is None


@pytest.mark.parametrize(
    "submitted",
    [
        None,
        {"mode": "free"},
        {"mode": "paid", "price": 0},
        {"mode": "paid", "price": 20},
        {"mode": "paid", "price": True},
        [],
    ],
)
def test_public_signed_commerce_cannot_be_overridden(
    client, monkeypatch, tmp_path, signing_key, submitted
):
    from modstore_server.catalog_store import get_package
    from modstore_server.models import CatalogItem, get_session_factory

    pkg_id = f"auto-commerce-{uuid.uuid4().hex[:12]}"
    declared = {"mode": "paid", "price": 19.99}
    raw = _package(pkg_id, signing_key=signing_key, commerce=declared)
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_TOKEN", "auto-token-dedicated")
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_REPOSITORY", "owner/repo")
    monkeypatch.setattr(
        "modstore_server.package_sandbox_audit.run_package_audit_async", _review_pass
    )
    monkeypatch.setattr(
        "modstore_server.api.catalog_public_routes.insert_embedding", lambda **_: ""
    )
    metadata = {
        "id": pkg_id,
        "version": "1.0.0",
        "artifact": "mod",
        "public_listing": True,
        "automation_provenance": {
            "source_repository": "owner/repo",
            "source_sha": "a" * 40,
            "workflow_run_id": "123",
            "package_sha256": hashlib.sha256(raw).hexdigest(),
        },
    }
    if submitted is not None:
        metadata["commerce"] = submitted

    def upload():
        return client.post(
            "/v1/packages",
            headers={"Authorization": "Bearer auto-token-dedicated"},
            data={"metadata": json.dumps(metadata)},
            files={"file": (f"{pkg_id}-1.0.0.xcmod", raw, "application/zip")},
        )

    rejected = upload()
    assert rejected.status_code == 403, rejected.text
    assert "manifest.commerce" in rejected.text
    assert get_package(pkg_id, "1.0.0") is None
    with get_session_factory()() as db:
        assert db.query(CatalogItem).filter_by(pkg_id=pkg_id).first() is None

    metadata["commerce"] = declared
    accepted = upload()
    assert accepted.status_code == 200, accepted.text
    with get_session_factory()() as db:
        row = db.query(CatalogItem).filter_by(pkg_id=pkg_id).one()
        assert row.is_public and float(row.price) == 19.99
    repeated = upload()
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["idempotent"] is True


@pytest.mark.parametrize("late_registration", [False, True])
def test_public_signed_commerce_rejects_mismatched_existing_record(
    client, monkeypatch, tmp_path, signing_key, late_registration
):
    from modstore_server import catalog_store
    from modstore_server.api import catalog_public_routes
    from modstore_server.models import CatalogItem, get_session_factory

    pkg_id = f"auto-commerce-replay-{uuid.uuid4().hex[:12]}"
    declared = {"mode": "paid", "price": 19.99}
    raw = _package(pkg_id, signing_key=signing_key, commerce=declared)
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_TOKEN", "auto-token-dedicated")
    monkeypatch.setenv("MODSTORE_AUTO_PUBLISH_REPOSITORY", "owner/repo")
    monkeypatch.setattr(
        "modstore_server.package_sandbox_audit.run_package_audit_async", _review_pass
    )
    monkeypatch.setattr(
        "modstore_server.api.catalog_public_routes.insert_embedding", lambda **_: ""
    )
    metadata = {
        "id": pkg_id,
        "version": "1.0.0",
        "artifact": "mod",
        "public_listing": True,
        "commerce": declared,
        "automation_provenance": {
            "source_repository": "owner/repo",
            "source_sha": "a" * 40,
            "workflow_run_id": "123",
            "package_sha256": hashlib.sha256(raw).hexdigest(),
        },
    }
    archive = tmp_path / "historical.xcmod"
    archive.write_bytes(raw)
    catalog_store.append_package(
        {**metadata, "commerce": {"mode": "free"}, "review": {"summary": {"pass": True}}},
        archive,
    )
    before = catalog_store.packages_path().read_bytes()
    if late_registration:
        # A row registered after the initial read is still returned by append_package.
        monkeypatch.setattr(catalog_public_routes, "get_package", lambda *_: None)
    rejected = client.post(
        "/v1/packages",
        headers={"Authorization": "Bearer auto-token-dedicated"},
        data={"metadata": json.dumps(metadata)},
        files={"file": (f"{pkg_id}-1.0.0.xcmod", raw, "application/zip")},
    )
    assert rejected.status_code == 409, rejected.text
    assert catalog_store.packages_path().read_bytes() == before
    with get_session_factory()() as db:
        assert db.query(CatalogItem).filter_by(pkg_id=pkg_id).first() is None
