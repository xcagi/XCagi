"""Bundle retries and failures preserve preexisting signed extensions and their receipts."""

import json
import zipfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.infrastructure.mods import mod_manager
from app.infrastructure.mods.employee_registry import get_employee_registry
from app.infrastructure.mods.install_resolver import InstallResolver
from app.infrastructure.mods.package_signing import sign_members
from app.infrastructure.mods.registry import ModRegistry


@pytest.fixture
def bundle_library(tmp_path, monkeypatch):
    key = Ed25519PrivateKey.generate()
    key_file = tmp_path / "test-key.pem"
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setattr(
        "app.infrastructure.mods.trusted_keys.load_trusted_public_keys", lambda: [key.public_key()]
    )
    monkeypatch.setattr(
        "app.mod_sdk.employee_runtime.refresh_employee_pack_runtime", lambda *args: None
    )
    root = tmp_path / "mods"
    manager = mod_manager.ModManager(str(root))
    registry = ModRegistry()
    monkeypatch.setattr(mod_manager, "get_mod_registry", lambda: registry)
    monkeypatch.setattr("app.infrastructure.mods.registry.get_mod_registry", lambda: registry)
    monkeypatch.setattr("app.infrastructure.mods.install_resolver.get_mod_manager", lambda: manager)
    monkeypatch.setattr(manager, "all_mods_roots", lambda: [str(root)])
    resolver = InstallResolver()
    store = tmp_path / "store"
    store.mkdir()

    def archive(mid, version="1", payload=None, **fields):
        manifest = {"id": mid, "name": mid, "version": version, **fields}
        members = [("manifest.json", json.dumps(manifest).encode()), *(payload or {}).items()]
        path = store / f"{mid}-{version}.xcmod"
        with zipfile.ZipFile(path, "w") as out:
            for name, data in members:
                out.writestr(name, data)
            out.writestr("META-INF/signature.json", sign_members(members, manifest, key_file))
        return path

    def bundle(*members):
        package = archive(
            "bundle",
            artifact="bundle",
            bundle={"embeds": [m.name for m in members]},
            payload={m.name: m.read_bytes() for m in members},
        )
        return resolver.install_package_dispatch(str(package), str(store))

    return root, resolver, archive, bundle


def _files(root: Path):
    return {
        p.relative_to(root): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and p.name != ".state.lock"
    }


def test_same_verified_mod_and_employee_are_reused_without_writing(bundle_library):
    root, resolver, archive, bundle = bundle_library
    mod = archive("plugin")
    pack = archive("worker", artifact="employee_pack", employee={"id": "worker"})
    assert resolver.mm.install_mod_package(str(mod))[0]
    assert get_employee_registry(str(root)).install_from_package(str(pack))[0]
    before = _files(root)
    assert bundle(mod, pack)[0]
    assert _files(root) == before


@pytest.mark.parametrize("employee", [True, False])
def test_conflicting_existing_member_rejects_before_first_install(bundle_library, employee):
    root, resolver, archive, bundle = bundle_library
    kwargs = {"artifact": "employee_pack", "employee": {"id": "keep"}} if employee else {}
    old = archive("keep", **kwargs)
    new = archive("keep", "2", **kwargs)
    if employee:
        assert get_employee_registry(str(root)).install_from_package(str(old))[0]
    else:
        assert resolver.mm.install_mod_package(str(old))[0]
    before = _files(root)
    assert not bundle(archive("fresh"), new)[0]
    assert _files(root) == before


def test_late_failure_removes_fresh_mod_employee_and_receipts_only(bundle_library):
    root, resolver, archive, bundle = bundle_library
    keep = archive("keep")
    assert resolver.mm.install_mod_package(str(keep))[0]
    before = _files(root)
    fresh = archive("new-plugin")
    employee = archive("new-worker", artifact="employee_pack", employee={"id": "new-worker"})
    broken = archive("broken", dependencies=["missing"])
    assert not bundle(keep, fresh, employee, broken)[0]
    assert _files(root) == before
    assert resolver.mm.get_mod("keep") is not None
    assert resolver.mm.get_mod("new-plugin") is None


def test_contended_member_lock_keeps_every_package_unchanged(bundle_library):
    from concurrent.futures import ThreadPoolExecutor

    from app.infrastructure.mods.install_receipts import _state_dir
    from app.infrastructure.mods.state_lock import state_lock

    root, resolver, archive, bundle = bundle_library
    unrelated = archive("unrelated")
    first = archive("first")
    busy = archive("reserved")
    with state_lock(_state_dir(root, "reserved")), ThreadPoolExecutor() as pool:
        assert not pool.submit(bundle, first, busy).result(timeout=5)[0]
        assert pool.submit(resolver.mm.install_mod_package, str(unrelated)).result(timeout=5)[0]
    assert not (root / "first").exists()
    assert not (root / "reserved").exists()
    assert (root / "unrelated").is_dir()


def test_exception_during_plugin_init_cleans_up_installs(bundle_library):
    root, _, archive, bundle = bundle_library
    broken = archive(
        "broken",
        backend={"entry": "plugin", "init": "initialize"},
        payload={
            "backend/plugin.py": b"def initialize(): raise RuntimeError('fixture init error')"
        },
    )
    assert not bundle(archive("earlier"), broken)[0]
    assert not _files(root)


def test_reference_checks_declared_id_and_version_before_writing(bundle_library):
    root, resolver, archive, _ = bundle_library
    member = archive("member", "1")
    archive("member", "2")
    pinned = archive(
        "pinned", artifact="bundle", bundle={"contains": [{"ref": "member", "version": "1"}]}
    )
    assert resolver.install_package_dispatch(str(pinned), str(member.parent))[0]
    assert json.loads((root / "member" / "manifest.json").read_text())["version"] == "1"
    before = _files(root)
    other = archive("different")
    other.rename(member.parent / "wanted-1.xcmod")
    wrong = archive("wrong", artifact="bundle", bundle={"contains": [{"ref": "wanted"}]})
    assert not resolver.install_package_dispatch(str(wrong), str(member.parent))[0]
    assert _files(root) == before


def test_member_activation_honors_dependencies_even_if_listed_last(bundle_library):
    _, resolver, archive, bundle = bundle_library
    consumer = archive("consumer", dependencies=["provider"])
    provider = archive("provider")
    assert bundle(consumer, provider)[0]
    assert resolver.mm.get_mod("consumer") and resolver.mm.get_mod("provider")


@pytest.mark.asyncio
async def test_store_upload_reports_metadata_only_and_preserves_member_files(bundle_library):
    import logging
    from unittest.mock import AsyncMock

    from fastapi import UploadFile

    from app.fastapi_routes.mod_store.packages import PackageInstaller
    from app.infrastructure.mods.artifact_package import peek_artifact

    root, resolver, archive, _ = bundle_library
    package = archive("metadata-only", artifact="bundle", bundle={"contains": [{"ref": "member"}]})
    installer = PackageInstaller(
        get_json=AsyncMock(),
        download=AsyncMock(),
        normalize_catalog=lambda path: path,
        normalize_upload=lambda path: path,
        artifact=peek_artifact,
        mods=lambda: resolver.mm,
        employees=lambda: get_employee_registry(str(root)),
        foundation=AsyncMock(),
        logger=logging.getLogger(__name__),
    )
    with package.open("rb") as stream:
        result = await installer.upload(
            UploadFile(filename="bundle.zip", file=stream), activate=True
        )
    assert result.success
    assert "未展开成员" in result.message
    assert result.data["id"] == "metadata-only"
    assert (root / "metadata-only" / "manifest.json").is_file()
    assert not (root / "member").exists()
