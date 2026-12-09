"""附件工件的本地 JSON 存储（记录 + 明细行 + 索引）。

存储按 ``tenant/owner`` 分区：同一份文件内容被不同账号上传时各自保留记录，
不会互相覆盖；读改删都必须带服务端作用域，缺归属的旧记录默认不可读。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
import weakref
from _thread import LockType
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from app.application.attachment_artifacts.models import ArtifactRecord, ArtifactScope
from app.utils.process_lock import exclusive_file_lock
from app.utils.security.safe_download_path import (
    UnsafeDownloadPathError,
    resolve_under_allowed_dirs,
)

_ID_PATTERN = re.compile(r"^[0-9a-f]{8,64}$")
_SEGMENT_PATTERN = re.compile(r"[^0-9A-Za-z_.-]+")
_INDEX_NAME = "index.json"
_INDEX_VERSION = 1
_INDEX_LOCK_TIMEOUT_SECONDS = 30.0


# The weak mapping shares a fast in-process lock only while a partition is in use.
_partition_locks: weakref.WeakValueDictionary[Path, LockType] = weakref.WeakValueDictionary()
_partition_locks_guard = threading.Lock()


def _reset_partition_locks() -> None:
    global _partition_locks, _partition_locks_guard
    _partition_locks = weakref.WeakValueDictionary()
    _partition_locks_guard = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_partition_locks)


def _partition_lock(root: Path) -> LockType:
    key = root.resolve()
    with _partition_locks_guard:
        lock = _partition_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _partition_locks[key] = lock
        return lock


def _default_root() -> Path:
    # 复用仓库统一的数据目录解析（XCAGI_DATA_DIR / 桌面模式），不另造兜底目录。
    from app.utils.path_io.path_utils import get_app_data_dir

    return Path(get_app_data_dir()) / "artifacts"


def _segment(value: str) -> str:
    cleaned = _SEGMENT_PATTERN.sub("_", str(value or "").strip()).strip(".")
    return "" if cleaned in {"", ".", ".."} else cleaned


def _write_json(path: Path, payload: Any) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with tmp.open("x", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class ArtifactStore:
    """按作用域分区的工件存储；``scope`` 为空时只读且一律返回空。"""

    def __init__(
        self, data_dir: str | Path | None = None, *, scope: ArtifactScope | None = None
    ) -> None:
        self.scope = scope
        self.base = (Path(data_dir) / "artifacts") if data_dir is not None else _default_root()
        self.root = self._scoped_root()
        self.root.mkdir(parents=True, exist_ok=True)
        self.index_path = self.root / _INDEX_NAME
        self._pending = self.root / ".pending-mutation.json"

    def _scoped_root(self) -> Path:
        if self.scope is None:
            # 旧版共享目录只作为隔离区存在，新的读写入口不会落到这里。
            return self.base
        tenant = _segment(self.scope.tenant_id) or "_untenanted"
        owner = _segment(self.scope.owner_user_id) or "_unowned"
        return self.base / "tenants" / tenant / "owners" / owner

    def _path_for(self, artifact_id: str, suffix: str) -> Path | None:
        """按受信根目录解析文件名；越界或非法 id 一律拒绝。"""
        if not isinstance(artifact_id, str) or not _ID_PATTERN.fullmatch(artifact_id):
            return None
        try:
            return resolve_under_allowed_dirs(f"{artifact_id}{suffix}", [self.root])
        except UnsafeDownloadPathError:
            return None

    def _record_path(self, artifact_id: str) -> Path | None:
        return self._path_for(artifact_id, ".json")

    def _rows_path(self, artifact_id: str) -> Path | None:
        return self._path_for(artifact_id, ".rows.json")

    def _load_index(self) -> dict[str, dict[str, Any]]:
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, dict):
            raise ValueError("附件索引损坏")
        return items

    def _allows(self, record: ArtifactRecord) -> bool:
        return self.scope is not None and self.scope.allows(record)

    def _entry_allows(self, item: dict[str, Any]) -> bool:
        """索引条目按同一规则过滤，避免只在单条读取时兜底。"""
        if self.scope is None:
            return False
        if str(item.get("owner_user_id") or "") != self.scope.owner_user_id:
            return False
        if str(item.get("tenant_id") or "") != self.scope.tenant_id:
            return False
        mod_id = str(item.get("mod_id") or "")
        if mod_id and mod_id != self.scope.mod_id:
            return False
        conversation_id = str(item.get("conversation_id") or "")
        if conversation_id and conversation_id != self.scope.conversation_id:
            return False
        return True

    @contextmanager
    def _locked(self, *, audit: bool = False) -> Iterator[None]:
        with (
            _partition_lock(self.root),
            exclusive_file_lock(
                self.root / ".index.lock", blocking=True, timeout=_INDEX_LOCK_TIMEOUT_SECONDS
            ),
        ):
            if self._pending.is_symlink():
                raise OSError("附件恢复记录路径非法")
            try:
                with self._pending.open(encoding="utf-8") as stream:
                    pending = json.load(stream)
            except FileNotFoundError:
                pass
            else:
                if audit:
                    raise OSError("附件有待恢复的写入，请在正常访问恢复后复核")
                self._apply_mutation(pending)
            yield

    def _commit_mutation(self, record: ArtifactRecord, *, delete: bool = False) -> None:
        pending = {
            "version": 1,
            "action": "delete" if delete else "save",
            "record": record.to_dict(),
            "rows": {} if delete else {sheet.name: sheet.rows for sheet in record.sheets},
        }
        # Never overwrite an unreadable index or publish a doomed transaction.
        index = self._load_index()
        _write_json(self._pending, pending)
        self._apply_mutation(pending, index)

    def _apply_mutation(
        self, pending: dict[str, Any], index: dict[str, dict[str, Any]] | None = None
    ) -> None:
        # Replaying under the partition lock finishes only the original local file writes.
        if pending.get("version") != 1 or pending.get("action") not in {"save", "delete"}:
            raise ValueError("附件恢复记录损坏")
        record = ArtifactRecord.from_dict(pending["record"])
        if not self.scope or (record.tenant_id, record.owner_user_id) != (
            self.scope.tenant_id,
            self.scope.owner_user_id,
        ):
            raise ValueError("附件恢复记录归属不匹配")
        record_path = self._record_path(record.id)
        rows_path = self._rows_path(record.id)
        if record_path is None or rows_path is None:
            raise ValueError("工件 id 非法")
        if index is None:
            index = self._load_index()
        if pending["action"] == "delete":
            record_path.unlink(missing_ok=True)
            rows_path.unlink(missing_ok=True)
            index.pop(record.id, None)
        else:
            rows = pending["rows"]
            if not isinstance(rows, dict):
                raise ValueError("附件恢复明细损坏")
            _write_json(record_path, record.to_dict())
            if any(rows.values()):
                _write_json(rows_path, rows)
            else:
                rows_path.unlink(missing_ok=True)
            index[record.id] = {
                "id": record.id,
                "name": record.name,
                "suffix": record.suffix,
                "created_at": record.created_at,
                "sheets": len(record.sheets),
                "row_count": sum(sheet.row_count for sheet in record.sheets),
                "owner_user_id": record.owner_user_id,
                "tenant_id": record.tenant_id,
                "mod_id": record.mod_id,
                "conversation_id": record.conversation_id,
            }
        _write_json(self.index_path, {"version": _INDEX_VERSION, "items": index})
        self._pending.unlink()

    def _upload_id(self, record: ArtifactRecord) -> str:
        # Existing content-only IDs stay bound to the exact original name and scope.
        legacy = self._read_record(record.sha1)
        fields = ("owner_user_id", "tenant_id", "mod_id", "conversation_id", "name", "sha1")
        identity = [getattr(record, field) for field in fields]
        if legacy is not None and legacy.id == record.sha1:
            if identity == [getattr(legacy, field) for field in fields]:
                return legacy.id
        encoded = json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def save(self, record: ArtifactRecord, *, uploaded: bool = False) -> ArtifactRecord:
        if self.scope is None:
            raise ValueError("工件写入缺少账号归属")
        # 归属只认服务端作用域，忽略调用方带进来的任何声明。
        record.owner_user_id = self.scope.owner_user_id
        record.tenant_id = self.scope.tenant_id
        record.mod_id = self.scope.mod_id
        record.conversation_id = self.scope.conversation_id
        with self._locked():
            if uploaded:
                record.id = self._upload_id(record)
            if self._record_path(record.id) is None or self._rows_path(record.id) is None:
                raise ValueError("工件 id 非法")
            self._commit_mutation(record)
        return record

    def _read_record(self, artifact_id: str) -> ArtifactRecord | None:
        path = self._record_path(artifact_id)
        if path is None or not path.is_file():
            return None
        try:
            return ArtifactRecord.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return None

    def _get_unlocked(self, artifact_id: str) -> ArtifactRecord | None:
        record = self._read_record(artifact_id)
        if record is None or not self._allows(record):
            return None
        return record

    def get(self, artifact_id: str) -> ArtifactRecord | None:
        if self.scope is None:
            return None
        with self._locked():
            return self._get_unlocked(artifact_id)

    def load_rows(self, artifact_id: str) -> dict[str, list[list[str]]]:
        """读取全量明细行；不属于当前作用域或缺失时返回空映射。"""
        if self.scope is None:
            return {}
        with self._locked():
            return self._load_rows_unlocked(artifact_id)

    def _load_rows_unlocked(self, artifact_id: str) -> dict[str, list[list[str]]]:
        if self._get_unlocked(artifact_id) is None:
            return {}
        path = self._rows_path(artifact_id)
        if path is None or not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            str(name): [[str(cell) for cell in row] for row in rows] for name, rows in data.items()
        }

    def unreadable_index_ids(self) -> list[str]:
        """Explicit scoped audit of historical index entries; preserves all business files."""
        if self.scope is None:
            return []
        with self._locked(audit=True):
            return sorted(
                key
                for key, item in self._load_index().items()
                if self._entry_allows(item) and self._get_unlocked(key) is None
            )

    def list_all(self) -> list[dict[str, Any]]:
        if self.scope is None:
            return []
        with self._locked():
            items = [item for item in self._load_index().values() if self._entry_allows(item)]
        return sorted(items, key=lambda item: str(item.get("created_at") or ""), reverse=True)

    def delete(self, artifact_id: str) -> bool:
        if self.scope is None:
            return False
        record_path = self._record_path(artifact_id)
        rows_path = self._rows_path(artifact_id)
        if record_path is None or rows_path is None:
            return False
        with self._locked():
            # Recheck ownership after acquiring the same lock as save.
            record = self._get_unlocked(artifact_id)
            if record is None:
                return False
            self._commit_mutation(record, delete=True)
            return True
