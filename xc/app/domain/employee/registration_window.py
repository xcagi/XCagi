"""UTC window and weekday constraints on the original owner-scoped employee registration."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any


class InvalidRegistrationWindow(ValueError):
    """An explicit or preserved registration bound cannot be interpreted safely."""


def _instant(value: Any) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > 48 or "T" not in value:
        raise InvalidRegistrationWindow("有效期必须使用含时区的 ISO 8601 日期时间")
    try:
        result = datetime.fromisoformat(value)
        if result.tzinfo is not None and result.utcoffset() is not None:
            return result.astimezone(UTC)
    except (ValueError, OverflowError) as error:
        raise InvalidRegistrationWindow("无法解析有效期") from error
    raise InvalidRegistrationWindow("有效期缺少时区")


def window_fields(old: dict, update: dict | None) -> dict:
    values = {key: _instant((update or {}).get(key, old.get(key))) for key in ("effective_start", "effective_end")}
    start, end = values.values()
    if start is not None and end is not None and start >= end:
        raise InvalidRegistrationWindow("有效期结束时间须晚于开始时间")
    return {key: value.isoformat() if value is not None else None for key, value in values.items()}


def window_state(record: dict, when: datetime) -> str:
    try:
        start, end = _instant(record.get("effective_start")), _instant(record.get("effective_end"))
        if start is not None and end is not None and start >= end:
            return "invalid"
        if start and when < start:
            return "upcoming"
        if end and when >= end:
            return "expired"
        return "active"
    except (ValueError, TypeError, OverflowError):
        return "invalid"


def weekdays_match(value: Any, expected: tuple[int, ...]) -> bool:
    """Old registrations are daily; malformed persisted scopes fail closed."""
    return (
        isinstance(value, list)
        and all(type(day) is int for day in value)
        and value == list(expected)
    )


def registered_schedule_matches(record: dict[str, Any], job: Any) -> bool:
    """A missing calendar is a legacy daily plan, never a monthly enrollment."""
    if not weekdays_match(record.get("weekdays", [1, 2, 3, 4, 5, 6, 7]), job.weekdays):
        return False
    if not job.monthdays:
        return (
            "monthdays" not in record and "monthly_rule" not in record
            and record.get("schedule_rule") == job.schedule_rule
        )
    return (
        weekdays_match(record.get("monthdays"), job.monthdays)
        and record.get("monthly_rule") == job.monthly_rule
        and ("schedule_rule" not in record or record["schedule_rule"] == job.schedule_rule)
    )
