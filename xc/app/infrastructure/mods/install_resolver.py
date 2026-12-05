"""按 artifact 分发安装；解析 bundle.embeds / bundle.contains（浅层顺序，无环校验）。"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from app.utils.operational_errors import BOUNDARY_ERRORS, RECOVERABLE_ERRORS

from .artifact_constants import (
    ARTIFACT_BUNDLE,
    ARTIFACT_EMPLOYEE_PACK,
    BUNDLE_MAX_DEPTH,
)
from .artifact_package import peek_artifact, peek_manifest_from_zip, validate_bundle_manifest
from .employee_registry import get_employee_registry
from .management.paths import is_package_directory_name
from .mod_manager import ModManager, get_mod_manager
from .package import ModPackage, ModPackageError, ModSignatureError
from .state_lock import reserve_bundle_member

logger = logging.getLogger(__name__)


def _find_package_in_store(store_dir: str, ref_id: str, version: str = "") -> str | None:
    if not store_dir or not os.path.isdir(store_dir):
        return None
    ref_id = ref_id.strip()
    best: str | None = None
    for name in sorted(os.listdir(store_dir)):
        if not (name.endswith(".xcmod") or name.endswith(".xcemp")):
            continue
        if name.startswith(ref_id + "-") or name.startswith(ref_id + "_"):
            p = os.path.join(store_dir, name)
            if os.path.isfile(p) and not os.path.islink(p):
                if version:
                    manifest = peek_manifest_from_zip(p)
                    if manifest.get("id") != ref_id or str(manifest.get("version")) != version:
                        continue
                best = p
    return best


class InstallResolver:
    """Install a leaf artifact, or preflight and expand a local bundle."""

    def __init__(self, mods_root: str | None = None):
        self.mm = ModManager(mods_root=mods_root) if mods_root else get_mod_manager()
        self.mods_root = self.mm.mods_root

    def _bundle_member_state(self, path: Path, manifest: dict) -> tuple[Path, bool]:
        from .artifact_constants import normalize_artifact
        from .install_receipts import read_verified_install
        from .package_signing import verify_signed_package_bytes

        root = Path(self.mods_root).resolve()
        mid = manifest["id"]
        if (
            not isinstance(mid, str)
            or not is_package_directory_name(mid)
            or mid.startswith((".", "_"))
        ):
            raise ValueError("非法组合包成员 ID")
        employee = normalize_artifact(manifest) == ARTIFACT_EMPLOYEE_PACK
        parent = root / "_employees" if employee else root
        target = parent / mid
        state = root / ".install-receipts" / mid
        if (
            parent.is_symlink()
            or target.is_symlink()
            or state.parent.is_symlink()
            or state.is_symlink()
        ):
            raise ValueError(f"组合包成员目录无效：{mid}")
        other_kind = root / mid if employee else root / "_employees" / mid
        if os.path.lexists(other_kind):
            raise ValueError(f"组合包成员 ID 与其他类型的安装冲突：{mid}")
        if employee and (manifest.get("config") or {}).get("host_foundation_pack"):
            raise ValueError(f"宿主基础员工包须单独安装：{mid}")
        if not target.exists() and (
            not state.exists()
            or (state.is_dir() and not any(p.name != ".state.lock" for p in state.iterdir()))
        ):
            if employee or not self.mm.get_mod(mid):
                return target, False
        if employee and target.is_dir():
            from .package import compute_directory_hash

            receipt_path = target / ".xcagi-install-receipt.json"
            if receipt_path.is_symlink():
                raise ValueError(f"组合包成员收据无效：{mid}")
            receipt = json.loads(receipt_path.read_text("utf-8"))
            signed = verify_signed_package_bytes(path.read_bytes())
            if (
                signed["manifest"] == manifest
                and receipt.get("pack_id") == mid
                and receipt.get("version") == manifest.get("version")
                and receipt.get("signature_verified") is True
                and receipt.get("content_sha256") == compute_directory_hash(str(target))
            ):
                files = signed["files_sha256"]
                entries = list(target.rglob("*"))
                if any(file.is_symlink() for file in entries):
                    raise ValueError(f"组合包成员目录无效：{mid}")
                actual = {
                    file.relative_to(target).as_posix(): hashlib.sha256(
                        file.read_bytes()
                    ).hexdigest()
                    for file in entries
                    if file.is_file()
                    and file.relative_to(target).as_posix()
                    not in {".xcagi-install-receipt.json", "META-INF/signature.json"}
                }
                if actual == files:
                    return target, True
        elif not employee and target.is_dir() and state.is_dir():
            receipt = read_verified_install(mid, mods_root=self.mods_root) or {}
            if (
                receipt.get("installed_root") == str(target)
                and not receipt.get("requires_restart")
                and not receipt.get("owner_scope")
                and receipt.get("package_sha256") == hashlib.sha256(path.read_bytes()).hexdigest()
            ):
                return target, True
        raise ValueError(f"组合包成员已有不同或无法核对的安装，请单独更新：{mid}")

    def _install_bundle(self, package_path, store_dir, verify_signature, activate, depth, rb):
        from .artifact_constants import normalize_artifact
        from .artifact_package import validate_employee_pack_manifest

        with tempfile.TemporaryDirectory(prefix="xcagi-bundle-") as scratch:
            members = {}

            def collect(
                path,
                store_dir,
                *,
                verify_signature,
                activate,
                depth,
                rollback_stack,
                expected_id=None,
                expected_version=None,
            ):
                work = Path(tempfile.mkdtemp(dir=scratch))
                archive = work / "member.zip"
                shutil.copyfile(path, archive)
                manifest = peek_manifest_from_zip(str(archive))
                if expected_id and manifest.get("id") != expected_id:
                    raise ValueError(f"组合包成员与声明的 ID 不一致：{expected_id}")
                if expected_version and str(manifest.get("version")) != expected_version:
                    raise ValueError(f"组合包成员与声明的版本不一致：{expected_version}")
                if normalize_artifact(manifest) == ARTIFACT_BUNDLE:
                    return self._install_bundle_zip(
                        str(archive),
                        store_dir,
                        verify_signature=verify_signature,
                        activate=activate,
                        depth=depth,
                        rollback_stack=rollback_stack,
                        member_dispatch=collect,
                    )
                _, manifest = ModPackage.extract_package(
                    str(archive), str(work / "inspect"), verify_signature=verify_signature
                )
                employee = normalize_artifact(manifest) == ARTIFACT_EMPLOYEE_PACK
                if employee:
                    errors = validate_employee_pack_manifest(manifest)
                    if errors:
                        raise ValueError("; ".join(errors))
                target, reused = self._bundle_member_state(archive, manifest)
                if any(other.name == target.name and other != target for other in members):
                    raise ValueError(f"组合包成员 ID 对应多种类型：{manifest['id']}")
                if target in members:
                    if archive.read_bytes() != members[target][0].read_bytes():
                        raise ValueError(f"组合包成员重复且内容不同：{manifest['id']}")
                else:
                    members[target] = (archive, manifest, employee, reused)
                return True, "", None

            result = self._install_bundle_zip(
                package_path,
                store_dir,
                verify_signature=verify_signature,
                activate=activate,
                depth=depth,
                rollback_stack=rb,
                member_dispatch=collect,
            )
            if not result[0]:
                return result
            from .install_receipts import _state_dir

            with ExitStack() as locks:
                try:
                    for mid in sorted({manifest["id"] for _, manifest, _, _ in members.values()}):
                        locks.enter_context(
                            reserve_bundle_member(_state_dir(Path(self.mods_root), mid))
                        )
                    to_activate = []
                    for target, (archive, manifest, employee, reused) in members.items():
                        _, exists = self._bundle_member_state(archive, manifest)
                        if exists:
                            continue
                        if reused:
                            raise ValueError(f"组合包成员安装状态已改变：{manifest['id']}")
                        if not employee:
                            rb.append(
                                (
                                    "receipt_dir",
                                    str(
                                        Path(self.mods_root) / ".install-receipts" / manifest["id"]
                                    ),
                                )
                            )
                        rb.append(("employee_dir" if employee else "mod_dir", str(target)))
                        if employee:
                            ok, message = get_employee_registry(
                                self.mods_root
                            ).install_from_package(str(archive), verify_signature=verify_signature)
                        else:
                            ok, message, _ = self.mm.install_mod_package(
                                str(archive), verify_signature=verify_signature, activate=False
                            )
                        if not ok:
                            raise ValueError(message)
                        if activate and not employee:
                            from .manifest import ModMetadata

                            to_activate.append(ModMetadata.from_dict(manifest))
                    from .management.lifecycle import _dependency_order

                    for mod in _dependency_order(to_activate):
                        if not self.mm.load_mod(mod.id):
                            raise ValueError(f"组合包成员加载失败：{mod.id}")
                    return True, "bundle 安装完成，已核对的已有成员保留原启用状态", None
                except BOUNDARY_ERRORS as exc:
                    # Plugin initialization may raise outside the host's operational errors.
                    errors = self._rollback(rb)
                    message = str(exc)
                    if errors:
                        message += "；仍需检查回滚：" + "，".join(errors)
                    return False, message, None

    def install_package_dispatch(
        self,
        package_path: str,
        store_dir: str,
        *,
        verify_signature: bool = True,
        activate: bool = True,
        depth: int = 0,
        rollback_stack: list[tuple[str, str]] | None = None,
    ) -> tuple[bool, str, Any]:
        """
        rollback_stack records only newly acquired paths for an enclosing installation.
        """
        rb = rollback_stack if rollback_stack is not None else []

        try:
            art = peek_artifact(package_path)
        except RECOVERABLE_ERRORS as e:
            return False, f"无法读取包：{e}", None

        if art == ARTIFACT_EMPLOYEE_PACK:
            reg = get_employee_registry(self.mods_root)
            pack_id = ""
            try:
                from .artifact_package import peek_manifest_from_zip

                pack_id = (peek_manifest_from_zip(package_path).get("id") or "").strip()
            except RECOVERABLE_ERRORS:
                pass
            target = os.path.join(self.mods_root, "_employees", pack_id)
            existed = os.path.lexists(target)
            ok, msg = reg.install_from_package(package_path, verify_signature=verify_signature)
            if ok and pack_id and not existed:
                rb.append(("employee_dir", os.path.join(self.mods_root, "_employees", pack_id)))
            if not ok:
                self._rollback(rb)
            return ok, msg, None

        if art == ARTIFACT_BUNDLE:
            return self._install_bundle(
                package_path, store_dir, verify_signature, activate, depth, rb
            )

        from .artifact_package import peek_manifest_from_zip

        try:
            mid = peek_manifest_from_zip(package_path).get("id")
        except RECOVERABLE_ERRORS:
            mid = None
        existed = isinstance(mid, str) and (
            os.path.lexists(os.path.join(self.mods_root, mid))
            or os.path.lexists(os.path.join(self.mods_root, ".install-receipts", mid))
        )
        ok, msg, meta = self.mm.install_mod_package(
            package_path,
            verify_signature=verify_signature,
            activate=activate,
        )
        if ok and not existed and meta and getattr(meta, "id", None):
            rb.append(("mod_dir", os.path.join(self.mods_root, meta.id)))
        if not ok:
            self._rollback(rb)
        return ok, msg, meta

    def _rollback(self, rb: list[tuple[str, str]]) -> list[str]:
        from .registry import get_mod_registry

        reg = get_mod_registry()
        failed = set()
        for kind, path in reversed(rb):
            try:
                if kind == "mod_dir" and path:
                    mid = os.path.basename(path.rstrip("/\\"))
                    if reg.get_mod_metadata(mid) or mid in self.mm._backend_entry_modules:
                        self.mm.unload_mod(mid)
                    if os.path.isdir(path):
                        shutil.rmtree(path)
                elif kind == "receipt_dir" and path and os.path.isdir(path):
                    if Path(path).name in failed:
                        continue
                    # Keep the inode locked by this bundle and every competing writer.
                    for child in Path(path).iterdir():
                        if child.name == ".state.lock":
                            continue
                        if child.is_dir() and not child.is_symlink():
                            shutil.rmtree(child)
                        else:
                            child.unlink()
                elif kind == "employee_dir" and path and os.path.isdir(path):
                    shutil.rmtree(path)
                    from app.mod_sdk.employee_runtime import refresh_employee_pack_runtime

                    refresh_employee_pack_runtime()
                logger.warning("install rollback: removed %s %s", kind, path)
            except BOUNDARY_ERRORS as e:
                failed.add(Path(path).name)
                logger.warning("rollback failed for %s: %s", path, e)
        rb.clear()
        return sorted(failed)

    def _install_bundle_zip(
        self,
        package_path: str,
        store_dir: str,
        *,
        verify_signature: bool,
        activate: bool,
        depth: int,
        rollback_stack: list[tuple[str, str]],
        member_dispatch=None,
    ) -> tuple[bool, str, Any]:
        dispatch = member_dispatch or self.install_package_dispatch
        if depth > BUNDLE_MAX_DEPTH:
            self._rollback(rollback_stack)
            return False, f"bundle 嵌套超过 {BUNDLE_MAX_DEPTH} 层", None
        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                extract_root, manifest = ModPackage.extract_package(
                    package_path, temp_dir, verify_signature=verify_signature
                )
                ve = validate_bundle_manifest(manifest, depth=depth)
                if ve:
                    self._rollback(rollback_stack)
                    return False, "; ".join(ve), None
                b = manifest.get("bundle") or {}
                embeds = b.get("embeds") if isinstance(b.get("embeds"), list) else []
                for rel in embeds or []:
                    rel = str(rel).strip().lstrip("/").replace("/", os.sep)
                    inner = os.path.join(extract_root, rel)
                    if not Path(inner).resolve().is_relative_to(
                        Path(extract_root).resolve()
                    ) or not os.path.isfile(inner):
                        self._rollback(rollback_stack)
                        return False, f"bundle 缺少嵌入文件：{rel}", None
                    ok, msg, meta = dispatch(
                        inner,
                        store_dir,
                        verify_signature=verify_signature,
                        activate=activate,
                        depth=depth + 1,
                        rollback_stack=rollback_stack,
                    )
                    if not ok:
                        self._rollback(rollback_stack)
                        return False, f"安装嵌入失败 ({rel}): {msg}", meta
                contains = b.get("contains") if isinstance(b.get("contains"), list) else []
                for item in contains or []:
                    if not isinstance(item, dict):
                        continue
                    ref = (item.get("ref") or "").strip()
                    if not ref:
                        continue
                    version = str(item.get("version") or "").strip()
                    path = (
                        _find_package_in_store(store_dir, ref, version)
                        if version
                        else _find_package_in_store(store_dir, ref)
                    )
                    if not path:
                        self._rollback(rollback_stack)
                        return False, f"商店目录中未找到 ref={ref} 的包", None
                    ok, msg, meta = dispatch(
                        path,
                        store_dir,
                        verify_signature=verify_signature,
                        activate=activate,
                        depth=depth + 1,
                        rollback_stack=rollback_stack,
                        **(
                            {"expected_id": ref, "expected_version": version}
                            if member_dispatch
                            else {}
                        ),
                    )
                    if not ok:
                        self._rollback(rollback_stack)
                        return False, f"安装成员失败 (ref={ref}): {msg}", meta
                return True, "bundle 安装完成", None
        except ModSignatureError as e:
            self._rollback(rollback_stack)
            return False, f"签名验证失败：{e}", None
        except ModPackageError as e:
            self._rollback(rollback_stack)
            return False, str(e), None
        except BOUNDARY_ERRORS as e:
            logger.exception("bundle install failed")
            self._rollback(rollback_stack)
            return False, str(e), None


def get_install_resolver() -> InstallResolver:
    return InstallResolver()
