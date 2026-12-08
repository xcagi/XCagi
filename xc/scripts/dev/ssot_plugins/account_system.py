"""account-system 域适配器：校验产品端/账号/行业/Persona SSOT 一致性。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

_FHD_ROOT = Path(__file__).resolve().parents[3]
if str(_FHD_ROOT) not in sys.path:
    sys.path.insert(0, str(_FHD_ROOT))
from app.domain.app_pure.account_tier_derivation import BUDGET_RANGES, derive_account_tier
from scripts.dev.modstore_contract import contract_root
from scripts.dev.ssot_plugins.plugin_base import ROOT, load_registry

ACCOUNT_DOC = ROOT / "docs" / "account_system_ssot.md"
SSOT_INDEX = ROOT / "docs" / "SSOT_INDEX.md"
SAAS_PLANS = ROOT / "config" / "saas_plans.json"
INDUSTRY_PRESETS = ROOT / "config" / "industry_presets.json"
INDUSTRY_BASELINE = ROOT / "config" / "industry_baseline.json"
INDUSTRY_ALIASES = ROOT / "config" / "industry_mod_aliases.json"
LOGIN_ACTIONS = ROOT / "frontend" / "src" / "components" / "login" / "LoginAccountActions.vue"
ADMIN_VIEW = ROOT / "frontend" / "src" / "views" / "AdminEntitlementsView.vue"
AUTH_API = ROOT / "frontend" / "src" / "api" / "auth.ts"
SITE_ROOT = ROOT.parent / "成都修茈科技有限公司"
OFFICIAL_SITE = SITE_ROOT / "index.html"
OFFICIAL_SITE_PRICING = SITE_ROOT / "pricing.html"
COMMERCE_TERMS_MIRRORS = (
    Path("modstore_server/data/commerce_terms.generated.json"),
    Path("java_payment_service/src/main/resources/commerce_terms.generated.json"),
)
ACCOUNT_LICENSE_VIEW = Path("market/src/views/public/AccountLicensePlansView.vue")
MARKET_REGISTER_VIEW = Path("market/src/views/public/RegisterView.vue")
PAYMENT_CHECKOUT_VIEW = Path("market/src/views/PaymentCheckoutView.vue")
ACCOUNT_LICENSE_CATALOG = Path("modstore_server/account_license_plans.py")
BUDGET_FRONT_FILES = (ADMIN_VIEW, AUTH_API)

EXPECTED_BUDGETS = ("1–5 万", "5–10 万", "10–50 万", "50–100 万")
LEGACY_BUDGETS = ("5 万以内", "5–20 万", "20–50 万", "50 万以上")
EXPECTED_PUBLIC_PLAN_TITLES = {
    "saas-personal-free": "个人使用版",
    "saas-trial-30": "30 天全功能体验",
    "saas-permanent-standard": "XCAGI 软件买断",
}
EXPECTED_LEGACY_PLANS = {
    "saas-permanent-starter": (4999900, "normal"),
    "saas-permanent-growth": (9999900, "pro"),
    "saas-permanent-max": (49999900, "max"),
    "saas-permanent-ultra": (99999900, "ultra"),
}
PROHIBITED_PUBLIC_COPY = (
    "VIP / SVIP",
    "不代替账号授权",
    "账号授权生效",
    "注册只完成账号开立",
    "永久授权 ·",
)
EXPECTED_PRESET_IDS = (
    "通用",
    "饰品包装",
    "涂料",
    "批发",
    "电商",
    "餐饮",
    "物流",
    "管理端",
)
REGISTERABLE_INDUSTRIES = tuple(i for i in EXPECTED_PRESET_IDS if i != "管理端")
REQUIRED_DOC_SNIPPETS = (
    "## 零、产品端与分发矩阵",
    "## 一、四维真相源",
    "### 2.6 账号类型总表",
    "### 2.7 管理账号体系",
    "### 2.8 行业体系",
    "### 2.9 人格体系",
    "RBAC/租户隔离 > 账号类型 > 行业授权 > 档位/VIP > 端能力 > 任务偏好",
)


def _display_path(path: Path) -> Path:
    for base in (ROOT, ROOT.parent):
        try:
            return path.relative_to(base)
        except ValueError:
            continue
    return path


def _read_text(path: Path, errors: list[str]) -> str:
    if not path.is_file():
        errors.append(f"缺少文件: {_display_path(path)}")
        return ""
    return path.read_text(encoding="utf-8")


def _load_json(path: Path, errors: list[str]) -> dict[str, Any]:
    if not path.is_file():
        errors.append(f"缺少 JSON: {path.relative_to(ROOT)}")
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        errors.append(f"{path.relative_to(ROOT)} JSON 无效: {exc}")
        return {}
    if not isinstance(data, dict):
        errors.append(f"{path.relative_to(ROOT)} 顶层必须是 object")
        return {}
    return data


def _plan_by_id(plans: list[dict[str, Any]], plan_id: str) -> dict[str, Any] | None:
    for plan in plans:
        if plan.get("id") == plan_id:
            return plan
    return None


def _check_registry(errors: list[str]) -> None:
    domains = load_registry()
    domain = next((d for d in domains if d.get("name") == "account-system"), None)
    if not domain:
        errors.append("config/ssot.yaml 未登记 account-system 域")
        return
    if domain.get("ssot") != "xc/docs/account_system_ssot.md":
        errors.append("account-system.ssot 必须指向 xc/docs/account_system_ssot.md")
    if "account_system.py check" not in str(domain.get("check") or ""):
        errors.append("account-system.check 必须调用 account_system.py check")


def _check_doc(errors: list[str]) -> None:
    text = _read_text(ACCOUNT_DOC, errors)
    if not text:
        return
    for snippet in REQUIRED_DOC_SNIPPETS:
        if snippet not in text:
            errors.append(f"account_system_ssot.md 缺少片段: {snippet}")
    index_text = _read_text(SSOT_INDEX, errors)
    if "account_system_ssot.md" not in index_text:
        errors.append("SSOT_INDEX.md 未登记 account_system_ssot.md")


def _check_budgets(errors: list[str]) -> None:
    if tuple(BUDGET_RANGES) != EXPECTED_BUDGETS:
        errors.append(f"BUDGET_RANGES={BUDGET_RANGES!r}，应为 {EXPECTED_BUDGETS!r}")
    for budget in (*EXPECTED_BUDGETS, *LEGACY_BUDGETS, "", "未知预算"):
        got = derive_account_tier(budget)
        if got != "normal":
            errors.append(f"derive_account_tier({budget!r})={got!r}，预算不能授予高级授权")

    cfg = _load_json(SAAS_PLANS, errors)
    if cfg.get("budget_permanent_map"):
        errors.append("新售软件不得按预算推荐旧四档")

    plans_raw = cfg.get("plans") or []
    plans = [p for p in plans_raw if isinstance(p, dict)]
    if {p.get("id") for p in plans} != set(EXPECTED_PUBLIC_PLAN_TITLES):
        errors.append("公开软件目录只允许免费个人、99 元体验和 3000 元买断")
    for plan_id, expected_title in EXPECTED_PUBLIC_PLAN_TITLES.items():
        plan = _plan_by_id(plans, plan_id)
        if not plan:
            errors.append(f"saas_plans.json 缺少 {plan_id}")
        elif plan.get("title") != expected_title:
            errors.append(f"{plan_id}.title={plan.get('title')!r}，应为 {expected_title!r}")
    trial = _plan_by_id(plans, "saas-trial-30")
    if not trial:
        errors.append("saas_plans.json 缺少 saas-trial-30")
    else:
        expected_trial = {
            "amount_cents": 9900,
            "quota_cents": 10000,
            "duration_days": 30,
            "license_type": "trial",
            "expires_behavior": "freeze",
            "account_tier": "normal",
        }
        for key, expected in expected_trial.items():
            if trial.get(key) != expected:
                errors.append(f"saas-trial-30.{key}={trial.get(key)!r}，应为 {expected!r}")

    standard = _plan_by_id(plans, "saas-permanent-standard") or {}
    for key, expected in {
        "amount_cents": 300000,
        "quota_cents": 0,
        "license_type": "permanent",
        "account_tier": "normal",
    }.items():
        if standard.get(key) != expected:
            errors.append(f"saas-permanent-standard.{key} 应为 {expected!r}")
    legacy = [p for p in cfg.get("legacy_plans", []) if isinstance(p, dict)]
    for plan_id, (amount, tier) in EXPECTED_LEGACY_PLANS.items():
        plan = _plan_by_id(legacy, plan_id) or {}
        if (plan.get("amount_cents"), plan.get("account_tier")) != (amount, tier):
            errors.append(f"历史 SKU {plan_id} 的金额/授权元数据必须保留供旧单履约")
    terms = cfg.get("commercial_terms")
    if not isinstance(terms, dict) or terms.get("customization_from_cents") != 99900:
        errors.append("commercial_terms.customization_from_cents 应为 99900")
    if not isinstance(terms, dict) or terms.get("ai_billing") != "usage":
        errors.append("commercial_terms.ai_billing 必须保持按量收费")
    # Release blocker: campaign fulfillment/eligibility/refunds are not implemented.
    # Remove only with the approved end-to-end fulfillment contract and its tests.
    campaign = terms.get("launch_campaign") if isinstance(terms, dict) else None
    if (
        not isinstance(campaign, dict)
        or campaign.get("enabled") is not False
        or campaign.get("starts_at") is not None
        or campaign.get("ends_at") is not None
        or campaign.get("benefits") != []
    ):
        errors.append("首发权益尚无正式履约证据，必须保持禁用、空日期及空权益")
    budget_pattern = re.compile("|".join(re.escape(b) for b in EXPECTED_BUDGETS))
    admin_split_dir = ADMIN_VIEW.parent / "admin-entitlements"
    for path in BUDGET_FRONT_FILES:
        texts = [_read_text(path, errors)]
        if path == ADMIN_VIEW:
            # AdminEntitlementsView.vue 已按源码棘轮拆分，BUDGET_RANGE_OPTIONS 移入
            # admin-entitlements/types.ts；档位检查需覆盖视图 + 拆分目录全部 .ts/.vue。
            split_paths = sorted(admin_split_dir.glob("*.ts")) + sorted(
                admin_split_dir.glob("*.vue")
            )
            texts.extend(_read_text(extra, errors) for extra in split_paths)
        if any(not t for t in texts):
            continue
        text = "\n".join(texts)
        found = set(budget_pattern.findall(text))
        missing = set(EXPECTED_BUDGETS) - found
        if missing:
            errors.append(f"{_display_path(path)} 缺少新档位: {sorted(missing)}")
        leaked_legacy = [b for b in LEGACY_BUDGETS if b in text]
        if leaked_legacy:
            errors.append(f"{_display_path(path)} 仍包含旧档位: {leaked_legacy}")

    login_actions_text = _read_text(LOGIN_ACTIONS, errors)
    if "marketRegisterUrl" not in login_actions_text:
        errors.append(f"{_display_path(LOGIN_ACTIONS)} 缺少市场注册入口")


def _check_market_and_site(errors: list[str]) -> None:
    terms = _load_json(SAAS_PLANS, errors).get("commercial_terms")
    try:
        market = contract_root()
    except ValueError as exc:
        errors.append(str(exc))
        return
    for relative in COMMERCE_TERMS_MIRRORS:
        mirror = market / relative
        text = _read_text(mirror, errors)
        try:
            if text and json.loads(text) != terms:
                errors.append(f"{_display_path(mirror)} 与 commercial_terms 不一致，请运行 sync")
        except json.JSONDecodeError:
            errors.append(f"{_display_path(mirror)} JSON 无效")

    license_view_text = _read_text(market / ACCOUNT_LICENSE_VIEW, errors)
    for snippet in (
        "paymentAccountPlans",
        "saas-permanent-standard",
        "commercial_terms",
    ):
        if snippet not in license_view_text:
            errors.append(
                f"{_display_path(market / ACCOUNT_LICENSE_VIEW)} 缺少购买流程契约: {snippet}"
            )

    public_texts = {
        market / ACCOUNT_LICENSE_VIEW: license_view_text,
        market / MARKET_REGISTER_VIEW: _read_text(market / MARKET_REGISTER_VIEW, errors),
        market / PAYMENT_CHECKOUT_VIEW: _read_text(market / PAYMENT_CHECKOUT_VIEW, errors),
        market / ACCOUNT_LICENSE_CATALOG: _read_text(market / ACCOUNT_LICENSE_CATALOG, errors),
    }
    for path, text in public_texts.items():
        for prohibited in PROHIBITED_PUBLIC_COPY:
            if prohibited in text:
                errors.append(f"{_display_path(path)} 包含内部解释词: {prohibited}")

    market_registration_text = public_texts[market / MARKET_REGISTER_VIEW]
    for snippet in ("创建 XCAGI 账号",):
        if snippet not in market_registration_text:
            errors.append(
                f"{_display_path(market / MARKET_REGISTER_VIEW)} 缺少注册流程文案: {snippet}"
            )

    checkout_text = public_texts[market / PAYMENT_CHECKOUT_VIEW]
    for snippet in ("完成支付", "更新支付结果", "你的 XCAGI 方案已生效"):
        if snippet not in checkout_text:
            errors.append(
                f"{_display_path(market / PAYMENT_CHECKOUT_VIEW)} 缺少支付流程文案: {snippet}"
            )

    catalog_text = public_texts[market / ACCOUNT_LICENSE_CATALOG]
    for title in EXPECTED_PUBLIC_PLAN_TITLES.values():
        if title not in catalog_text:
            errors.append(
                f"{_display_path(market / ACCOUNT_LICENSE_CATALOG)} 缺少方案名称: {title}"
            )

    for path in (OFFICIAL_SITE, OFFICIAL_SITE_PRICING):
        text = _read_text(path, errors)
        for snippet in (
            'data-ssot-price="saas-permanent-standard"',
            'data-ssot-price="saas-trial-30"',
            'data-ssot="customization-from"',
            "XCAGI 软件买断",
            "业务定制",
            "AI 使用费",
            "/market/account-plans?plan=saas-permanent-standard",
        ):
            if snippet not in text:
                errors.append(f"{_display_path(path)} 缺少统一购买契约: {snippet}")
        for plan_id in EXPECTED_LEGACY_PLANS:
            if f"/market/account-plans?plan={plan_id}" in text:
                errors.append(f"{_display_path(path)} 仍在出售退役 SKU {plan_id}")


def _check_industries(errors: list[str]) -> None:
    presets = _load_json(INDUSTRY_PRESETS, errors)
    baseline = _load_json(INDUSTRY_BASELINE, errors)
    _load_json(INDUSTRY_ALIASES, errors)

    company = presets.get("company_industry_catalog") or {}
    options = company.get("options") or []
    categories = company.get("categories") or []
    ids = [item.get("id") for item in options if isinstance(item, dict)]
    category_ids = [item.get("id") for item in categories if isinstance(item, dict)]
    if len(ids) != 63 or len(set(ids)) != 63 or len(ids) != len(options):
        errors.append("企业行业目录必须包含 63 个唯一预设选项")
    if len(category_ids) != 9 or len(set(category_ids)) != 9:
        errors.append("企业行业目录必须包含 9 个唯一行业分类")
    if {"管理端", "考勤", "attendance-industry"}.intersection(ids):
        errors.append("系统 Mod 和平台账号身份不得出现在企业行业目录")
    if any(
        not isinstance(item, dict) or item.get("categoryId") not in category_ids
        for item in options
    ):
        errors.append("企业行业选项必须属于权威分类")
    if not set(REGISTERABLE_INDUSTRIES).issubset(ids):
        errors.append("现有初始化行业必须包含在统一企业行业目录中")

    preset_ids = tuple(presets.get("preset_ids") or ())
    # UI vocabulary may grow independently of the legacy bundled industry seeds.
    # Identity options, vocabulary entries and installable packages are separate.
    if (
        any(not isinstance(i, str) or not i for i in preset_ids)
        or len(preset_ids) != len(set(preset_ids))
        or not set(EXPECTED_PRESET_IDS).issubset(preset_ids)
        or not set(preset_ids).issubset(set(ids) | {"管理端"})
    ):
        errors.append("industry_presets.preset_ids 必须唯一，包含兼容词表且来自权威行业目录")

    preset_map = presets.get("presets") or {}
    if not isinstance(preset_map, dict):
        errors.append("industry_presets.presets 必须是 object")
        preset_map = {}
    # Historical runtime vocabulary is readable, never an active selection ID.
    for industry_id in (*preset_ids, *(baseline.get("legacy_only_industry_ids") or [])):
        item = preset_map.get(industry_id)
        if not isinstance(item, dict):
            errors.append(f"industry_presets.presets 缺少 {industry_id}")
            continue
        for key in (
            "id",
            "name",
            "scenario",
            "welcomeIntro",
            "quickButtons",
            "uiLabels",
        ):
            if key not in item:
                errors.append(f"industry_presets.{industry_id} 缺少 {key}")

    open_ids = baseline.get("onboarding_open_industry_ids") or []
    if not isinstance(open_ids, list):
        errors.append("industry_baseline.onboarding_open_industry_ids 必须是 list")
        open_ids = []
    for industry_id in open_ids:
        if industry_id not in ids:
            errors.append(f"开放行业 {industry_id!r} 不在企业可注册行业内")

    packages = baseline.get("industry_packages") or {}
    if not isinstance(packages, dict):
        errors.append("industry_baseline.industry_packages 必须是 object")
        packages = {}
    for industry_id in open_ids:
        item = packages.get(industry_id)
        if not isinstance(item, dict) or not item.get("mod_id"):
            errors.append(f"开放行业 {industry_id} 缺少 industry_packages.{industry_id}.mod_id")

    industries = baseline.get("industries") or {}
    if not isinstance(industries, dict):
        errors.append("industry_baseline.industries 必须是 object")
        industries = {}
    for industry_id in dict.fromkeys((*REGISTERABLE_INDUSTRIES, *open_ids)):
        if industry_id not in industries:
            errors.append(f"industry_baseline.industries 缺少 {industry_id}")


def check_drift(*, host_only: bool = False) -> int:
    errors: list[str] = []
    _check_registry(errors)
    _check_doc(errors)
    _check_budgets(errors)
    _check_industries(errors)
    if not host_only:
        _check_market_and_site(errors)

    if errors:
        print(f"account-system: {len(errors)} 处漂移", flush=True)
        for error in errors[:50]:
            print(f"  - {error}", flush=True)
        if len(errors) > 50:
            print(f"  ... 还有 {len(errors) - 50} 条", flush=True)
        return 1
    scope = "宿主" if host_only else "宿主、商店及官网"
    print(f"account-system: OK（{scope}账号契约）", flush=True)
    return 0


def run(
    action: str, domain: dict[str, Any], *, dry_run: bool = True, host_only: bool = False
) -> int:
    if action == "check":
        return check_drift(host_only=host_only)
    if action == "sync":
        terms = json.loads(SAAS_PLANS.read_text(encoding="utf-8"))["commercial_terms"]
        if not isinstance(terms, dict):
            raise ValueError("commercial_terms 必须为 object")
        try:
            market = contract_root()
        except ValueError as exc:
            print(f"account-system: {exc}", file=sys.stderr)
            return 1
        for relative in COMMERCE_TERMS_MIRRORS:
            path = market / relative
            if not dry_run:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    json.dumps(terms, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            print(
                f"account-system: {'将同步' if dry_run else '已同步'} {_display_path(path)}",
                flush=True,
            )
        return 0
    return 2


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "check"
    raise SystemExit(
        run(action, {}, dry_run="--apply" not in sys.argv, host_only="--host-only" in sys.argv)
    )
