"""Reuse the current checkout's host package trust for customer delivery artifacts."""

from __future__ import annotations

import sys
from importlib.util import find_spec
from pathlib import Path
from typing import Any, cast
from zipfile import BadZipFile


def verify_delivery_package(raw: bytes) -> dict[str, Any]:
    host = Path(__file__).resolve().parents[3] / "xc"
    verifier = host / "app/infrastructure/mods/package_signing.py"
    if not verifier.is_file():
        raise RuntimeError("宿主签名校验组件不可用，不能交付未经验证的产物")
    if str(host) not in sys.path:
        sys.path.insert(0, str(host))
    app_spec = find_spec("app")
    if (
        not app_spec
        or not app_spec.origin
        or Path(app_spec.origin).resolve() != host / "app/__init__.py"
    ):
        raise RuntimeError("交付签名校验必须使用本仓的宿主组件")

    from app.infrastructure.mods import package_signing
    from app.infrastructure.mods.package import ModSignatureError

    if Path(package_signing.__file__).resolve() != verifier:
        raise RuntimeError("签名校验组件来源与本仓不符")
    try:
        return cast(dict[str, Any], package_signing.verify_signed_package_bytes(raw))
    except (ModSignatureError, BadZipFile) as exc:
        raise ValueError(str(exc)) from exc
