"""macOS bundle launching, process observation and accessibility permission probe."""

from __future__ import annotations

import ctypes
import ctypes.util
import platform
import re
import shutil
import subprocess

BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.-]{1,127}$")


class MacDriver:
    name = "mac"

    def is_available(self) -> bool:
        return platform.system() == "Darwin" and bool(
            shutil.which("open") and shutil.which("osascript")
        )

    def accessibility_trusted(self) -> bool:
        """当前进程是否已获「辅助功能」授权（只查询，不弹系统授权框）。"""
        path = ctypes.util.find_library("ApplicationServices")
        if not path:
            return False
        try:
            probe = ctypes.cdll.LoadLibrary(path).AXIsProcessTrusted
            # AXIsProcessTrusted returns a one-byte Boolean. The default c_int
            # return can include unspecified upper bits on arm64.
            probe.argtypes = []
            probe.restype = ctypes.c_bool
            return probe()
        except (OSError, AttributeError):
            return False

    def _run(self, *argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(argv, capture_output=True, text=True, timeout=15, check=False)

    def open_app(self, bundle_id: str) -> dict:
        done = self._run("open", "-b", bundle_id)
        return {"success": done.returncode == 0, "error": done.stderr.strip()[:300] or None}

    def is_running(self, bundle_id: str) -> bool:
        done = self._run("osascript", "-e", f'application id "{bundle_id}" is running')
        if done.returncode != 0 or done.stdout.strip() not in {"true", "false"}:
            raise OSError("无法确认 macOS 应用运行状态")
        return done.stdout.strip() == "true"
