"""Private binding persistence, legacy migration and identity-checked updates."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.application.desktop_relay.protocols import (
    JsonObject,
    ReadConfig,
    RelayBinding,
    WriteConfig,
)


@dataclass(frozen=True)
class ConfigurationPorts:
    path: Callable[[], Path]
    legacy_path: Callable[[], Path]
    migration_done: Callable[[], bool]
    mark_migrated: Callable[[], None]
    read_config: ReadConfig
    write_config: WriteConfig
    base_url: Callable[[], str]


class RelayConfigStore:
    def __init__(self, ports: ConfigurationPorts, logger: logging.Logger) -> None:
        self.ports = ports
        self.logger = logger
        self._lock = threading.RLock()

    def _load(self, path: Path) -> JsonObject | None:
        """读取单个配置；空文件、半截 JSON 和符号链接都返回 None。"""
        try:
            if not path.is_file() or path.is_symlink():
                return None
            os.chmod(path, 0o600)
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return None

    def read(self) -> JsonObject:
        with self._lock:
            path = self.ports.path()
            data = self._load(path)
            if data is not None:
                return data
            if not path.exists() and not path.is_symlink():
                return {}
            # 旧版非原子写入可能把主文件截成 0 字节。用最近一次完整备份自愈，
            # 避免一次异常退出就永久丢失配对身份。
            backup = path.with_name(path.name + ".bak")
            recovered = self._load(backup)
            if recovered is not None:
                self.logger.warning("mobile relay desktop config recovered from backup: %s", backup)
                try:
                    self.write(recovered)
                except OSError:
                    self.logger.warning("mobile relay desktop config restore failed", exc_info=True)
                return recovered
            if path.is_file() or path.is_symlink():
                self.logger.warning("mobile relay desktop config is unreadable: %s", path)
            return {}

    def _write_atomic(self, path: Path, text: str) -> None:
        """同目录临时文件 + fsync + os.replace，读者看不到被截断的文件。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=path.parent,
                prefix=".mobile_relay_",
                delete=False,
            ) as stream:
                temp_path = Path(stream.name)
                stream.write(text)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temp_path, 0o600)
            os.replace(temp_path, path)
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

    def write(self, data: JsonObject) -> None:
        with self._lock:
            path = self.ports.path()
            payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
            # 同绑定才能回退。新绑定发布前必须清除不相容的旧备份；
            # 清理失败直接阻断写入，不能在主文件损坏后复活上一身份。
            backup = path.with_name(path.name + ".bak")
            base_url = self.ports.base_url()
            binding = RelayBinding.from_config(data, base_url)
            current = self._load(path)
            if current is not None and RelayBinding.from_config(current, base_url) == binding:
                self._write_atomic(backup, json.dumps(current, ensure_ascii=False, indent=2) + "\n")
            else:
                saved = self._load(backup)
                if saved is None or RelayBinding.from_config(saved, base_url) != binding:
                    backup.unlink(missing_ok=True)
            self._write_atomic(path, payload)

    def update_if_current(self, expected: RelayBinding, changes: JsonObject) -> JsonObject | None:
        """Apply a response only while its full binding still owns this file."""
        return self._apply_if_current(expected, changes, replace=False)

    def replace_if_current(self, expected: RelayBinding, changes: JsonObject) -> JsonObject | None:
        return self._apply_if_current(expected, changes, replace=True)

    def _apply_if_current(
        self, expected: RelayBinding, changes: JsonObject, *, replace: bool
    ) -> JsonObject | None:
        with self._lock:
            current = self.ports.read_config()
            if RelayBinding.from_config(current, self.ports.base_url()) != expected:
                return None
            updated = dict(changes) if replace else {**current, **changes}
            if updated != current:
                self.ports.write_config(updated)
            return updated

    def update_receipt(
        self,
        expected: RelayBinding,
        task_id: str,
        previous: JsonObject | None,
        receipt: JsonObject | None,
    ) -> bool:
        """Compare and update a single original receipt under the binding's existing lock."""
        return task_id in self.update_receipts(expected, {task_id: (previous, receipt)})

    def update_receipts(
        self,
        expected: RelayBinding,
        changes: dict[str, tuple[JsonObject | None, JsonObject | None]],
    ) -> set[str]:
        """Apply matching original rows in one write; never overwrite a concurrent update."""
        if not changes:
            return set()
        with self._lock:
            current = self.ports.read_config()
            if RelayBinding.from_config(current, self.ports.base_url()) != expected:
                return set()
            rows = current.get("pending_result_receipts")
            if rows is not None and not isinstance(rows, dict):
                return set()
            receipts = dict(rows or {})
            applied = set()
            for task_id, (previous, receipt) in changes.items():
                if receipts.get(task_id) != previous:
                    continue
                if receipt is None:
                    receipts.pop(task_id, None)
                else:
                    receipts[task_id] = receipt
                applied.add(task_id)
            if applied:
                self.ports.write_config({**current, "pending_result_receipts": receipts})
            return applied

    def migrate_legacy_once(self) -> None:
        with self._lock:
            if self.ports.migration_done():
                return
            self.ports.mark_migrated()
            path, legacy_path = self.ports.path(), self.ports.legacy_path()
            marker = path.with_name(path.name + ".migrated")
            try:
                if marker.exists() or marker.is_symlink():
                    return
                if legacy_path.is_symlink():
                    raise OSError("legacy relay config symlink rejected")
                if path.resolve() == legacy_path.resolve():
                    return
                if path.is_file():
                    self._write_atomic(marker, "1\n")
                    return
                if not legacy_path.is_file():
                    return
                path.parent.mkdir(parents=True, exist_ok=True)
                os.chmod(legacy_path, 0o600)
                legacy = json.loads(legacy_path.read_text(encoding="utf-8"))
                if not isinstance(legacy, dict):
                    raise ValueError("legacy relay config must be an object")
                self.ports.write_config(legacy)
                self._write_atomic(marker, "1\n")
                self.logger.info("迁移历史云中继配对凭证 %s -> %s", legacy_path, path)
            except (OSError, ValueError):
                self.logger.warning("云中继配对凭证迁移失败", exc_info=True)
