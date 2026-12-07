"""Read purchasable employee and Mod listings for the official solutions advisor."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from modstore_server.account_license_plans import public_software_price_summary
from modstore_server.catalog_publication_policy import is_private_package
from modstore_server.catalog_store import (
    load_store,
    market_archive_path,
    read_package_manifest_from_zip,
)
from modstore_server.duty_roster import all_planned_employee_ids
from modstore_server.host_foundation_pack import INFRASTRUCTURE_PKG_IDS
from modstore_server.market_catalog_api import _market_catalog_visibility_filters
from modstore_server.models import CatalogItem
from modstore_server.operational_errors import RECOVERABLE_ERRORS

_PRICE_QUESTION = re.compile(r"多少[钱元]|价格|报价|收费|费用|定价|售价|免费|单价|price|pricing", re.I)
_FILLER = re.compile(
    r"请问|请帮我|帮我|这个|那个|这款|那款|它的|它们|分别|是什么|多少钱|价格|报价|收费|费用|定价|售价|免费|单价|推荐|适合|企业|公司|想要|我想|需要|有没有|可以|员工|模块|方案|工具|小X|price|pricing", re.I
)
_TERMS = re.compile(r"[a-z0-9][a-z0-9._-]{1,127}|[\u3400-\u9fff]{2,}", re.I)


def wants_catalog_price(question: str) -> bool:
    return _PRICE_QUESTION.search(question) is not None


def _terms(question: str) -> list[str]:
    words = []
    for word in _TERMS.findall(_FILLER.sub(" ", question[:500]).lower()):
        if word.isascii():
            words.append(word)
        else:
            words.extend(word[i : i + 2] for i in range(len(word) - 1))
    return list(dict.fromkeys(words))[:20]


def advisor_catalog_items(db: Session | None, conversation: list[str]) -> list[dict[str, str]] | None:
    """Return verified items, or None when the catalog could not be consulted."""
    if not conversation:
        return []
    question = conversation[-1]
    terms = _terms(question)
    if not terms and len(conversation) > 1:
        question = conversation[-2]
        terms = _terms(question)
    if not terms:
        return []
    if db is None:
        return None
    try:
        query = db.query(CatalogItem).filter(
            *_market_catalog_visibility_filters(),
            CatalogItem.artifact.in_(("mod", "employee_pack", "bundle")),
            (CatalogItem.delist_reason == "") | CatalogItem.delist_reason.is_(None),
            ~func.lower(CatalogItem.pkg_id).in_(all_planned_employee_ids() | set(INFRASTRUCTURE_PKG_IDS)),
            ~func.lower(CatalogItem.pkg_id).like("xcagi-%-bridge"),
            or_(*(
                func.lower(field).contains(term, autoescape=True)
                for term in terms for field in (CatalogItem.pkg_id, CatalogItem.name)
            )),
        )
        candidates = query.order_by(CatalogItem.rank_score.desc(), CatalogItem.id).limit(48).all()

        if not candidates:
            return []

        def relevance(item):
            title, pid = item.name.lower(), item.pkg_id.lower()
            return (
                pid in question.lower() or title in question.lower(),
                sum(term in title or term in pid for term in terms),
            )

        packages = {
            (row.get("id"), row.get("version")): row
            for row in load_store(strict=True)["packages"] if isinstance(row, dict)
        }
        result = []
        for item in sorted(candidates, key=relevance, reverse=True)[:12]:
            package = packages.get((item.pkg_id, item.version))
            if (
                not package or is_private_package(package) or package.get("market_visible") is False
                or package.get("release_channel", "stable") != "stable"
                or package.get("sha256") != item.sha256 or str(item.version).startswith("draft-")
                or item.price is None or not item.price.is_finite() or item.price < 0
            ):
                continue
            path = market_archive_path(item.stored_filename, item.sha256)
            manifest = read_package_manifest_from_zip(path) if path else None
            if (
                not manifest or is_private_package(manifest)
                or manifest.get("id") != item.pkg_id or manifest.get("version") != item.version
            ):
                continue
            result.append({
                "name": item.name[:128], "pkg_id": item.pkg_id, "version": item.version,
                "price_cny": format(item.price, ".2f"), "url": f"/market/catalog/{item.id}",
            })
            if len(result) == 3:
                break
        return result
    except RECOVERABLE_ERRORS:
        return None


def catalog_quote(items: list[dict[str, Any]] | None) -> str:
    if items is None:
        return "公开市场目录暂时无法查询，当前无法核实这款员工或 Mod 的单品标价，请稍后重试。"
    if not items:
        return "暂未在当前公开市场目录核实到匹配的可用商品。请补充员工、模块或业务环节的名称；具体价格和企业项目报价待确认。"
    lines = ["已核实的公开市场单品标价（人民币）："]
    for item in items:
        lines.append(f"{item['name']}（{item['pkg_id']}，v{item['version']}）：¥{item['price_cny']}，{item['url']}")
    lines.append("企业项目实施范围、服务费用和最终报价须由生态伙伴评估，并由双方确认。")
    return "\n".join(lines)


# Standard software is sold separately from employee/Mod listings. Price-only
# follow-ups inherit their subject from the preceding customer question.
_SOFTWARE_SUBJECT = re.compile(
    r"买断|定制|本地部署|私有化部署|软件|宿主|标准功能|两档(?:价格|权益)|两种套餐|"
    r"XCAGI(?![^，。？?]{0,8}(?:员工|Mod|插件|模块))|(?:¥|￥)?\s*(?:999|3[,，]?000)\s*(?:元|块|起|买断|定制)|AI\s*(?:用量|费用|怎么收费)",
    re.I,
)
_PRICE_FOLLOWUP = re.compile(r"(?:那|它|这个|这款|请问|请问一下)?(?:怎么收费|多少钱|价格呢|费用呢|有哪些权益|包含什么)[？?呢啊。！!\s]*", re.I)
_SERVICE_CONTEXT = re.compile(r"试跑|试用|体验|演示|售后|保障|退款")
_MONEY_OR_ENTITLEMENT = re.compile(
    r"[¥￥$]\s*\d|(?:\d[\d,，.]*|[零一二两三四五六七八九十百千万]+)\s*(?:元|块钱)|"
    r"买断|定制(?:费用|收费|起价|起步|报价|价格|服务|权益)|(?:价格|收费|报价|标价|定价|权益|套餐|试用商品)|"
    r"(?:软件|标准版|AI).{0,8}(?:包含|永久|按量|另计|续费|余额)|"
    r"(?:两档|两项|上述|目录|市场).{0,25}(?:待核实|核实|确认|未收录)|/pricing\.html",
    re.I,
)
_DEMO_OR_SUPPORT = re.compile(r"试跑|演示|售后|响应时限|退款|SLA", re.I)
_HEADING = re.compile(r"^\s*#{1,6}\s+")


def asks_software_terms(recent: list[str]) -> bool:
    if not recent:
        return False
    question = recent[-1].strip()
    if _SOFTWARE_SUBJECT.search(question):
        return bool(wants_catalog_price(question) or re.search(
            r"买断|多少钱|收费|权益|套餐|起价|总价|包含什么|包含哪些|999|3[,，]?000", question
        ))
    return bool(len(recent) > 1 and _PRICE_FOLLOWUP.fullmatch(question)
                and _SOFTWARE_SUBJECT.search(recent[-2]))


def direct_software_answer(question: str) -> str:
    """Handle the site's pricing controls and short, explicit plan questions offline."""
    question = re.sub(r"[\s？?。！!、，,]+", "", question).casefold()
    if question == "了解本地部署和收费":
        return (
            "XCAGI 桌面端部署在客户自己的电脑上。先按系统选择[桌面端安装包](/download)，"
            "企业网络、数据源对接与现场实施范围按项目确认。\n\n" + public_software_price_summary()
        )
    if re.fullmatch(
        r"(?:请问)?(?:咨询产品价格|xcagi(?:标准软件|软件买断)?(?:多少钱|怎么收费|的?价格(?:是多少)?))",
        question,
    ):
        return public_software_price_summary()
    if len(question) < 100 and re.search(r"买断|定制|软件|标准版|xcagi", question) and not re.sub(
        r"(?:[¥￥\d]+|xcagi|人民币|元起?|起步价|起|标准版|标准|软件|定制|买断|永久|业务|价格|"
        r"具体|各自|分别|两档|套餐|权益|服务|的|跟|与|和|或|以及|请问|有|哪些|什么|包含|包括|"
        r"多少|钱|收费|怎么|是|区别|差别|不同)", "", question,
    ):
        return public_software_price_summary()
    return ""


def needs_consultation(recent: list[str]) -> bool:
    return bool(recent and (
        asks_software_terms(recent) or _SOFTWARE_SUBJECT.search(recent[-1]) or _SERVICE_CONTEXT.search(recent[-1])
    ))


def market_price_clause(question: str) -> str:
    for clause in re.split(r"[？?。；;，]", question):
        if re.search(r"\bmod\b|mod(?:包|插件)|AI\s*员工|数字员工|员工包|插件|模块", clause, re.I) and wants_catalog_price(clause):
            return clause
    return ""


def public_commercial_answer(model_text: str, question: str) -> str:
    """Compose official terms independently of inference; keep the operational advice."""
    check_services = bool(_SERVICE_CONTEXT.search(question))
    advice = []
    skip_section = False
    for line in model_text.splitlines():
        if _HEADING.match(line):
            skip_section = bool(_MONEY_OR_ENTITLEMENT.search(line) or
                                (check_services and _DEMO_OR_SUPPORT.search(line)))
        if skip_section:
            continue
        # One sentence about pricing must not erase adjacent process or acceptance advice.
        kept = [
            sentence for sentence in re.split(r"(?<=[。！？；;])", line)
            if not _MONEY_OR_ENTITLEMENT.search(sentence)
            and not (check_services and _DEMO_OR_SUPPORT.search(sentence))
        ]
        advice.append("".join(kept))
    sections = [part for part in ("\n".join(advice).strip(), public_software_price_summary()) if part]
    if re.search(r"试跑|演示", question):
        sections.append("自助试跑环境与无剪辑演示的可用性待确认。可先用脱敏样例列出输入、预期输出与验收条件，再确认能否安排演示。")
    if re.search(r"售后|保障|退款", question):
        sections.append("人工支持范围、响应时限和退款条件须按具体订单或书面服务约定确认。")
    return "\n\n".join(sections)
