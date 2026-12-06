"""UTC 时间与业务日期转换。"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any


def utc_now_naive() -> datetime:
    """返回表示当前 UTC 的 naive ``datetime``，用于 ``DateTime`` 无时区列的读写与比较。"""
    return datetime.now(UTC).replace(tzinfo=None)


def utc_now_iso(*, timespec: str = "auto") -> str:
    """当前 UTC ISO 8601 字符串，保留 +00:00 后缀及原有自动小数精度。"""
    return datetime.now(UTC).isoformat(timespec=timespec)


def utc_now_iso_z(*, timespec: str = "seconds") -> str:
    """当前 UTC 的 ISO 8601 字符串，固定以 ``Z`` 结尾（用于 JSON、日志文件名等）。"""
    return utc_now_iso(timespec=timespec).replace("+00:00", "Z")


def as_date(value: Any, default: date | None = None) -> date | None:
    """将日期、时间戳或 ISO 日期文本转换为业务日期。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or "").strip()[:10])
    except ValueError:
        return default
