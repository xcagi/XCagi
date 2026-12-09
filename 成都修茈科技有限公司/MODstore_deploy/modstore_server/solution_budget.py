"""Compare verified solution package prices with the original customer budget."""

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
        clause = clause[change.end() :]
    value = _BUDGET_MONEY.match(clause)
    if not value:
        return None
    suffix = clause[value.end() :].lstrip()
    if re.match(r"^(?:[\d到至~～—-]|[，,][0-9]|[降减提调改增])", suffix):
        return None
    number = Decimal(value["number"].replace(",", "").replace("，", ""))
    unit = value["unit"]
    if value["thousands"] and (unit != "万" or number != number.to_integral_value()):
        return None
    return number * {"万": 10000, "千": 1000, "": 1}[unit] + Decimal(value["thousands"] or 0) * 1000


def _budget_amount(requirements: str) -> Decimal | None:
    from modstore_server.solution_manifest import _PLAN_STEPS

    source = requirements.split("\n" + _PLAN_STEPS + "\n", 1)[0]
    return parse_budget_amount(source)


def _yuan(amount: Decimal) -> str:
    return f"{amount:,.2f}".rstrip("0").rstrip(".") + " 元"


def _public_manifest_costs(
    db, manifest: dict, requirements: str, *, candidates=None
) -> tuple[list[str], list[str], list[str]]:
    """Use exact verified package pins; never treat an estimate as an offer or install grant."""
    from modstore_server.account_license_plans import (
        STANDARD_PLAN_ID,
        account_license_plan,
        public_commercial_terms,
    )
    from modstore_server.catalog_store import load_store
    from modstore_server.market_shared import market_item_public
    from modstore_server.models import CatalogItem
    from modstore_server.solution_advisor_catalog import (
        CatalogLookupUnavailable,
        _verified_market_manifest,
    )
    from modstore_server.solution_capabilities import _configuration_lines
    from modstore_server.solution_manifest import _PLAN_HEADER, _PLAN_STEPS, _customer_text

    pins = {
        item["package_id"]: item
        for step in manifest["steps"]
        for item in step["items"]
        if item["status"] == "ready" and item["kind"] != "custom"
    }
    records = (
        {
            (row.get("id"), row.get("version")): row
            for row in load_store(strict=True)["packages"]
            if isinstance(row, dict)
        }
        if pins
        else {}
    )
    selected = {}
    if pins:
        for row in db.query(CatalogItem).filter(CatalogItem.pkg_id.in_(list(pins))).all():
            item = pins[row.pkg_id]
            if row.version != item["version"] or row.sha256 != item["sha256"]:
                continue
            package = _verified_market_manifest(
                row, records.get((row.pkg_id, row.version)), require_signature=True
            )
            if package and market_item_public(row) and not row.delist_reason:
                selected[row.pkg_id] = row
    if set(selected) != set(pins):
        raise CatalogLookupUnavailable("方案商品状态发生变化，小X需重新匹配目录")
    lines = ["\n**费用与预算（初步估算）**", ""]
    subtotal = sum((row.price for row in selected.values()), Decimal(0))
    standard = account_license_plan(STANDARD_PLAN_ID) or {}
    amount = standard.get("amount_cents")
    base = Decimal(amount) / 100 if type(amount) is int and amount >= 0 else None
    budget = _budget_amount(requirements)
    if budget is not None:
        estimate = subtotal + (base or Decimal(0))
        budget_line = f"- 您的预算是 {_yuan(budget)}。"
        if base is not None and selected:
            budget_line += f"标准软件和所选商品若全部新购，合计 {_yuan(estimate)}。"
        if estimate > budget:
            budget_line += "按新购计算，已知费用已超过预算。小X会核对已有授权，再调整首期范围。"
        else:
            budget_line += "总价能否控制在预算内，要等正式报价确认。"
        lines.append(budget_line)
    elif "预算" in requirements.split("\n" + _PLAN_STEPS + "\n", 1)[0]:
        lines.append("- 最新预算待核实。请确认这次方案的总预算上限，再核对已知费用。")
    if base is not None:
        lines.append(f"- 新购标准软件 {_yuan(base)}，已有企业买断授权可继续使用。")
    else:
        lines.append("- 标准软件授权价格待核实。")
    product_lines = []
    if selected:
        example_names: list[str] = []
        for pid in pins:
            row = selected[pid]
            name = " ".join(pins[pid]["name"].split())
            if (
                not name
                or name.casefold() == pid.casefold()
                or re.fullmatch(r"[a-z0-9]+(?:[-_.][a-z0-9]+)+", name)
            ):
                name = "AI 员工详情" if pins[pid]["kind"] == "employee" else "商品详情"
            else:
                name = _customer_text(name)
                if len(example_names) < 2 and name not in example_names:
                    example_names.append(name)
            product_lines.append(f"- [{name}](/market/catalog/{row.id}) {_yuan(row.price)}")
        examples = "，包括" + "、".join(example_names) if example_names else ""
        lines.append(
            f"- 商品标价合计 {_yuan(subtotal)}，共 {len(selected)} 件{examples}。报价前会核对您已购买的商品。"
        )
    else:
        lines.append("- 商品费用待核实。小X会先确认哪些环节可以用现有软件完成。")
    terms = public_commercial_terms()
    minimum = terms.get("customization_from_cents")
    if type(minimum) is int and minimum >= 0:
        lines.append(
            f"- 如需开发专用功能，定制 {_yuan(Decimal(minimum) / 100)}起。"
            "定制和实施费用按范围评估，AI 使用费另计。"
        )
    else:
        lines.append("- 定制和实施费用按范围评估，AI 使用费另计。")
    if candidates is None and requirements.startswith(_PLAN_HEADER + "\n"):
        from modstore_server.solution_capabilities import public_planning_catalog

        candidates, _ = public_planning_catalog(db)
    original = requirements.split("\n" + _PLAN_STEPS + "\n", 1)[0]
    customer_text = "\n".join(line for line in original.splitlines() if line.startswith("> "))
    return (
        lines,
        product_lines,
        _configuration_lines(
            manifest,
            selected,
            pins,
            candidates=candidates,
            customer_text=customer_text,
        ),
    )
