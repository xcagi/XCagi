"""Publishing must never mutate reviewed employee archive bytes."""

from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile
from pathlib import Path

import pytest

from modstore_server.catalog_store import package_manifest_alignment_errors
from modstore_server.employee_config_v2 import validate_v2_config
from modstore_server.host_foundation_pack import is_host_foundation_pack
from tests.test_catalog_auto_publish import signing_key as signing_key


@pytest.mark.parametrize("entry", ["manifest.json", "employee-pack/manifest.json"])
def test_nested_employee_ids_rejected_without_rewriting_archive(tmp_path, entry):
    archive_path = tmp_path / "employee.xcemp"
    manifest = {
        "id": "published-pack",
        "version": "1.0.0",
        "employee": {"id": "unexpected-employee"},
        "workflow_employees": [{"id": "unexpected-workflow"}],
    }
    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(entry, json.dumps(manifest))
        archive.writestr("employee-pack/backend/entry.py", b"print('fixture')\n")
    original = archive_path.read_bytes()
    original_sha = hashlib.sha256(original).hexdigest()
    errors = package_manifest_alignment_errors(
        {"id": "published-pack", "version": "1.0.0", "artifact": "employee_pack"},
        archive_path,
    )
    assert any("employee.id=unexpected-employee" in error for error in errors)
    assert any("workflow_employees[0].id=unexpected-workflow" in error for error in errors)
    assert archive_path.read_bytes() == original
    assert hashlib.sha256(archive_path.read_bytes()).hexdigest() == original_sha
    assert sorted(path.name for path in tmp_path.iterdir()) == ["employee.xcemp"]


def test_aligned_employee_manifest_is_read_only_and_accepted(tmp_path):
    archive_path = tmp_path / "employee.xcemp"
    manifest = {
        "id": "employee",
        "version": "1.0.0",
        "employee": {"id": "employee"},
        "workflow_employees": [{"id": "employee"}],
    }
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
    original = archive_path.read_bytes()
    assert (
        package_manifest_alignment_errors(
            {"id": "employee", "version": "1.0.0", "artifact": "employee_pack"},
            archive_path,
        )
        == []
    )
    assert archive_path.read_bytes() == original


def test_wrong_package_identity_fails_closed_without_mutation(tmp_path):
    archive_path = tmp_path / "employee.xcemp"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"id": "other", "version": "1.0.0"}))
    original = archive_path.read_bytes()
    assert package_manifest_alignment_errors(
        {"id": "expected", "version": "1.0.0", "artifact": "employee_pack"},
        archive_path,
    )
    assert archive_path.read_bytes() == original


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
