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


def test_signed_employee_receipt_renewal_requires_original_payload(bundle_library):
    from app.application.employee_runtime.loader import verify_direct_python_pack_trust
    from app.infrastructure.mods.package_hashing import compute_directory_hash

    root, _, archive, bundle = bundle_library
    pack = archive(
        "worker",
        artifact="employee_pack",
        employee={"id": "worker"},
        payload={"a/logic.py": b"a", "b/logic.py": b"b"},
    )
    registry = get_employee_registry(str(root))
    assert registry.install_from_package(str(pack))[0]
    target = root / "_employees" / "worker"
    receipt_path = target / ".xcagi-install-receipt.json"
    receipt = json.loads(receipt_path.read_text("utf-8"))
    assert receipt["schema_version"] == 2
    assert verify_direct_python_pack_trust(target, allow_bundled=False)[0]
    # Reading alone must not renew a mismatched old receipt.
    legacy = dict(receipt, schema_version=1, content_sha256="0" * 64)
    receipt_path.write_text(json.dumps(legacy), encoding="utf-8")
    assert not verify_direct_python_pack_trust(target, allow_bundled=False)[0]
    assert json.loads(receipt_path.read_text("utf-8")) == legacy
    original_payload = (target / "a" / "logic.py").read_bytes()
    assert registry.install_from_package(str(pack), reuse_identical=True)[0]
    renewed = json.loads(receipt_path.read_text("utf-8"))
    assert renewed["schema_version"] == 2
    assert renewed["installed_at"] == legacy["installed_at"]
    assert renewed["content_sha256"] == compute_directory_hash(str(target), schema_version=2)
    assert (target / "a" / "logic.py").read_bytes() == original_payload
    assert verify_direct_python_pack_trust(target, allow_bundled=False)[0]
    assert bundle(pack)[0]
    (target / "a" / "logic.py").write_bytes(b"tampered")
    assert not verify_direct_python_pack_trust(target, allow_bundled=False)[0]
    assert not bundle(pack)[0]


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


@pytest.mark.asyncio
@pytest.mark.parametrize("entry", ["catalog", "mobile", "upload"])
async def test_employee_ownership_retry_reuses_signed_install(bundle_library, tmp_path, monkeypatch, entry):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.fastapi_routes import mod_store_routes as store
    from app.fastapi_routes.mobile_extensions import backends
    from app.fastapi_routes.mobile_extensions.routes_workspace import WorkspaceRoutes
    from app.fastapi_routes.mods_routes import get_mods_router
    from app.mod_sdk import tenant_employee_packs as ownership

    root, resolver, archive, _ = bundle_library
    pack = archive("test-worker", artifact="employee_pack", employee={"id": "worker"})
    record = tmp_path / "host-data" / "tenant_employee_packs.json"
    record.parent.write_text("unavailable")
    monkeypatch.setattr(ownership, "_record_path", lambda: record)
    monkeypatch.setattr(store, "_employee_registry", lambda: get_employee_registry(str(root)))
    monkeypatch.setattr(mod_manager, "get_mod_manager", lambda: resolver.mm)
    monkeypatch.setenv("XCAGI_REQUIRE_SIGNED_MODS", "1")

    async def download(path, target, **kwargs):
        target.write_bytes(pack.read_bytes())

    async def versions(path, **kwargs):
        return {"versions": ["1"]}

    monkeypatch.setattr(store, "catalog_download_to", download)
    monkeypatch.setattr(store, "catalog_get_json", versions)
    app = FastAPI()
    app.include_router(store.router, prefix="/api/mod-store")
    app.include_router(get_mods_router())
    mobile = WorkspaceRoutes(SimpleNamespace(install_mod=backends.install_mod), lambda: SimpleNamespace(account_tier="enterprise"))
    app.include_router(mobile.router, prefix="/api/mobile")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        async def install():
            if entry == "upload":
                response = await client.post("/api/mod-store/upload", files={"file": ("worker.xcemp", pack.read_bytes())})
            else:
                prefix = "/api/mobile/mod-store" if entry == "mobile" else "/api/mod-store"
                response = await client.post(prefix + "/install", json={"pkg_id": "test-worker", "version": "1"})
            response.raise_for_status()
            return response.json()

        async def owned():
            response = await client.get("/api/mods/")
            response.raise_for_status()
            return next(row["tenant_owned"] for row in response.json()["data"] if row["id"] == "test-worker")

        partial = await install()
        assert partial["success"] is False
        assert partial["data"] == {"registered": True, "ownership_status": "unconfirmed"}
        assert await owned() is False
        receipt = root / "_employees" / "test-worker" / ".xcagi-install-receipt.json"
        original = receipt.read_bytes()
        assert json.loads(original)["signature_verified"] is True

        record.parent.unlink()
        record.parent.mkdir()
        record.write_text('["existing-pack"]')
        assert (await install())["success"] is True
        assert receipt.read_bytes() == original
        assert await owned() is True
        assert json.loads(record.read_bytes()) == {"pack_ids": ["existing-pack", "test-worker"]}

        # Another approved artifact with the same ID and version is an update.
        archive("test-worker", payload={"instructions.txt": b"new"}, artifact="employee_pack", employee={"id": "worker"})
        assert (await install())["success"] is True
        assert (receipt.parent / "instructions.txt").read_text() == "new"


def test_ownership_record_preserves_corruption_and_concurrent_additions(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from app.mod_sdk import tenant_employee_packs as ownership

    record = tmp_path / "ownership.json"
    monkeypatch.setattr(ownership, "_record_path", lambda: record)
    record.write_text("damaged")
    with pytest.raises(ValueError):
        ownership.mark_tenant_owned_pack("valid")
    assert record.read_text() == "damaged"

    record.write_text('["existing"]')
    ids = {f"pack-{i}" for i in range(12)}
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(ownership.mark_tenant_owned_pack, ids))
    assert ownership.tenant_owned_pack_ids() == ids | {"existing"}

    with monkeypatch.context() as patch:
        patch.setattr(ownership, "write_receipt", lambda path, data: None)
        with pytest.raises(OSError, match="未能核实"):
            ownership.mark_tenant_owned_pack("missing")
    assert ownership.tenant_owned_pack_ids() == ids | {"existing"}
