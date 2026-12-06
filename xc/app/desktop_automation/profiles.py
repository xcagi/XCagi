"""Registered desktop applications in the existing host profile file."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from filelock import FileLock

from app.desktop_automation.drivers import BUNDLE_ID_RE

_APP_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_SYSTEM_APPS = {
    "textedit": {"name": "文本编辑 TextEdit", "mac_bundle_id": "com.apple.TextEdit"},
    "finder": {"name": "访达 Finder", "mac_bundle_id": "com.apple.finder"},
    "calculator": {"name": "计算器 Calculator", "mac_bundle_id": "com.apple.calculator"},
}


def _default_path() -> Path:
    from app.utils.path_io.path_utils import get_data_dir

    return Path(get_data_dir()) / "desktop_automation_profiles.json"


class ProfileStoreUnavailable(OSError):
    """The existing profile file could not be read or updated safely."""


def _valid_entry(app_id: str, profile: Any) -> bool:
    if (
        not isinstance(profile, dict)
        or profile.get("app_id") != app_id
        or not _APP_ID_RE.fullmatch(app_id)
    ):
        return False
    bundle = profile.get("mac_bundle_id")
    return not bundle or (isinstance(bundle, str) and BUNDLE_ID_RE.fullmatch(bundle) is not None)


class ApplicationProfiles:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path or _default_path()

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            raise ProfileStoreUnavailable("无法读取应用档案") from exc
        if not isinstance(data, dict) or not all(
            _valid_entry(key, value) for key, value in data.items()
        ):
            raise ProfileStoreUnavailable("应用档案文件格式无效")
        return data

    def list_profiles(self) -> list[dict[str, Any]]:
        return [dict(v) for _k, v in sorted(self._profiles().items())]

    def _profiles(self) -> dict[str, dict[str, Any]]:
        profiles = {app_id: {"app_id": app_id, **app} for app_id, app in _SYSTEM_APPS.items()}
        profiles.update(self._load())
        return profiles

    def get_profile(self, app_id: str) -> dict[str, Any] | None:
        return self._profiles().get(app_id)

    def register_profile(self, profile: dict[str, Any]) -> dict[str, Any]:
        app_id = str(profile.get("app_id") or "").strip()
        bundle_id = str(profile.get("mac_bundle_id") or "").strip()
        if not _APP_ID_RE.fullmatch(app_id):
            return {"success": False, "error": "app_id 需为 1-64 位小写字母、数字、- 或 _"}
        if bundle_id and not BUNDLE_ID_RE.fullmatch(bundle_id):
            return {"success": False, "error": "mac_bundle_id 格式无效"}
        record = {
            "app_id": app_id,
            "name": str(profile.get("name") or app_id)[:128],
            "mac_bundle_id": bundle_id,
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with FileLock(str(self._path) + ".lock", timeout=5):
                profiles = self._load()
                profiles[app_id] = record
                with tempfile.TemporaryDirectory(dir=self._path.parent) as directory:
                    temporary = Path(directory) / self._path.name
                    with temporary.open("w", encoding="utf-8") as stream:
                        json.dump(profiles, stream, ensure_ascii=False, indent=2)
                        stream.flush()
                        os.fsync(stream.fileno())
                    temporary.replace(self._path)
        except OSError as exc:
            raise ProfileStoreUnavailable("应用档案无法保存") from exc
        return {"success": True, "profile": record}
