"""按行业聚合「要补哪些基础线」——供首启引导与扩展市场推荐。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, cast

from app.infrastructure import mods
from app.infrastructure.mods.manifest import is_host_dependency
from app.mod_sdk.host_profile import read_config_object as _load_json
from app.mod_sdk.host_profile import resolve_fhd_config_dir
from app.mod_sdk.industry_baseline_plans import (
    build_industry_baseline_plan,
)
from app.mod_sdk.industry_baseline_plans import (
    ensure_industries_selectable as _ensure_industries_selectable,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS

_installed_mod_ids = mods.installed_mod_ids


def _read_industry_baseline(path: Path) -> dict[str, Any] | None:
    doc = _load_json(path)
    return doc if doc and isinstance(doc.get("industries"), dict) else None


@lru_cache(maxsize=1)
def _load_industry_baseline_cached(path: Path, stamp: tuple[int, ...]) -> dict[str, Any] | None:
    return _read_industry_baseline(path)


def load_industry_baseline_document() -> dict[str, Any]:
    cfg = resolve_fhd_config_dir()
    if cfg:
        path = cfg / "industry_baseline.json"
        try:
            stat = path.stat()
        except OSError:
            pass
        else:
            doc = _load_industry_baseline_cached(
                path, (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            )
            if doc is not None:
                return doc
            _load_industry_baseline_cached.cache_clear()
    return {
        "schema_version": 1,
        "core_mod_ids": ["xcagi-planner-bridge", "xcagi-neuro-bus-bridge"],
        "mod_labels": {},
        "industries": {
            "通用": {
                "host_mod_ids": ["xcagi-erp-domain-bridge"],
                "optional_host_mod_ids": [],
                "industry_mod_ids": [],
            }
        },
    }


def _dedupe(seq: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in seq:
        mid = str(raw or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        out.append(mid)
    return out


def _is_legacy_only_industry(iid: str, doc: dict[str, Any]) -> bool:
    legacy_ids = doc.get("legacy_only_industry_ids")
    if not isinstance(legacy_ids, list) or not legacy_ids:
        legacy_ids = ["考勤"]
    return iid in legacy_ids


def is_legacy_only_industry(industry_id: str) -> bool:
    """Legacy industry bindings may be read, but are not new industry choices."""
    return _is_legacy_only_industry(
        str(industry_id or "").strip(), load_industry_baseline_document()
    )


def industry_choice_error(industry_id: str, user: Any) -> str:
    """Validate new enterprise identity writes against the current source classification."""
    iid = str(industry_id or "").strip()
    tier = user.get("tier") if isinstance(user, dict) else getattr(user, "tier", None)
    if iid and iid == {"personal": "通用", "admin": "管理端"}.get(tier):
        return ""
    cfg = resolve_fhd_config_dir()
    doc = _read_industry_baseline(cfg / "industry_baseline.json") if cfg else None
    if not doc:
        return "行业分类配置不可用，请恢复后重试"
    systems = doc.get("system_mod_ids")
    legacy = doc.get("legacy_only_industry_ids")
    if not systems or not legacy or not doc.get("industries") or any(
        not isinstance(group, list) or
        any(not isinstance(item, str) or not item or item != item.strip() for item in group)
        for group in (systems, legacy)
    ):
        return "行业分类配置不可用，请恢复后重试"
    if iid in systems or (iid in legacy and _user_industry_id(user) != iid):
        return "系统 Mod 不能作为企业行业，请选择企业实际所属行业"
    return ""


def is_new_industry_choice_allowed(industry_id: str, user: Any) -> bool:
    return not industry_choice_error(industry_id, user)


def _industry_row(industry_id: str) -> dict[str, Any]:
    doc = load_industry_baseline_document()
    industries = doc.get("industries") or {}
    key = str(industry_id or "").strip() or "通用"
    row = industries.get(key)
    if isinstance(row, dict):
        return row
    fallback = industries.get("通用")
    return cast("dict[str, Any]", fallback) if isinstance(fallback, dict) else {}


def _industry_package(industry_id: str) -> dict[str, Any]:
    doc = load_industry_baseline_document()
    packages = doc.get("industry_packages") or {}
    row = packages.get(str(industry_id or "").strip())
    return row if isinstance(row, dict) else {}


def _industry_package_mod_ids_for(industry_key: str) -> list[str]:
    pkg = _industry_package(industry_key)
    mid = str(pkg.get("mod_id") or "").strip()
    return [mid] if mid else []


def _industry_capability_mod_ids_for(row: dict[str, Any]) -> list[str]:
    """行业可组合的通用业务模块；不改变客户所属行业。"""
    return _dedupe([str(x) for x in (row.get("capability_mod_ids") or []) if x])


def _industry_mod_ids_for(industry_key: str, row: dict[str, Any]) -> list[str]:
    """兼容字段：规范行业包、通用业务模块与旧清单的并集。

    旧 ``industry_mod_ids`` 在已有规范行业包时只是一份历史镜像，不能再
    追加成第二个行业包；没有规范行业包时则继续作为兼容回退。
    """
    package_mod_ids = _industry_package_mod_ids_for(industry_key)
    legacy_mod_ids = (
        []
        if package_mod_ids
        else _dedupe([str(x) for x in (row.get("industry_mod_ids") or []) if x])
    )
    return _dedupe(package_mod_ids + legacy_mod_ids + _industry_capability_mod_ids_for(row))


def _label_for_mod(mod_id: str, industry_key: str, labels: dict[str, str]) -> str:
    pkg = _industry_package(industry_key)
    if str(pkg.get("mod_id") or "").strip() == mod_id:
        name = str(pkg.get("product_name") or "").strip()
        if name:
            return name
    return labels.get(mod_id, mod_id)


def _read_mod_manifest_json(mod_id: str) -> dict[str, Any]:
    try:
        from app.infrastructure.mods.mod_manager import get_mod_manager

        mm = get_mod_manager()
        mod_path = mm.resolve_mod_directory(mod_id)
        if not mod_path:
            return {}
        import json
        mf = Path(mod_path) / "manifest.json"
        if not mf.is_file():
            return {}
        data = json.loads(mf.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except RECOVERABLE_ERRORS:
        return {}


def _custom_line_spec(industry_mod_id: str) -> tuple[str, list[str]]:
    """从行业/定制 Mod manifest 读取定制线 hint 与额外 mod id（不含行业包本身）。"""
    mid = str(industry_mod_id or "").strip()
    if not mid:
        return "按行业定制 Mod 加载；装后菜单与 AI 员工随行业变化", []
    data = _read_mod_manifest_json(mid)
    onboarding = data.get("onboarding") if isinstance(data.get("onboarding"), dict) else {}
    if not isinstance(onboarding, dict):
        onboarding = {}
    hint = str(onboarding.get("custom_line_hint") or onboarding.get("hint") or "").strip()
    if not hint:
        hint = "按行业定制 Mod 加载；装后菜单与 AI 员工随行业变化"
    raw_ids = onboarding.get("custom_mod_ids")
    if raw_ids is None:
        raw_ids = data.get("custom_mod_ids")
    extra = _dedupe([str(x) for x in (raw_ids or []) if x and str(x).strip() != mid])
    # manifest dependencies 中除 xcagi 外的 Mod 依赖也纳入定制线
    deps = data.get("dependencies") if isinstance(data.get("dependencies"), dict) else {}
    for dep_id in deps or []:
        dep = str(dep_id or "").strip()
        if dep and not is_host_dependency(dep) and dep != mid:
            extra.append(dep)
    return hint, _dedupe(extra)


def _mod_installed(mod_id: str, installed: set[str]) -> bool:
    mid = str(mod_id or "").strip()
    if not mid:
        return False
    if mid in installed:
        return True
    try:
        from app.mod_sdk.industry_mod_aliases import canonical_mod_id, legacy_mod_ids_for

        cid = canonical_mod_id(mid)
        if cid in installed:
            return True
        for leg in legacy_mod_ids_for(cid):
            if leg in installed:
                return True
    except RECOVERABLE_ERRORS:
        pass
    return False


def _custom_employee_extension_ids(
    industry_key: str,
    row: dict[str, Any],
    doc: dict[str, Any],
) -> list[str]:
    """账号定制阶段随定制 Mod 一并安装的 AI 员工桥接（非侧栏基准线）。"""
    doc_level = _dedupe([str(x) for x in (doc.get("custom_employee_extension_mod_ids") or []) if x])
    row_level = _dedupe([str(x) for x in (row.get("custom_employee_extension_mod_ids") or []) if x])
    return _dedupe(doc_level + row_level)


def _label_for_custom_mod(mod_id: str, industry_key: str, labels: dict[str, str]) -> str:
    label = _label_for_mod(mod_id, industry_key, labels)
    if label != mod_id:
        return label
    data = _read_mod_manifest_json(mod_id)
    name = str(data.get("name") or "").strip()
    return name or mod_id


def _onboarding_package_row(
    industry_id: str,
    *,
    selectable: bool,
    presets: dict[str, Any],
) -> dict[str, Any]:
    iid = str(industry_id or "").strip()
    pkg = _industry_package(iid)
    preset = presets.get(iid) if isinstance(presets.get(iid), dict) else {}
    if not isinstance(preset, dict):
        preset = {}
    name = str(preset.get("name") or iid).strip()
    scenario = str(preset.get("scenario") or "").strip()
    return {
        "industry_id": iid,
        "name": name,
        "scenario": scenario,
        "product_name": str(pkg.get("product_name") or f"{iid}行业包").strip(),
        "mod_id": str(pkg.get("mod_id") or "").strip(),
        "selectable": selectable,
    }


def industry_entitled_for_client_mods(industry_id: str, entitled_mod_ids: set[str]) -> bool:
    """企业 entitlement：行业是否对当前账号开放（含 legacy mod id 别名）。"""
    from app.mod_sdk.industry_mod_aliases import (
        canonical_mod_id,
        canonical_mod_id_for_industry,
        legacy_mod_ids_for,
    )

    iid = str(industry_id or "").strip()
    if not iid or is_legacy_only_industry(iid):
        return False
    # 开放引导行业(涂料等中性行业包随产品分发)在引导期始终可选，
    # 不受"市场客户 Mod 权益"限制——否则新注册企业账号选不到自己注册的行业。
    try:
        doc = load_industry_baseline_document()
        open_ids = {
            str(x).strip()
            for x in (doc.get("onboarding_open_industry_ids") or [])
            if str(x or "").strip()
        }
        if iid in open_ids:
            return True
    except RECOVERABLE_ERRORS:
        pass
    canonical = canonical_mod_id_for_industry(iid)
    if not canonical:
        return False
    entitled = {str(x).strip() for x in entitled_mod_ids if str(x).strip()}
    entitled_canonical = {canonical_mod_id(mid) for mid in entitled} | entitled
    if canonical in entitled_canonical:
        return True
    for leg in legacy_mod_ids_for(canonical):
        if leg in entitled:
            return True
    return False


def filter_onboarding_catalog_for_entitlements(
    catalog: dict[str, Any],
    entitled_mod_ids: set[str],
) -> dict[str, Any]:
    """企业行业身份不受 Mod 权益限制；兼容旧版仅含行业包的目录。"""
    # The company taxonomy is not a license or installable package catalog.
    # All registered company choices remain selectable even with no purchases.
    if isinstance(catalog.get("company_industry_ids"), list):
        return catalog
    entitled = {str(x).strip() for x in entitled_mod_ids if str(x).strip()}
    open_pkgs: list[dict[str, Any]] = []
    demoted: list[dict[str, Any]] = []
    open_by_id: set[str] = set()
    for pkg in catalog.get("open_packages") or []:
        if not isinstance(pkg, dict):
            continue
        iid = str(pkg.get("industry_id") or "").strip()
        if is_legacy_only_industry(iid):
            continue
        row = dict(pkg)
        if industry_entitled_for_client_mods(iid, entitled):
            row["selectable"] = True
            open_pkgs.append(row)
            if iid:
                open_by_id.add(iid)
        else:
            row["selectable"] = False
            demoted.append(row)

    preview_pkgs: list[Any] = []
    for pkg in catalog.get("preview_packages") or []:
        if not isinstance(pkg, dict):
            preview_pkgs.append(pkg)
            continue
        iid = str(pkg.get("industry_id") or "").strip()
        if is_legacy_only_industry(iid):
            continue
        row = dict(pkg)
        if iid and iid not in open_by_id and industry_entitled_for_client_mods(iid, entitled):
            row["selectable"] = True
            open_pkgs.append(row)
            open_by_id.add(iid)
        else:
            preview_pkgs.append(row)
    preview_ids = {
        str(p.get("industry_id") or "").strip() for p in preview_pkgs if isinstance(p, dict)
    }
    for row in demoted:
        iid = str(row.get("industry_id") or "").strip()
        if iid and iid in preview_ids:
            continue
        preview_pkgs.append(row)
        if iid:
            preview_ids.add(iid)
    out = dict(catalog)
    out["open_packages"] = open_pkgs
    out["preview_packages"] = preview_pkgs
    out["open_industry_ids"] = [
        str(p.get("industry_id") or "").strip()
        for p in open_pkgs
        if isinstance(p, dict) and str(p.get("industry_id") or "").strip()
    ]
    return out


def _user_industry_id(user: Any) -> str:
    if user is None:
        return ""
    if isinstance(user, dict):
        return str(user.get("industry_id") or "").strip()
    return str(getattr(user, "industry_id", "") or "").strip()


def _user_username(user: Any) -> str:
    if user is None:
        return ""
    if isinstance(user, dict):
        return str(user.get("username") or "").strip()
    return str(getattr(user, "username", "") or "").strip()


async def build_onboarding_industry_catalog_for_request(request) -> dict[str, Any]:
    """按会话感知：企业 entitlement 二级筛选 + 租户已选行业。"""
    from app.application.tenant_workspace_prefs import (
        get_workspace_prefs,
        resolve_workspace_owner_id,
    )
    from app.enterprise.mod_entitlements import (
        enterprise_mod_filter_active,
        get_cached_entitled_client_mod_ids,
        is_admin_account_session,
        sync_entitlements_from_request,
    )
    from app.infrastructure.auth.dependencies import resolve_session_user, session_id_from_request

    catalog = build_onboarding_industry_catalog()
    meta: dict[str, Any] = {
        "enterprise_filter_applied": False,
        "owner_id": None,
        "selected_industry_id": None,
    }

    forced_ids: set[str] = set()
    user = resolve_session_user(request)
    if user is not None:
        from app.mod_sdk.customer_delivery import industry_id_for_account

        delivery_industry = industry_id_for_account(_user_username(user))
        uid_industry = delivery_industry or _user_industry_id(user)
        if uid_industry:
            forced_ids.add(uid_industry)
            if is_legacy_only_industry(uid_industry):
                meta["selected_industry_id"] = uid_industry
        owner_id = resolve_workspace_owner_id(request, user)
        if owner_id:
            meta["owner_id"] = owner_id
            prefs = get_workspace_prefs(owner_id)
            selected = delivery_industry or str(prefs.get("selected_industry_id") or "").strip()
            if selected and (not is_legacy_only_industry(selected) or selected == uid_industry):
                meta["selected_industry_id"] = selected
                forced_ids.add(selected)

    def _finish(cat: dict[str, Any]) -> dict[str, Any]:
        # Platform operations is an account role, never a company industry choice.
        # Keep custom/historical company bindings recoverable without adding admin.
        allowed_forced_ids = forced_ids - {"管理端", "attendance-industry"}
        return {**_ensure_industries_selectable(cat, allowed_forced_ids), **meta}

    if not enterprise_mod_filter_active():
        return _finish(catalog)

    sid = session_id_from_request(request)
    if not sid:
        return _finish(catalog)

    await sync_entitlements_from_request(request)
    meta["enterprise_filter_applied"] = True

    if is_admin_account_session():
        return _finish(catalog)

    entitled = get_cached_entitled_client_mod_ids() or set()
    filtered = filter_onboarding_catalog_for_entitlements(catalog, entitled)
    return _finish(filtered)


def build_onboarding_industry_catalog() -> dict[str, Any]:
    doc = load_industry_baseline_document()
    open_ids = _dedupe(
        [
            str(x)
            for x in (doc.get("onboarding_open_industry_ids") or [])
            if x and not is_legacy_only_industry(str(x))
        ]
    )

    presets_doc: dict[str, Any] = {}
    try:
        from app.mod_sdk.host_profile import load_industry_presets_document

        presets_doc = load_industry_presets_document()
    except RECOVERABLE_ERRORS:
        presets_doc = {}
    presets: dict[str, Any] = (
        cast("dict[str, Any]", presets_doc.get("presets"))
        if isinstance(presets_doc.get("presets"), dict)
        else {}
    )

    # Company identity is a distinct catalog from the seven existing seed plans.
    # Do not create fictional packages or grant rights by selecting a business.
    company_catalog = presets_doc.get("company_industry_catalog")
    if isinstance(company_catalog, dict):
        options = company_catalog.get("options") or []
        categories = company_catalog.get("categories") or []
        company_rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for option in options:
            if not isinstance(option, dict):
                continue
            iid = str(option.get("id") or "").strip()
            if (
                not iid
                or iid in seen
                or iid in {"管理端", "attendance-industry"}
                or is_legacy_only_industry(iid)
            ):
                continue
            seen.add(iid)
            row = _onboarding_package_row(iid, selectable=True, presets=presets)
            if not row["mod_id"]:
                row["product_name"] = ""
            row.update(
                name=str(option.get("name") or iid),
                scenario=str(option.get("scenario") or ""),
                category_id=str(option.get("categoryId") or ""),
                aliases=list(option.get("aliases") or []),
                popular=bool(option.get("popular")),
            )
            company_rows.append(row)
        company_ids = [row["industry_id"] for row in company_rows]
        if company_ids:
            return {
                "schema_version": doc.get("schema_version", 1),
                "company_industry_ids": company_ids,
                "company_industry_categories": categories,
                "open_industry_ids": company_ids,
                "open_packages": company_rows,
                "preview_packages": [],
            }

    open_packages = [
        _onboarding_package_row(iid, selectable=True, presets=presets) for iid in open_ids
    ]

    preset_ids = presets_doc.get("preset_ids")
    if not isinstance(preset_ids, list):
        preset_ids = list((presets or {}).keys())
    preview_ids = _dedupe(
        [
            str(x)
            for x in preset_ids
            if str(x or "").strip()
            and str(x).strip() not in open_ids
            and not is_legacy_only_industry(str(x))
        ]
    )
    preview_packages = [
        _onboarding_package_row(iid, selectable=False, presets=presets) for iid in preview_ids
    ]

    return {
        "schema_version": doc.get("schema_version", 1),
        "open_industry_ids": open_ids,
        "open_packages": open_packages,
        "preview_packages": preview_packages,
    }


async def build_industry_baseline_plan_for_request(
    request, industry_id: str = "通用"
) -> dict[str, Any]:
    """会话感知：同步 market entitlement，管理员可跳过账号定制强制。"""
    from app.enterprise.mod_entitlements import (
        enterprise_mod_filter_active,
        get_cached_entitled_client_mod_ids,
        is_admin_account_session,
        sync_entitlements_from_request,
    )
    from app.infrastructure.auth.dependencies import resolve_session_user, session_id_from_request

    entitled: set[str] | None = None
    skip_account_custom = False
    account_username = ""

    user = resolve_session_user(request)
    if user is not None:
        if isinstance(user, dict):
            account_username = str(user.get("username") or "").strip()
        else:
            account_username = str(getattr(user, "username", "") or "").strip()

    if enterprise_mod_filter_active():
        sid = session_id_from_request(request)
        if sid:
            await sync_entitlements_from_request(request)
            if is_admin_account_session():
                skip_account_custom = True
            entitled = get_cached_entitled_client_mod_ids() or set()

    from app.mod_sdk.industry_baseline_plans import delivery_statuses_for_session

    return build_industry_baseline_plan(
        industry_id,
        entitled_mod_ids=entitled,
        skip_account_custom_gate=skip_account_custom,
        account_username=account_username,
        delivery_statuses=(
            delivery_statuses_for_session(session_id_from_request(request) or "")
            if user is not None
            else {}
        ),
    )


__all__ = [
    "build_industry_baseline_plan",
    "build_industry_baseline_plan_for_request",
    "build_onboarding_industry_catalog",
    "build_onboarding_industry_catalog_for_request",
    "filter_onboarding_catalog_for_entitlements",
    "industry_entitled_for_client_mods",
    "load_industry_baseline_document",
]
