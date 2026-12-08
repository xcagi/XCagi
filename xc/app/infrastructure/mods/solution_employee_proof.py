"""Retain and independently check the signed archive for an approved employee installation."""

import os
import shutil
import tempfile
from pathlib import Path

from .employee_registry import _same_install, get_employee_registry
from .install_receipts import _state_dir
from .management.paths import trusted_child_path
from .package import ModPackage
from .package_signing import verify_signed_package_bytes


def retain_employee_archive(archive: Path, item: dict) -> None:
    root = Path(get_employee_registry().mods_root)
    state = _state_dir(root, item["package_id"])
    fd, temporary = tempfile.mkstemp(dir=state)
    try:
        with os.fdopen(fd, "wb") as target, archive.open("rb") as source:
            shutil.copyfileobj(source, target)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, state / ("employee-" + item["sha256"] + ".zip"))
    finally:
        Path(temporary).unlink(missing_ok=True)


def verified_employee_manifest(item: dict) -> dict | None:
    from app.mod_sdk.tenant_employee_packs import tenant_owned_pack_ids

    registry = get_employee_registry()
    pid = item["package_id"]
    if pid not in tenant_owned_pack_ids():
        return None
    root = Path(registry.mods_root)
    directory = root / ".install-receipts" / pid
    archive = directory / ("employee-" + item["sha256"] + ".zip")
    target_parent = trusted_child_path(str(root), "_employees", directory=True)
    target = trusted_child_path(target_parent, pid, directory=True) if target_parent else None
    if not target or not archive.is_file() or archive.resolve() != archive:
        return None
    package = verify_signed_package_bytes(archive.read_bytes())
    manifest = package["manifest"]
    if (package["package_sha256"], manifest["id"], manifest["version"]) != (
        item["sha256"],
        pid,
        item["version"],
    ):
        return None
    with tempfile.TemporaryDirectory() as temporary:
        source, _ = ModPackage.extract_package(str(archive), temporary, verify_signature=True)
        if not _same_install(Path(source), Path(target), pid, item["version"], True):
            return None
    return manifest
