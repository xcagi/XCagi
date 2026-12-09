"""Read purchasable employee and Mod listings for the official solutions advisor."""

from __future__ import annotations

import re
from typing import Any, Callable

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from modstore_server.account_license_plans import (
    public_personal_experience_summary,
    public_site_demo_summary,
    public_software_price_summary,
)
from modstore_server.catalog_publication_policy import is_private_package, require_public_manifest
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

_PRICE_QUESTION = re.compile(
    r"多少[钱元]|价格|报价|收费|费用|定价|售价|免费|单价|标价|price|pricing", re.I
)
_FILLER = re.compile(
    r"请问|请帮我|帮我|这个|那个|这款|那款|它的|它们|分别|是什么|多少钱|价格|报价|收费|费用|定价|售价|免费|单价|标价|推荐|适合|企业|公司|想要|我想|需要|有没有|可以|员工|模块|方案|工具|小X|price|pricing",
    re.I,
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


def _matching_catalog_rows(db, terms, fields):
    return db.query(CatalogItem).filter(
        *_market_catalog_visibility_filters(),
        CatalogItem.artifact.in_(("mod", "employee_pack", "bundle")),
        (CatalogItem.delist_reason == "") | CatalogItem.delist_reason.is_(None),
        ~func.lower(CatalogItem.pkg_id).in_(
            all_planned_employee_ids() | set(INFRASTRUCTURE_PKG_IDS)
        ),
        ~func.lower(CatalogItem.pkg_id).like("xcagi-%-bridge"),
        or_(
            *(
                func.lower(field).contains(term, autoescape=True)
                for term in terms
                for field in fields
            )
        ),
    )


def _verified_market_manifest(item, package, *, require_signature=False):
    if (
        not package
        or is_private_package(package)
        or package.get("market_visible") is False
        or package.get("release_channel", "stable") != "stable"
        or package.get("sha256") != item.sha256
        or str(item.version).startswith("draft-")
        or item.price is None
        or not item.price.is_finite()
        or item.price < 0
    ):
        return None
    path = market_archive_path(item.stored_filename, item.sha256)
    manifest = read_package_manifest_from_zip(path) if path else None
    if (
        not manifest
        or is_private_package(manifest)
        or manifest.get("id") != item.pkg_id
        or manifest.get("version") != item.version
    ):
        return None
    if require_signature:
        from modstore_server.customer_delivery_package import verify_delivery_package

        if package.get("stored_filename") != item.stored_filename:
            return None
        try:
            require_public_manifest(manifest)
            signed = verify_delivery_package(path.read_bytes())
        except ValueError:
            return None
        if signed.get("manifest") != manifest or signed.get("package_sha256") != item.sha256:
            return None
    return manifest


def build_solution_manifest(
    db: Session, requirements: str, *, owner_id: int | None = None, candidates=None
) -> dict:
    from modstore_server.solution_manifest import build_manifest

    return build_manifest(db, requirements, owner_id=owner_id, candidates=candidates)


def advisor_catalog_items(db: Session | None, conversation: list[str]) -> list[dict[str, str]]:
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
        raise CatalogLookupUnavailable("公开市场目录暂不可用")
    try:
        query = _matching_catalog_rows(db, terms, (CatalogItem.pkg_id, CatalogItem.name))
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
            for row in load_store(strict=True)["packages"]
            if isinstance(row, dict)
        }
        result = []
        for item in sorted(candidates, key=relevance, reverse=True)[:12]:
            package = packages.get((item.pkg_id, item.version))
            if _verified_market_manifest(item, package) is None:
                continue
            result.append(
                {
                    "name": item.name[:128],
                    "pkg_id": item.pkg_id,
                    "version": item.version,
                    "price_cny": format(item.price, ".2f"),
                    "url": f"/market/catalog/{item.id}",
                }
            )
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
        lines.append(
            f"{item['name']}（{item['pkg_id']}，v{item['version']}）：¥{item['price_cny']}，{item['url']}"
        )
    lines.append("企业项目实施范围、服务费用和最终报价须由生态伙伴评估，并由双方确认。")
    return "\n".join(lines)


# Standard software is sold separately from employee/Mod listings. Price-only
# follow-ups inherit their subject from the preceding customer question.
_SOFTWARE_SUBJECT = re.compile(
    r"买断|定制|本地部署|私有化部署|软件|宿主|标准功能|两档(?:价格|权益)|两种套餐|"
    r"XCAGI(?![^，。？?]{0,8}(?:员工|Mod|插件|模块))|(?:¥|￥)?\s*(?:999|3[,，]?000)\s*(?:起|档|买断|定制)|AI\s*(?:用量|费用|怎么收费)",
    re.I,
)
_PRICE_FOLLOWUP = re.compile(
    r"(?:那|它|这个|这款|请问|请问一下)?(?:怎么收费|多少钱|价格呢|费用呢|有哪些权益|包含什么)[？?呢啊。！!\s]*",
    re.I,
)
_SERVICE_CONTEXT = re.compile(r"试跑|试用|体验|演示|售后|保障|退款")
# Remove vendor claims only. Currency, prices and SKU/field names also occur in
# customer examples and reconciliation tables, where they are operational data.
_PLAN_CLAIM = re.compile(
    r"买断|定制(?:费用|收费|起价|起步|报价|价格|权益)|(?:套餐|两档|两种方案).{0,18}(?:价|权益|确认|核实)|"
    r"(?:软件|标准版|AI).{0,8}(?:权益|永久|按量|另计|续费|余额|价格|收费)|"
    r"(?:权益|官网(?:价格|定价)|软件(?:目录|条款)).{0,30}(?:确认|核实|收录)|"
    r"(?:员工|Mod|插件|模块).{0,12}(?:标价|售价|报价).{0,10}(?:[¥￥]|\d+\s*元)|/pricing\.html",
    re.I,
)
_PRICE_HEADING = re.compile(
    r"^\s*#{1,6}\s*(?:\d+[.、]\s*)?(?:官网)?(?:价格|报价|收费|定价|软件权益|购买权益)(?:边界|说明|与权益|及权益)?\s*$"
)
_PRICE_ONLY = re.compile(
    r"^\s*[-*| ]*(?:[¥￥]\s*[\d,，.]+|[\d,，.]+\s*元)(?:\s*(?:起|每月|一次性|待确认))?\s*[。| ]*$"
)
_DENIAL_ONLY = re.compile(
    r"^\W*(?:以上|上述|这些|目前|官方|暂时|尚)?(?:未确认|未核实|待确认|待核实|无法确认|无法核实)[。！ ]*$"
)
_SERVICE_CLAIM = re.compile(
    r"(?:点这|点此|点击|就能开通|现在(?:就)?可以|已经?(?:开通|开放|上线|安排)|随时(?:可|能)|立即(?:开通|体验|访问)|"
    r"这里(?:是|有)|(?:直接|免费)(?:进入|开通|访问|使用)).{0,28}(?:试跑|演示|试用环境|试用账号|录像)|"
    r"(?:试跑环境|演示环境|演示入口|演示链接|无剪辑(?:演示|录像)|试用账号).{0,24}(?:可直接|已(?:开通|上线|开放)|"
    r"随时可用|免费开放|立即访问|https?://|]\()|"
    r"(?:人工支持|售后|退款|响应).{0,22}(?:保证|承诺|无条件|[0-9一二两三四五六七八九十]+\s*(?:分钟|小时|个?工作日|天内))|"
    r"(?:https?://|]\(/)\S*(?:sandbox|playground|/demo|/trial)(?:\b|[/#?])",
    re.I,
)
_HEADING = re.compile(r"^\s*#{1,6}\s+")


def asks_software_terms(recent: list[str]) -> bool:
    if not recent:
        return False
    question = recent[-1].strip()
    if _SOFTWARE_SUBJECT.search(question):
        return bool(
            wants_catalog_price(question)
            or re.search(
                r"买断|多少钱|收费|权益|套餐|起价|总价|包含什么|包含哪些|999|3[,，]?000", question
            )
        )
    return bool(
        len(recent) > 1
        and _PRICE_FOLLOWUP.fullmatch(question)
        and _SOFTWARE_SUBJECT.search(recent[-2])
    )


# Only explicit public entry-point requests bypass model reasoning. Questions
# about real execution, uncut evidence, support or a business workflow do not.
_PUBLIC_ENTRY_REQUEST = re.compile(
    r"(?:请问|官网|首页|xcagi|产品|个人版|个人|软件|[¥￥]?0元?|免费体验|免费版|免费|"
    r"播放演示|演示视频|演示|视频|在哪里|在哪|怎么|如何|能否|能不能|可以|是否|有没有|有|"
    r"看|观看|播放|打开|进入|注册|申请|使用|体验|和|与|及|以及|的|吗|呢|入口|链接|"
    r"是什么|需要|填表|先|直接|就|是|要|给我|提供)+",
    re.I,
)


def direct_software_answer(question: str) -> str:
    """Handle the site's pricing controls and short, explicit plan questions offline."""
    question = re.sub(r"[\s？?。！!、，,]+", "", question).casefold()
    question = re.sub(
        r"(?:能否|能不能)(?=(?:直接)?(?:给我?|提供|发我?|发给我)"
        r"(?:[¥￥\d]|元|软件|买断|体验版?|企业|付款|支付|下单|购买|开通|的|一个|一条)*(?:链接|入口))",
        "",
        question,
    )
    # A checkout request takes precedence over revising an earlier proposal.
    # Keep product selection, operational questions and payment support in consultation.
    if (
        re.search(
            r"买断|体验版|企业体验|30天体验|[¥￥]99|99元|[¥￥]?3000元?|xcagi|标准(?:软件|版)",
            question,
        )
        and re.search(
            r"付款|支付|下单|开通|购买|(?:要|想|就|直接|现在|马上|立即)买|怎么买|哪里买|哪儿买",
            question,
        )
        and not re.search(
            r"mod|模块|插件|员工|会员|定制|发票|充值|续费|续期|退款|退货|取消订单|扣款|失败|报错|付不了|无法支付|打不开|"
            r"(?:已|已经|刚刚|之前).{0,8}(?:付|支付|买|购|开通)|(?:买|购买|付|支付)(?:了|过)|不生效|未生效|没开通|未开通|不能用|无法登录|未激活|没激活|"
            r"(?:不想|不要|不打算|不需要|暂不|先不|不再|还不|不)(?:现在|马上|立即|再|继续|先|就|要|去|直接){0,3}(?:买|购买|开通|付款|支付)|"
            r"对账|考勤|出货单|库存|演示|试跑|支持|能做|可以做|能否|能不能",
            question,
        )
    ):
        return public_software_price_summary(for_checkout=True)
    if len(question) <= 80 and _PUBLIC_ENTRY_REQUEST.fullmatch(question):
        public_entries = []
        if re.search(r"免费体验|免费版|个人免费|[¥￥]0|0元", question):
            public_entries.append(public_personal_experience_summary())
        if re.search(r"演示|视频", question):
            public_entries.append(public_site_demo_summary())
        if public_entries:
            return "\n\n".join(public_entries)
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
    if (
        len(question) < 100
        and re.search(r"买断|定制|软件|标准版|xcagi", question)
        and not re.sub(
            r"(?:[¥￥\d]+|xcagi|人民币|元起?|起步价|起|标准版|标准|软件|定制|买断|永久|业务|价格|"
            r"具体|各自|分别|两档|套餐|权益|服务|的|跟|与|和|或|以及|请问|有|哪些|什么|包含|包括|"
            r"多少|钱|收费|怎么|是|区别|差别|不同)",
            "",
            question,
        )
    ):
        return public_software_price_summary()
    return ""


def needs_consultation(recent: list[str]) -> bool:
    return bool(
        recent
        and (
            asks_software_terms(recent)
            or _SOFTWARE_SUBJECT.search(recent[-1])
            or _SERVICE_CONTEXT.search(recent[-1])
        )
    )


def market_price_clause(question: str) -> str:
    for clause in re.split(r"[？?。；;，]", question):
        if re.search(
            r"(?<![a-z0-9_])mod(?![a-z0-9_])|mod(?:包|插件)|AI\s*员工|数字员工|员工包|插件|模块",
            clause,
            re.I,
        ) and wants_catalog_price(clause):
            return clause
    return ""


def public_business_advice(model_text: str, question: str) -> str:
    """Keep operational instructions and examples independently of vendor claims."""
    check_services = bool(_SERVICE_CONTEXT.search(question))
    advice: list[str] = []
    price_section = False
    pending_headings: list[tuple[int, str]] = []
    for line in model_text.splitlines():
        if _HEADING.match(line):
            level = len(line.lstrip()) - len(line.lstrip().lstrip("#"))
            while pending_headings and pending_headings[-1][0] >= level:
                pending_headings.pop()
            price_section = bool(_PRICE_HEADING.match(line))
            if not price_section and not _PLAN_CLAIM.search(line):
                pending_headings.append((level, line))
            continue
        kept = []
        for sentence in re.split(r"(?<=[。！？；;])", line):
            if _PLAN_CLAIM.search(sentence):
                continue
            if price_section and (
                _PRICE_ONLY.fullmatch(sentence) or _DENIAL_ONLY.fullmatch(sentence)
            ):
                continue
            if check_services and _SERVICE_CLAIM.search(sentence):
                continue
            kept.append(sentence)
        filtered = "".join(kept)
        if filtered.strip() and pending_headings:
            advice.extend(heading for _, heading in pending_headings)
            pending_headings.clear()
        if filtered.strip() or not line.strip():
            advice.append(filtered)
    return "\n".join(advice).strip()


def stream_commercial_advice(
    question: str, publish: Callable[[str], None]
) -> Callable[[str], None]:
    """Release only completed sentences accepted by the same commercial text filters."""
    from modstore_server.account_license_plans import reject_conflicting_software_quote

    received = ""
    shown = ""
    boundaries = "。！？；;\n"

    def accept(piece: str) -> None:
        nonlocal received, shown
        received += piece
        if not any(mark in piece for mark in boundaries):
            return
        end = max(received.rfind(mark) for mark in boundaries) + 1
        complete = received[:end]
        advice = public_business_advice(complete, question)
        if not advice or not advice.startswith(shown) or advice == shown:
            return
        try:
            reject_conflicting_software_quote(advice)
        except RuntimeError:
            return
        publish(("" if shown else "\n\n") + advice[len(shown) :])
        shown = advice

    return accept


def public_commercial_answer(advice: str, question: str) -> str:
    sections = ["## 当前官方收费与服务边界\n\n" + public_software_price_summary()]
    if re.search(r"试跑|演示", question):
        sections.append(
            "自助试跑环境与无剪辑演示的可用性待确认。可先用脱敏样例列出输入、预期输出与验收条件，再确认能否安排演示。"
        )
    if re.search(r"售后|保障|退款", question):
        sections.append("人工支持范围、响应时限和退款条件须按具体订单或书面服务约定确认。")
    if advice:
        sections.append(advice)
    return "\n\n".join(sections)


def public_terms_fallback(question: str) -> dict[str, Any]:
    """Serve verified facts without incorporating any failed model output."""
    advice = ""
    if re.search(r"试跑|演示", question):
        advice = (
            "### 可手算的订单对账示例（虚构数据）\n\n"
            "在订单表填入订单 DEMO-017、应收 120 元，在回款表填入同一订单号、实收 95 元。"
            "按订单号关联两张表，用应收减去实收。预期输出为 DEMO-017 少收 25 元（120 − 95 = 25）。"
            "把实收改为 120 元重算，预期差额为 0 元。"
        )
    text = "个性化业务分析本轮暂时不可用。\n\n" + public_commercial_answer(advice, question)
    return {
        "success": True,
        "content": text,
        "message": text,
        "answer_source": "official_terms_fallback",
    }


def _render_public_solution(
    db,
    requirements: str,
    summary_steps: tuple[int, ...],
    candidates: dict,
    *,
    include_terms: bool,
    question: str,
) -> dict:
    from modstore_server.agent_butler_api import HTTPException
    from modstore_server.solution_manifest import _PLAN_HEADER, _PLAN_STEPS, workflow_reply

    # Public proposals must come from the validated semantic planner. The
    # legacy delimiter parser remains available for historical/admin handoffs
    # but must never turn a visitor's prose into a public installation plan.
    if (
        not requirements.startswith(_PLAN_HEADER + "\n")
        or "\n" + _PLAN_STEPS + "\n" not in requirements
    ):
        raise HTTPException(503, "本轮尚未生成完整业务方案，请重试。")
    draft = build_solution_manifest(db, requirements, candidates=candidates)
    terms = public_commercial_answer("", question) if include_terms else ""
    text = workflow_reply(
        draft,
        db=db,
        requirements=requirements,
        summary_steps=summary_steps,
        commercial_terms=terms,
        candidates=candidates,
    )
    return {
        "success": True,
        "content": text,
        "message": text,
        "manifest_draft": draft,
        "manifest_requirements": requirements,
        "answer_source": "semantic_solution",
    }


def workflow_reply(
    manifest: dict,
    *,
    db=None,
    requirements: str = "",
    summary_steps: tuple[int, ...] = (),
    commercial_terms: str = "",
    candidates=None,
) -> str:
    from modstore_server.solution_manifest import (
        _PLAN_HEADER,
        _SAFE_ID,
        RECOVERABLE_ERRORS,
        CatalogLookupUnavailable,
        WorkflowTooLarge,
        _customer_step,
        _customer_text,
        _public_manifest_costs,
        _semantic_terms,
        _workflow_intro,
        standard_erp_capability,
    )

    steps = manifest["steps"]
    business_steps = [_customer_step(step["action"]) for step in steps]
    lines = _workflow_intro(business_steps, summary_steps)

    products: list[str] = []
    configuration: list[str] = []
    if db is not None and requirements.startswith(_PLAN_HEADER + "\n"):
        try:
            costs, products, configuration = _public_manifest_costs(
                db, manifest, requirements, candidates=candidates
            )
            lines.extend(costs)
        except RECOVERABLE_ERRORS as exc:
            raise CatalogLookupUnavailable("方案商品及预算核对暂不可用") from exc
    if commercial_terms:
        lines.append("- 您也可以展开「实施明细」，查看官方收费和服务条款。")
    lines.append(
        "\n**下一步**　如果方向合适，请点「查看方案与报价」。"
        "小X会核实现有软件能做哪些事，并列清交付范围和费用，供您决定是否授权实施。"
    )

    # The same read-only configuration is displayed in the website's dedicated
    # dialog and remains readable in plain-text clients. The v1 handoff is unchanged.
    lines.extend(configuration)
    # The official chat folds this final section. Plain-text clients still receive the complete plan.
    lines.extend(["", "## 实施明细", ""])
    for number, (step, (action, details)) in enumerate(zip(steps, business_steps), 1):
        lines.append(f"\n**{number}. {_customer_text(action)}**")
        for label, value in details:
            lines.append(f"- {label}：{_customer_text(value)}")
        names = []
        gaps: list[str] = []
        standard = list(
            dict.fromkeys(
                capability
                for term in _semantic_terms(step["action"])
                if (capability := standard_erp_capability(term))
            )
        )
        for item in step["items"]:
            if item["status"] == "ready":
                name = item["name"]
                if name.casefold() == item["package_id"].casefold():
                    name = "候选 AI 员工" if item["kind"] == "employee" else "候选软件"
                names.append(_customer_text(name))
            elif not (standard and item["name"].startswith("复用标准版轻量 ERP（")):
                gap, _ = _customer_step(item["name"])
                gaps.extend(
                    _customer_text(term)
                    for term in re.split(r"[、；]", gap)
                    if term != action and not _SAFE_ID.fullmatch(term)
                )
        if standard:
            lines.append("- 标准版基础能力：" + "、".join(standard))
        if names:
            lines.append("- 可供选用：" + "、".join(dict.fromkeys(names)))
        if gaps:
            lines.append("- 待核实的功能：" + "、".join(dict.fromkeys(gaps)))
    if any(item["status"] != "ready" for step in steps for item in step["items"]):
        lines.append("\n小X会逐项核实能否用已有软件完成，需要另外配置或开发的部分会写入正式报价。")
    if products:
        lines.extend(["\n**已核实的商品标价**", "", *products])
    if commercial_terms:
        lines.extend(["", commercial_terms])
    lines.append("\n确认报价并正式授权后，您可领取本方案对应的企业邀请码，在小C工作区核销。")
    text = "\n".join(lines)
    if len(text) > 24000:
        raise WorkflowTooLarge("完整方案超出咨询展示容量，请分阶段核对；未截断方案。")
    return text
