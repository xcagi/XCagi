"""Read the most recent explicit budget from a customer's original requirements."""

import re
from decimal import Decimal

_MONEY_NUMBER = r"(?:[0-9]{1,3}(?:[,，][0-9]{3})+|[0-9]{1,12})(?:\.[0-9]{1,2})?"
_BUDGET_MONEY = re.compile(
    rf"[¥￥]?\s*(?P<number>{_MONEY_NUMBER})\s*(?P<unit>[万千]?)"
    rf"(?:\s*(?P<thousands>[0-9])千)?\s*(?:元|块)?"
    r"(?=$|[，,。！？?；;\s]|左右|以内|以下|了|[降减提调改增])"
)
_BUDGET_PREFIX = re.compile(
    r"^(?:也|只有|只剩|大约|约|控制在|上限|最高|最多|为|是|改成|改为|降到|降至|调整为|调整到|提高到|不超过|[:：]|\s)*"
)
_BUDGET_CHANGE = re.compile(r"\s*(?:降低|降|减|提高|提|增加|调整|改)(?:为|至|到|成)\s*")


def parse_budget_amount(source: str) -> Decimal | None:
    _, mention, latest = source.rpartition("预算")
    if not mention:
        return None
    # Work only within the latest budget clause. A later ambiguous statement
    # supersedes an earlier number, and unrelated prices elsewhere are never budgets.
    clause = re.split(r"[。！？?；;\n]", latest, maxsplit=1)[0]
    clause = _BUDGET_PREFIX.sub("", clause, count=1)
    if clause.startswith("从"):
        previous = _BUDGET_MONEY.match(clause, 1)
        change = _BUDGET_CHANGE.match(clause, previous.end()) if previous else None
        if not change:
            return None
        clause = clause[change.end():]
    value = _BUDGET_MONEY.match(clause)
    if not value:
        return None
    suffix = clause[value.end():].lstrip()
    if re.match(r"^(?:[\d到至~～—-]|[，,][0-9]|[降减提调改增])", suffix):
        return None
    number = Decimal(value["number"].replace(",", "").replace("，", ""))
    unit = value["unit"]
    if value["thousands"] and (unit != "万" or number != number.to_integral_value()):
        return None
    return number * {"万": 10000, "千": 1000, "": 1}[unit] + Decimal(value["thousands"] or 0) * 1000
