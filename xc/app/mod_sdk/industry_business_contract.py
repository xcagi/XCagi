"""Pure validation for industry-owned domain records.

This is not a storage or authorization layer. Callers must resolve references
from the authenticated tenant's authoritative business service. No routes,
writes, approvals, publication or external execution are provided here.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal, Inexact, InvalidOperation, localcontext
from typing import Any, Callable, Iterable

Resolver = Callable[[str, str], dict[str, Any] | None]


def _number(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, str, Decimal)):
        raise ValueError("decimal must be an integer or decimal string")
    if isinstance(value, str) and len(value) > 128:
        raise ValueError("decimal input too long")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("invalid decimal") from exc
    if not result.is_finite():
        raise ValueError("non-finite decimal")
    return result


def validate_commitment_budget(amount: Any, maximum: Any, committed: Iterable[Any]) -> None:
    """Reject new commitments beyond the authoritative parent budget."""
    limit = _number(maximum)
    total = _number(amount)
    if limit < 0 or total < 0:
        raise ValueError("negative budget commitment")
    with localcontext() as context:
        # Never round a commitment down or silently accept an imprecise sum.
        context.prec = max(context.prec, 256)
        context.traps[Inexact] = True
        for raw in committed:
            value = _number(raw)
            if value < 0:
                raise ValueError("negative budget commitment")
            total += value
            if total > limit:
                raise ValueError("business budget exceeded")
    if total > limit:
        raise ValueError("business budget exceeded")


def _date(value: Any) -> date:
    if not isinstance(value, str):
        raise ValueError("date must be ISO YYYY-MM-DD")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("date must be ISO YYYY-MM-DD")
    return parsed


def _entity(contract: dict, entity_id: str) -> dict:
    for entity in contract["entities"]:
        if entity["id"] == entity_id:
            return entity
    raise ValueError("unknown business entity")


def _ref(field: dict, value: str, resolve: Resolver) -> dict:
    result = resolve(field["target"], value)
    if not isinstance(result, dict) or result.get("id") != value:
        raise ValueError("missing or unauthorized related record")
    if field.get("states") and result.get("status") not in field["states"]:
        raise ValueError("related record status is not eligible")
    return result


def validate_record(contract: dict, entity_id: str, payload: dict, resolve: Resolver, *,
                    check_schedule: bool = True) -> dict:
    """Reject unknown fields, invalid values and missing references; return clean data."""
    entity = _entity(contract, entity_id)
    fields = {field["key"]: field for field in entity["fields"]}
    if not isinstance(payload, dict) or set(payload) != set(fields):
        raise ValueError("record fields must exactly match the industry contract")
    out = {}
    for key, field in fields.items():
        value = payload[key]
        kind = field["type"]
        if kind == "decimal":
            value = _number(value)
            if "min" in field and value < _number(field["min"]):
                raise ValueError("value below minimum")
            if "exclusive_min" in field and value <= _number(field["exclusive_min"]):
                raise ValueError("value must be greater than minimum")
            out[key] = str(value)
        elif kind == "date":
            out[key] = _date(value).isoformat()
        elif kind in {"text", "reference", "enum"}:
            if not isinstance(value, str) or not value.strip() or len(value) > 4000:
                raise ValueError("invalid text or reference")
            value = value.strip()
            if kind == "reference":
                _ref(field, value, resolve)
            elif kind == "enum" and value not in field["choices"]:
                raise ValueError("invalid enumerated value")
            out[key] = value
        else:
            raise ValueError("unsupported field type")
    for rule in entity.get("constraints", []):
        left, right = rule["lte"]
        if fields[left]["type"] == fields[right]["type"] == "decimal":
            valid = _number(out[left]) <= _number(out[right])
        elif fields[left]["type"] == fields[right]["type"] == "date":
            valid = _date(out[left]) <= _date(out[right])
        else:
            raise ValueError("invalid comparison contract")
        if not valid:
            raise ValueError("business range is inverted")
    schedule = contract.get("schedule")
    if check_schedule and schedule and entity_id in schedule["chain"][1:]:
        due_key, start_key = schedule["due_field"], schedule["start_field"]
        deadline = _date(out[due_key])
        level, values = entity, out
        parent_ids = schedule["chain"][:schedule["chain"].index(entity_id)]
        for parent_id in reversed(parent_ids):
            link = next(f for f in level["fields"] if f.get("target") == parent_id)
            parent = _ref(link, values[link["key"]], resolve)
            if deadline > _date(parent[due_key]) or (
                start_key in parent and deadline < _date(parent[start_key])
            ):
                raise ValueError("business range is inverted")
            level, values = _entity(contract, parent_id), parent
    return out


def advance(contract: dict, entity_id: str, payload: dict, current: str, target: str,
            resolve: Resolver) -> dict:
    """Return a proposed transition only after validating its required evidence."""
    entity = _entity(contract, entity_id)
    values = validate_record(contract, entity_id, payload, resolve)
    states = entity["statuses"]
    if current not in states or states.index(current) + 1 >= len(states):
        raise ValueError("record cannot advance")
    if states[states.index(current) + 1] != target:
        raise ValueError("skipped or reversed business transition")
    fields = {field["key"]: field for field in entity["fields"]}

    def related(key: str) -> dict:
        return _ref(fields[key], values[key], resolve)

    for guard in entity.get("guards", {}).get(target, []):
        if "reference" in guard:
            passed = related(guard["reference"]).get("status") in guard["states"]
        elif "field" in guard:
            passed = values[guard["field"]] == guard["equals"]
        elif "same_reference" in guard:
            left, right, key = guard["same_reference"]
            a, b = related(left).get(key), related(right).get(key)
            passed = isinstance(a, str) and bool(a) and a == b
        elif "date_in_reference" in guard:
            key, ref_key, start, end = guard["date_in_reference"]
            row = related(ref_key)
            passed = _date(row.get(start)) <= _date(values[key]) <= _date(row.get(end))
        elif "reference_equals" in guard:
            ref_key, key, attribute = guard["reference_equals"]
            passed = related(ref_key).get(attribute) == values[key]
        elif "reference_decimal_equals" in guard:
            ref_key, key, attribute = guard["reference_decimal_equals"]
            passed = _number(related(ref_key).get(attribute)) == _number(values[key])
        elif "max_reference" in guard:
            key, ref_key, attribute = guard["max_reference"]
            passed = _number(values[key]) <= _number(related(ref_key).get(attribute))
        else:
            raise ValueError("unknown business guard")
        if not passed:
            raise ValueError("business prerequisite is not satisfied")
    return {"status": target, "fields": values}


def metrics(contract: dict, entity_id: str, payload: dict, resolve: Resolver) -> dict:
    values = validate_record(contract, entity_id, payload, resolve)
    result = {}
    for name, rule in _entity(contract, entity_id).get("metrics", {}).items():
        left, right = (_number(values[key]) for key in rule["args"])
        if rule["op"] == "mul":
            with localcontext() as context:
                context.prec = max(context.prec, len(left.as_tuple().digits) + len(right.as_tuple().digits))
                result[name] = str(left * right)
        elif rule["op"] == "ratio":
            result[name] = str(left / right) if right else None
        else:
            raise ValueError("unknown metric")
    return result
