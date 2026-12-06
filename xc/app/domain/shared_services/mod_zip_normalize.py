"""Mod 安装包 zip 布局规范化（与 ``mod_store._normalize_package_zip`` 语义一致）。"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import zipfile


def normalize_package_zip_path(src: str) -> str:
    """Return a zip path compatible with ModManager.extract_package.

    The legacy installer expects manifest.json at zip root. Public Catalog
    artifacts may instead be wrapped as mod-id/manifest.json, so flatten that
    single top-level folder into a temporary zip.
    """
    if not zipfile.is_zipfile(src):
        return src
    with zipfile.ZipFile(src, "r") as zf:
        names = [n for n in zf.namelist() if n and not n.endswith("/")]
        # ModPackage supports the signed nested layout directly. Flattening it
        # changes signed member names and used to discard META-INF entirely.
        if "META-INF/signature.json" in names:
            return src
        if "manifest.json" in names:
            return src
        top_levels = {
            n.split("/", 1)[0] for n in names if "/" in n and n.split("/", 1)[0] != "META-INF"
        }
        if len(top_levels) != 1:
            return src
        root_name = next(iter(top_levels))
        if f"{root_name}/manifest.json" not in names:
            return src
        fd, normalized = tempfile.mkstemp(prefix="xcagi-mod-flat-", suffix=".zip")
        os.close(fd)
        returned = False
        try:
            with zipfile.ZipFile(normalized, "w", zipfile.ZIP_DEFLATED) as out:
                for info in zf.infolist():
                    if not info.filename.startswith(f"{root_name}/"):
                        continue
                    arc = info.filename[len(root_name) + 1 :]
                    if not arc:
                        continue
                    if info.is_dir():
                        out.writestr(arc, b"")
                        continue
                    with zf.open(info) as source, out.open(
                        arc, "w", force_zip64=info.file_size >= zipfile.ZIP64_LIMIT
                    ) as destination:
                        shutil.copyfileobj(source, destination, length=1024 * 1024)
            returned = True
            return normalized
        finally:
            if not returned:
                try:
                    os.unlink(normalized)
                except OSError:
                    logging.getLogger(__name__).warning(
                        "无法删除未完成的规范化 Mod 包: %s", normalized
                    )
