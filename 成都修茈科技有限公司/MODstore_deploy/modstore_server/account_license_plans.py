"""XCAGI account-license catalog shared by registration and payment.

VIP/SVIP ``plan_*`` products are usage memberships. Only the ``saas-*``
products below authorize an XCAGI desktop account.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

PERSONAL_PLAN_ID = "saas-personal-free"
STANDARD_PLAN_ID = "saas-permanent-standard"


ACCOUNT_LICENSE_PLANS: tuple[dict[str, Any], ...] = (
    {
        "id": PERSONAL_PLAN_ID,
        "title": "个人使用版",
        "description": "免费使用 XCAGI 桌面端基础功能，不含任何 Mod。",
        "amount_cents": 0,
        "quota_cents": 500,
        "license_type": "free",
        "account_tier": "normal",
        "badge": "免费",
        "features": [
            "桌面端基础功能",
            "验证邮箱且活动预算可用时可领取 5 元 AI 额度",
            "无 Mod 权益",
        ],
    },
    {
        "id": "saas-trial-30",
        "title": "30 天全功能体验",
        "description": "用 30 天完整体验 XCAGI，包含 100 元 AI 使用额度。",
        "amount_cents": 9900,
        "quota_cents": 10000,
        "duration_days": 30,
        "license_type": "trial",
        "expires_behavior": "freeze",
        "account_tier": "normal",
        "badge": "体验",
        "features": ["XCAGI 桌面端完整功能", "30 天使用期", "100 元 AI 使用额度"],
    },
    {
        "id": STANDARD_PLAN_ID,
        "title": "XCAGI 软件买断",
        "description": "3,000 元一次购买，永久使用已购软件；定制按确认的报价收费，AI 调用按量另计。",
        "amount_cents": 300000,
        "quota_cents": 0,
        "license_type": "permanent",
        "account_tier": "normal",
        "badge": "一次购买",
        "features": ["软件永久使用", "无软件续租费", "定制另行报价", "AI 调用按量付费"],
    },
)

# Keep the original metadata for existing grants and in-flight paid orders.
# These products are no longer offered for new checkout.
LEGACY_ACCOUNT_LICENSE_PLANS: tuple[dict[str, Any], ...] = (
    {
        "id": "saas-permanent-starter",
        "title": "企业启航版",
        "description": "适合首次部署 XCAGI 的企业，包含 1 个行业 Mod、四部门 AI 员工配置、上线交付与 1 年维护。",
        "amount_cents": 4999900,
        "license_type": "permanent",
        "account_tier": "normal",
        "badge": "永久使用",
        "features": [
            "永久使用 XCAGI",
            "1 个行业 Mod",
            "四部门 AI 员工配置",
            "1 年维护",
        ],
    },
    {
        "id": "saas-permanent-growth",
        "title": "企业成长版",
        "description": "适合需要多业务协同或现有系统对接的企业，包含专属 AI 员工训练与 2 年维护。",
        "amount_cents": 9999900,
        "license_type": "permanent",
        "account_tier": "pro",
        "badge": "永久使用",
        "features": [
            "永久使用 XCAGI",
            "多行业 Mod 组合",
            "现有系统对接",
            "专属 AI 员工训练",
            "2 年维护",
        ],
    },
    {
        "id": "saas-permanent-max",
        "title": "集团协同版",
        "description": "适合多组织、多分支机构协同的集团企业，包含集团架构支持与 3 年维护。",
        "amount_cents": 49999900,
        "license_type": "permanent",
        "account_tier": "max",
        "badge": "永久使用",
        "features": ["永久使用 XCAGI", "集团多组织架构", "多分支协同", "3 年维护"],
    },
    {
        "id": "saas-permanent-ultra",
        "title": "企业旗舰版",
        "description": "适合需要深度定制与长期技术保障的企业，包含源码托管、二次开发授权与 99.9% SLA。",
        "amount_cents": 99999900,
        "license_type": "permanent",
        "account_tier": "ultra",
        "badge": "永久使用",
        "features": ["永久使用 XCAGI", "源码托管", "二次开发授权", "99.9% SLA"],
    },
)

_BY_ID = {str(plan["id"]): plan for plan in (*ACCOUNT_LICENSE_PLANS, *LEGACY_ACCOUNT_LICENSE_PLANS)}
_LEGACY_IDS = frozenset(str(plan["id"]) for plan in LEGACY_ACCOUNT_LICENSE_PLANS)


def account_license_plan(plan_id: str | None) -> dict[str, Any] | None:
    row = _BY_ID.get((plan_id or "").strip())
    return dict(row) if row else None


def is_account_license_plan_id(plan_id: str | None) -> bool:
    return (plan_id or "").strip() in _BY_ID


def is_legacy_account_license_plan_id(plan_id: str | None) -> bool:
    return (plan_id or "").strip() in _LEGACY_IDS


def account_license_priority(plan_id: str | None) -> tuple[int, int, int]:
    """Select durable purchased access before a newer trial or lower tier."""
    plan = account_license_plan(plan_id) or {}
    return (
        {"free": 0, "trial": 1, "permanent": 2}.get(str(plan.get("license_type")), -1),
        {"normal": 0, "pro": 1, "max": 2, "ultra": 3}.get(str(plan.get("account_tier")), 0),
        int(is_legacy_account_license_plan_id(plan_id)),
    )


def account_license_plan_rows() -> list[dict[str, Any]]:
    """Seed current and historical rows without rewriting order snapshots."""

    return [
        {
            "id": str(plan["id"]),
            "name": str(plan["title"]),
            "description": str(plan["description"]),
            "price": int(plan["amount_cents"]) / 100,
            "features_json": json.dumps(plan.get("features") or [], ensure_ascii=False),
            "quotas_json": "{}",
        }
        for plan in (*ACCOUNT_LICENSE_PLANS, *LEGACY_ACCOUNT_LICENSE_PLANS)
    ]


def public_account_license_plans() -> list[dict[str, Any]]:
    return [
        {
            **dict(plan),
            "name": str(plan["title"]),
            "price": int(plan["amount_cents"]) / 100,
            "catalog": "account_license",
        }
        for plan in ACCOUNT_LICENSE_PLANS
    ]


def public_commercial_terms() -> dict[str, Any]:
    """Read the packaged projection of FHD/config/saas_plans.json."""
    path = Path(__file__).with_name("data") / "commerce_terms.generated.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Invalid packaged commercial terms")
    return dict(data)


def public_personal_experience_summary() -> str:
    """Describe the current personal license, not an enterprise trial."""
    plan = account_license_plan(PERSONAL_PLAN_ID) or {}
    amount = plan.get("amount_cents")
    if type(amount) is not int or amount != 0 or plan.get("license_type") != "free":
        return "我暂时没能确认个人版的免费体验权益，您可以先看看[官网价格说明](/pricing.html)。"
    quota = plan.get("quota_cents")
    quota_note = (
        f"验证邮箱后，如果活动还有预算，您还可以领取 {quota / 100:g} 元 AI 额度。"
        if type(quota) is int and quota > 0
        else ""
    )
    return (
        "**个人免费体验**：¥0，您可以先下载 XCAGI，和小C聊聊，体验基础聊天和记忆功能。"
        "个人版不能使用企业业务模块，也不能使用任何 Mod；"
        "如果想体验公司的业务，可以考虑企业体验版，付费 Mod 需要另购。"
        + quota_note
        + "[免费体验个人版](/market/account-plans?plan=saas-personal-free&source=official-site)"
    )


def public_site_demo_summary() -> str:
    """Reference the published homepage control; do not claim live acceptance."""
    return (
        "想先看看 XCAGI 用起来是什么样？打开[官网首页](/#home-workspace-preview)，"
        "在桌面工作台旁点一下“播放演示”就行。"
        "如果视频暂时打不开，您也可以先点开工作台图片，看看实际界面。"
        "这里是普通产品介绍，不是已通过验收的无剪辑业务演示。"
        "如果您想看完整的业务演示，或者用自己的数据试跑，还需要另行确认能否安排。"
    )


def public_software_checkout_blocks(*, include_headings: bool = True) -> dict[str, str]:
    """Render complete checkout sections from the current account-license catalog."""
    blocks: dict[str, str] = {}
    trial = account_license_plan("saas-trial-30")
    if trial and all(
        isinstance(trial.get(key), int) for key in ("amount_cents", "duration_days", "quota_cents")
    ):
        heading = f"## {trial['duration_days']} 天全功能体验\n\n" if include_headings else ""
        blocks["saas-trial-30"] = (
            heading + f"{trial['duration_days']} 天全功能体验 {trial['amount_cents'] / 100:,g} 元，"
            f"含 {trial['quota_cents'] / 100:,g} 元 AI 使用额度。"
            f"[购买 ¥{trial['amount_cents'] / 100:,g} 企业体验]"
            f"(/market/account-plans?plan={trial['id']}&source=official-site)。"
        )
    plan = account_license_plan(STANDARD_PLAN_ID)
    if plan:
        heading = "## 标准软件买断\n\n" if include_headings else ""
        blocks[STANDARD_PLAN_ID] = (
            heading
            + f"XCAGI 标准软件买断为 {plan['amount_cents'] / 100:,g} 元，一次付费，永久使用已购标准功能，"
            "含客户、商品、订单与出货管理及 AI 入口。"
            f"[购买 ¥{plan['amount_cents'] / 100:,g} 软件买断]"
            f"(/market/account-plans?plan={plan['id']}&source=official-site)。"
        )
    return blocks


def public_software_price_summary(*, for_checkout: bool = False) -> str:
    """Quote the active checkout catalog and published public product entry points."""
    plan = account_license_plan(STANDARD_PLAN_ID)
    terms = public_commercial_terms()
    parts = (
        ["可以直接在以下官方购买页开通，无需先填写业务需求表或等待人工回访。"]
        if for_checkout
        else []
    )
    checkout = public_software_checkout_blocks(include_headings=for_checkout)
    if for_checkout:
        parts.extend(checkout.values())
    elif STANDARD_PLAN_ID in checkout:
        parts.append(checkout[STANDARD_PLAN_ID])
    if plan:
        if "无软件续租费" in plan.get("features", []):
            parts.append("已购标准软件无软件续租费。")
    minimum = terms.get("customization_from_cents")
    if isinstance(minimum, int) and minimum >= 0:
        parts.append(f"业务定制 {minimum / 100:,g} 元起，确认交付内容、验收方式和总报价后下单。")
    else:
        parts.append("本轮未能读取定制起价，请以官网最新确认的正式条款为准。")
    if terms.get("ai_billing") == "usage":
        parts.append(terms.get("ai_description") or "AI 使用费按实际用量另计。")
    if not for_checkout:
        parts.append(public_personal_experience_summary())
        if "saas-trial-30" in checkout:
            parts.append(checkout["saas-trial-30"])
    if for_checkout:
        parts.append(
            "**付款与开通**：打开对应购买页，确认所选方案；未登录时先登录或注册，"
            "返回该方案后点击购买，按收银台提示完成支付。"
            "只有收银台确认支付成功、方案已生效后，才算开通；随后用同一市场账号登录 XCAGI 桌面端。"
            "企业体验与买断沿以上入口购买，不需要选择 ¥0 个人版。"
            "特殊格式对账、考勤规则等定制需求仍需另行确认范围和报价，不因软件付款即视为交付。"
        )
    else:
        parts.append("企业体验商品不等于已核实的独立自助试跑环境或无剪辑演示。")
        parts.append(public_site_demo_summary())
    parts.append("查看[官网价格说明](/pricing.html)。")
    return "\n\n".join(parts)


__all__ = [
    "ACCOUNT_LICENSE_PLANS",
    "LEGACY_ACCOUNT_LICENSE_PLANS",
    "account_license_plan",
    "account_license_priority",
    "account_license_plan_rows",
    "is_account_license_plan_id",
    "is_legacy_account_license_plan_id",
    "public_account_license_plans",
    "public_commercial_terms",
    "public_software_checkout_blocks",
    "public_software_price_summary",
    "public_personal_experience_summary",
    "public_site_demo_summary",
]


def reject_conflicting_software_quote(text: str) -> None:
    """Reject explicit model-generated software prices contradicting active terms.

    This deliberately does not classify arbitrary amounts in a customer's budget.
    The authoritative server-rendered section remains the source of price facts.
    """
    plan = account_license_plan(STANDARD_PLAN_ID) or {}
    terms = public_commercial_terms()
    claims = (
        (r"买断(?:价格|价|费用|收费)?", plan.get("amount_cents")),
        (r"定制(?:服务)?(?:起价|价格|费用|收费)?", terms.get("customization_from_cents")),
    )
    for label, cents in claims:
        for match in re.finditer(
            label
            + r"\s*(?:为|是|[:：]|需|只需)?\s*[¥￥]?\s*(\d[\d,，]*(?:\.\d{1,2})?)\s*(?:元|人民币|起)",
            text,
        ):
            amount = Decimal(match.group(1).replace(",", "").replace("，", ""))
            if type(cents) is not int or amount * 100 != cents:
                raise RuntimeError("模型报价与现售条款不一致")
