"""Own downloaded/uploaded archives and dispatch one verified artifact installation."""

from __future__ import annotations

import dataclasses
import hashlib
import logging
import os
import re
import tempfile
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import HTTPException, UploadFile

from app.application.mod_store.projection import safe_text
from app.application.mod_store.protocols import (
    CatalogDownload,
    EmployeePackWriter,
    FoundationInstall,
    JsonGet,
    ModPackageWriter,
)
from app.application.mod_store.schemas import ModStoreInstallResult
from app.infrastructure.mods.artifact_constants import ARTIFACT_BUNDLE, ARTIFACT_EMPLOYEE_PACK
from app.utils.operational_errors import RECOVERABLE_ERRORS

_SAFE_DOWNLOAD_PATH_RE = re.compile(
    r"/(?:api/market/catalog/\d+|(?:v1/)?packages/[^/]+/[^/]+)/download\Z"
)


def safe_catalog_download_path(raw: object) -> str:
    """Allow only relative catalog/market download paths (no scheme/host/traversal)."""
    text = str(raw or "").strip()
    if not text or not text.startswith("/") or text.startswith("//"):
        return ""
    parsed = urlsplit(text)
    if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment:
        return ""
    path = parsed.path
    if ".." in path.split("/") or not _SAFE_DOWNLOAD_PATH_RE.fullmatch(path):
        return ""
    return path


@dataclass
class PackageFiles:
    source: str
    normalized: str


class PackageInstaller:
    def __init__(
        self,
        *,
        get_json: JsonGet,
        download: CatalogDownload,
        normalize_catalog: Callable[[str], str],
        normalize_upload: Callable[[str], str],
        artifact: Callable[[str], str],
        mods: Callable[[], ModPackageWriter],
        employees: Callable[[], EmployeePackWriter],
        foundation: FoundationInstall,
        logger: logging.Logger,
        max_upload_bytes: int = 100 * 1024 * 1024,
        resolve_market_item: Callable[[str, str], Awaitable[dict | None]] | None = None,
    ) -> None:
        self._get_json = get_json
        self._download = download
        self._resolve_market_item = resolve_market_item
        self._normalize_catalog = normalize_catalog
        self._normalize_upload = normalize_upload
        self._artifact = artifact
        self._mods = mods
        self._employees = employees
        self._foundation = foundation
        self._logger = logger
        self._max_upload_bytes = max_upload_bytes

    @contextmanager
    def _temporary_package(self, prefix: str) -> Iterator[PackageFiles]:
        temporary = tempfile.NamedTemporaryFile(prefix=prefix, suffix=".zip", delete=False)
        files = PackageFiles(temporary.name, temporary.name)
        try:
            temporary.close()
            yield files
        finally:
            for path in {files.source, files.normalized}:
                try:
                    if path and os.path.exists(path):
                        os.unlink(path)
                except OSError:
                    self._logger.warning("无法删除临时 Mod 包: %s", path)

    def _install(
        self, path: str, *, verify_signature: bool, activate: bool, owner_scope: str = ""
    ) -> ModStoreInstallResult:
        artifact = self._artifact(path)
        if artifact == ARTIFACT_EMPLOYEE_PACK:
            ok, message = self._employees().install_from_package(
                path, verify_signature=verify_signature, reuse_identical=True
            )
            if ok:
                try:
                    self._mark_tenant_owned(path)
                except (OSError, ValueError):
                    self._logger.warning("mark tenant owned employee pack failed", exc_info=True)
                    return ModStoreInstallResult(
                        success=False,
                        message="员工包已注册，归属记录未能核实。请修复本机存储后重试安装。",
                        data={"registered": True, "ownership_status": "unconfirmed"},
                    )
            return ModStoreInstallResult(success=bool(ok), message=message, data=None)
        ok, message, metadata = self._mods().install_mod_package(
            path, verify_signature=verify_signature, activate=activate, owner_scope=owner_scope
        )
        if ok and activate and verify_signature and metadata and artifact != ARTIFACT_BUNDLE:
            from app.application.tools.mod_tool_registry import mount_installed_queries

            if not mount_installed_queries(metadata):
                return ModStoreInstallResult(
                    success=False, message="模块已安装，但查询接口未能挂载。"
                )
        if ok and artifact == ARTIFACT_BUNDLE:
            message = f"{message}。本次只安装组合包清单，未展开成员。"
        data = (
            dataclasses.asdict(metadata)
            if metadata and dataclasses.is_dataclass(metadata)
            else None
        )
        return ModStoreInstallResult(success=bool(ok), message=message, data=data)

    def _mark_tenant_owned(self, package_path: str) -> None:
        """商店安装成功的员工包记为本机租户自有员工，企业端才可见。"""
        from app.infrastructure.mods.artifact_package import peek_manifest_from_zip
        from app.mod_sdk.tenant_employee_packs import mark_tenant_owned_pack

        manifest = peek_manifest_from_zip(package_path)
        mark_tenant_owned_pack(str(manifest.get("id") or ""))

    async def from_catalog(
        self,
        pkg_id: str,
        version: str,
        activate: bool = True,
        *,
        authorization: str = "",
        download_path: str = "",
        expected_sha256: str = "",
    ) -> ModStoreInstallResult:
        from app.mod_sdk.host_foundation import (
            install_aux_employee_pack_from_repo_seed,
            is_aux_employee_pack_mod_id,
            is_host_foundation_employee_pack,
        )

        if is_host_foundation_employee_pack(pkg_id):
            return await self._foundation(edition=None)
        if is_aux_employee_pack_mod_id(pkg_id):
            ok, message = install_aux_employee_pack_from_repo_seed(pkg_id, activate=activate)
            if ok:
                return ModStoreInstallResult(success=True, message=message, data={"id": pkg_id})
            self._logger.info("aux employee seed install failed; trying catalog")
        if not pkg_id:
            raise HTTPException(status_code=400, detail="缺少 pkg_id")
        headers = {"Authorization": authorization} if authorization else None
        download_path = safe_catalog_download_path(download_path)
        market_item: dict | None = None
        if not download_path and self._resolve_market_item is not None:
            try:
                market_item = await self._resolve_market_item(pkg_id, version)
            except RECOVERABLE_ERRORS:
                self._logger.warning("market catalog lookup failed for %s", pkg_id, exc_info=True)
                market_item = None
        market_version = (
            safe_text(market_item.get("version")) if isinstance(market_item, dict) else ""
        )
        if not version and not download_path:
            if market_version:
                version = market_version
            else:
                versions = await self._get_json(
                    f"/packages/by-id/{quote(pkg_id, safe='')}/versions", headers=headers
                )
                rows = versions.get("versions") or []
                if isinstance(rows, list) and rows:
                    first = rows[0]
                    version = (
                        safe_text(first.get("version"))
                        if isinstance(first, dict)
                        else safe_text(first)
                    )
        if not version and not download_path:
            raise HTTPException(status_code=400, detail="缺少 version")
        legacy_path = f"/packages/{quote(pkg_id, safe='')}/{quote(version, safe='')}/download"
        market_path = ""
        if not download_path and isinstance(market_item, dict):
            catalog_id = market_item.get("id")
            if isinstance(catalog_id, int) and not isinstance(catalog_id, bool) and catalog_id > 0:
                market_path = f"/api/market/catalog/{catalog_id}/download"
        with self._temporary_package("xcagi-mod-") as files:
            if download_path:
                await self._download(download_path, Path(files.source), headers=headers)
            elif market_path:
                # 市场目录是 AI 市场的真实上架来源；旧包库只作为兼容回退。
                try:
                    await self._download(market_path, Path(files.source), headers=headers)
                except HTTPException as market_error:
                    try:
                        await self._download(legacy_path, Path(files.source), headers=headers)
                    except HTTPException as legacy_error:
                        raise self._market_download_error(market_error, legacy_error) from legacy_error
            else:
                await self._download(legacy_path, Path(files.source), headers=headers)
            expected = str(expected_sha256 or "").strip().lower()
            if expected:
                actual = hashlib.sha256(Path(files.source).read_bytes()).hexdigest()
                if actual != expected:
                    raise HTTPException(
                        status_code=502,
                        detail=f"远端 Mod 包摘要不一致：expected={expected} actual={actual}",
                    )
            files.normalized = self._normalize_catalog(files.source)
            # 市场包（含员工包）一律验签，不再接受安装请求关闭签名校验。
            return self._install(files.normalized, verify_signature=True, activate=activate)

    def _market_download_error(
        self, market_error: HTTPException, legacy_error: HTTPException
    ) -> HTTPException:
        detail = str(market_error.detail or market_error)
        fallback = str(legacy_error.detail or legacy_error)
        if market_error.status_code in (401, 403) or " 401:" in detail or " 403:" in detail:
            detail = f"{detail}（请先登录修茈市场账号后重试）"
        return HTTPException(
            status_code=502, detail=f"市场包下载失败：{detail}；旧包库回退也失败：{fallback}"
        )

    async def from_solution(
        self, item: dict, authorization: str, authorize: Callable[[dict], Awaitable[str]]
    ) -> ModStoreInstallResult:
        """Install exactly the signed archive approved in the redeemed solution."""
        from app.infrastructure.mods.package_signing import verify_signed_package_bytes
        from app.infrastructure.mods.solution_employee_proof import retain_employee_archive

        pkg_id, version = item["package_id"], item["version"]
        private = item["kind"] == "custom"
        path = (
            f"/v1/mod-sync/export-zip/{quote(pkg_id, safe='')}" if private else
            f"/packages/{quote(pkg_id, safe='')}/{quote(version, safe='')}/download"
        )
        with self._temporary_package("xcagi-solution-") as files:
            archive = Path(files.source)
            headers = await self._download(path, archive, headers={"Authorization": authorization})
            if private and (
                not isinstance(headers, dict)
                or headers.get("x-artifact-sha256") != item["sha256"]
                or headers.get("x-artifact-version") != version
            ):
                raise ValueError("定制发布版本已变化")
            package = verify_signed_package_bytes(archive.read_bytes())
            manifest = package["manifest"]
            if (
                package["package_sha256"] != item["sha256"]
                or manifest.get("id") != pkg_id or manifest.get("version") != version
            ):
                raise ValueError("签名安装包与已核销清单不符")
            artifact = self._artifact(files.source)
            if artifact == ARTIFACT_BUNDLE or (
                (artifact == ARTIFACT_EMPLOYEE_PACK) != (item["kind"] == "employee")
                and item["kind"] != "foundation"
            ):
                raise ValueError("安装包类型与已核销清单不符")
            owner = await authorize(manifest)
            result = self._install(files.source, verify_signature=True, activate=True, owner_scope=owner)
            if result.success and artifact == ARTIFACT_EMPLOYEE_PACK:
                retain_employee_archive(archive, item)
            return result

    async def upload(
        self,
        file: UploadFile,
        activate: bool,
        *,
        owner_scope: str = "",
        owner_scope_check: Callable[[], str] | None = None,
    ) -> ModStoreInstallResult:
        closed = False
        try:
            if not (file.filename or "").lower().endswith((".xcmod", ".xcemp", ".zip")):
                raise HTTPException(status_code=400, detail="仅支持 .xcmod、.xcemp 或 .zip 格式的扩展包")
            with self._temporary_package("xcagi-upload-") as files:
                total_size = 0
                with open(files.source, "wb") as target:
                    while chunk := await file.read(65536):
                        total_size += len(chunk)
                        if total_size > self._max_upload_bytes:
                            raise HTTPException(
                                status_code=413,
                                detail=f"文件过大（>{self._max_upload_bytes // (1024 * 1024)}MB）",
                            )
                        target.write(chunk)
                if total_size == 0:
                    raise HTTPException(status_code=400, detail="上传文件为空")
                try:
                    await file.close()
                finally:
                    closed = True
                files.normalized = self._normalize_upload(files.source)
                if owner_scope_check is not None and owner_scope_check() != owner_scope:
                    raise HTTPException(status_code=403, detail="上传期间工作区归属已变更")
                return self._install(
                    files.normalized,
                    verify_signature=True,
                    activate=activate,
                    owner_scope=owner_scope,
                )
        finally:
            if not closed:
                await file.close()
