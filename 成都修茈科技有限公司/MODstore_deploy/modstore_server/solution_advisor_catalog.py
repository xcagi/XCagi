"""Read purchasable employee and Mod listings for the official solutions advisor."""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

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


class CatalogLookupUnavailable(RuntimeError):
    """A failed catalog read must not be presented as a successful empty result."""


def advisor_catalog_items(db: Session | None, conversation: list[str]) -> list[dict[str, str]]:
    if db is None or not conversation:
        return []
    question = conversation[-1]
    terms = _terms(question)
    if not terms and len(conversation) > 1:
        question = conversation[-2]
        terms = _terms(question)
    if not terms:
        return []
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

        def relevance(item):
            title, pid = item.name.lower(), item.pkg_id.lower()
            return (
                pid in question.lower() or title in question.lower(),
                sum(term in title or term in pid for term in terms),
            )

        packages = {
            (row.get("id"), row.get("version")): row
            for row in load_store().get("packages", []) if isinstance(row, dict)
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
    except RECOVERABLE_ERRORS as exc:
        raise CatalogLookupUnavailable("公开市场目录暂不可用") from exc


def catalog_quote(items: list[dict[str, Any]]) -> str:
    if not items:
        return "暂未在当前公开市场目录核实到匹配的可用商品。请补充员工、模块或业务环节的名称；具体价格和企业项目报价待确认。"
    lines = ["已核实的公开市场单品标价（人民币）："]
    for item in items:
        lines.append(f"{item['name']}（{item['pkg_id']}，v{item['version']}）：¥{item['price_cny']}，{item['url']}")
    lines.append("企业项目实施范围、服务费用和最终报价须由生态伙伴评估，并由双方确认。")
    return "\n".join(lines)
