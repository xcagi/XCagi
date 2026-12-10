"""Compile bounded, versioned predicates for knowledge chunk metadata."""
from __future__ import annotations

import math
import operator
from collections.abc import Callable
from datetime import date
from typing import Any

CONDITION = "$where_v1"
_NUMERIC = {"gt": operator.gt, "gte": operator.ge, "lt": operator.lt, "lte": operator.le}
_DATES = {"before": operator.lt, "on_or_before": operator.le,
          "after": operator.gt, "on_or_after": operator.ge}
Predicate = Callable[[dict[str, Any]], bool]


def _number(value: Any) -> bool:
    return type(value) is int or type(value) is float and math.isfinite(value)


def _date(value: Any) -> date | None:
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if value == parsed.isoformat() else None


def compile_condition(filters: dict[str, Any]) -> Predicate | None:
    if CONDITION not in filters:
        return None
    count = 0

    def visit(node: Any, depth: int) -> Predicate:
        nonlocal count
        count += 1
        if depth > 4 or count > 32 or not isinstance(node, dict):
            raise ValueError("metadata condition must be an object within 4 levels and 32 nodes")
        if set(node) in ({"and"}, {"or"}):
            group, children = next(iter(node.items()))
            if not isinstance(children, list) or not 1 <= len(children) <= 16:
                raise ValueError("metadata and/or groups require 1 to 16 children")
            predicates = [visit(child, depth + 1) for child in children]
            combine = all if group == "and" else any
            return lambda metadata: combine(test(metadata) for test in predicates)

        if set(node) != {"field", "op", "value"}:
            raise ValueError("metadata comparisons require field, op and value")
        field, op, expected = node["field"], node["op"], node["value"]
        if (not isinstance(field, str) or not field.strip() or len(field) > 160
                or field.startswith("_") or not isinstance(op, str)):
            raise ValueError("invalid metadata field or operator")
        if op in _NUMERIC and _number(expected):
            compare = _NUMERIC[op]
            return lambda metadata: _number(actual := metadata.get(field)) and compare(actual, expected)
        if op in _DATES and (boundary := _date(expected)) is not None:
            compare = _DATES[op]
            return lambda metadata: (actual := _date(metadata.get(field))) is not None and compare(actual, boundary)
        if op == "eq" and (isinstance(expected, bool) or _number(expected)
                           or isinstance(expected, str) and len(expected) <= 2048):
            return lambda metadata: type(metadata.get(field)) is type(expected) and metadata[field] == expected
        raise ValueError("invalid metadata comparison operator or operand type")

    return visit(filters[CONDITION], 1)


def with_query_tags(metadata_filter: dict[str, Any], tags: Any) -> dict[str, Any]:
    """Use the same explicit tag precedence for tool calls and streamed queries."""
    requested = [str(tag) for tag in tags or [] if str(tag).strip()]
    return {**metadata_filter, "tags": requested} if requested else dict(metadata_filter)


def legacy_metadata_matches(metadata: dict[str, Any], metadata_filter: dict[str, Any]) -> bool:
    for key, expected in metadata_filter.items():
        actual = metadata.get(str(key))
        if isinstance(expected, list):
            expected_values = {str(item) for item in expected}
            if isinstance(actual, (list, tuple, set)):
                # 标签这类多值元数据：与过滤集合有交集即命中。
                if not expected_values & {str(item) for item in actual}:
                    return False
            elif str(actual) not in expected_values:
                return False
        elif isinstance(expected, dict):
            if not isinstance(actual, dict):
                return False
            for nested_key, nested_expected in expected.items():
                if str(actual.get(str(nested_key))) != str(nested_expected):
                    return False
        elif isinstance(actual, (list, tuple, set)):
            if str(expected) not in {str(item) for item in actual}:
                return False
        elif str(actual) != str(expected):
            return False
    return True
