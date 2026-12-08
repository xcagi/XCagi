"""Build a reviewable package list from the original workflow and existing releases."""

from __future__ import annotations

import re
from functools import lru_cache

from modstore_server.catalog_store import load_store
from modstore_server.enterprise_entitlements import ENTERPRISE_ASSIGNABLE_MODS
from modstore_server.host_foundation_pack import HOST_FOUNDATION_EMPLOYEE_PACK_ID
from modstore_server.models import CatalogItem
from modstore_server.operational_errors import RECOVERABLE_ERRORS
from modstore_server.solution_advisor_catalog import (
    CatalogLookupUnavailable,
    _matching_catalog_rows,
    _terms,
    _verified_market_manifest,
)

_PLAN_REQUEST = re.compile(
    r"(?:流程|方案).{0,10}(?:设计|清单|用哪些|配置哪些)|(?:设计|规划|梳理).{0,10}流程|"
    r"(?:哪些|清单|列出|搭配).{0,12}(?:mod|模块)|(?:mod|模块).{0,10}(?:清单|组合|邀请码)",
    re.I,
)
# Break only at explicit process boundaries. A new customer's rule for an
# otherwise standard step remains visible to the reviewer.
_BOUNDARIES = re.compile(r"\r?\n|[；;。！？?!，,、]|(?:[-=]>|→)|然后|随后|接下来|并且|最后|再(?=按|将|用|核对|生成|导[入出]|审批|登记|提交)")
_REQUEST_ONLY = re.compile(
    r"(?:请|帮我|给我|麻烦|能否|可以|我要|我想|简单|一下|列出|列|出|提供|制作|"
    r"设计|规划|给|一个|一份|对应|的|哪些|需要|用|和|加|及|与|以及|系统|行业|定制|模块|"
    r"mod|流程|方案|清单|邀请码|如下所示|如下|根据|以上|这个|需求|完成|闭环|步骤|[:：\s])", re.I,
)
_PREFIX = re.compile(r"^(?:[-*•]\s*|\d{1,2}[.)、]\s*|(?:首先|第一步|接着|再(?=[核生检查导填审])))")
_SPECIAL_RULE = re.compile(r"定制|专属|特有|内部.{0,8}(?:规则|模板)|自定义|按.{1,10}(?:模板|系数|阈值)")
_GENERIC = {"企业", "客户", "业务", "管理", "流程", "进行", "需要", "我们", "一个", "支持", "模块", "员工",
            "行业", "通用", "方案", "定制", "系统", "然后", "处理", "数据", "工作", "按需", "可以", "导出", "导入"}
_LABELS = {"foundation": "基础 Mod", "system": "系统 Mod", "industry": "行业 Mod",
           "custom": "定制 Mod", "employee": "AI 员工"}
_SAFE_ID = re.compile(r"[a-z0-9][a-z0-9._-]{0,127}")
_SAFE_VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")


class WorkflowTooLarge(ValueError):
    """Simple-workflow input exceeds the review contract."""


def workflow_actions(requirements: str) -> list[str]:
    steps = []
    for part in _BOUNDARIES.split(requirements):
        part = _PREFIX.sub("", part.strip()).strip()
        prefix, separator, rest = part.replace("：", ":").partition(":")
        if separator and not _REQUEST_ONLY.sub("", prefix):
            part = rest.strip()
        if part and _REQUEST_ONLY.sub("", part):
            steps.append(part)
    if not steps:
        return []
    if len(steps) > 32 or any(len(action) > 500 for action in steps):
        raise WorkflowTooLarge("请将需求整理为最多 32 个环节，每个环节不超过 500 字，保留全部交付要求后重新核对。")
    return steps


# Draft operational steps only for recognizable business goals. The original
# wording remains in the plan so constraints such as frequency are reviewable.
_WORKFLOWS = (
    (re.compile(r"订单对账|订单.{0,12}(?:回款|应收).{0,8}(?:核对|差额)|(?:少收|漏收).{0,5}(?:款|金额)"), (
        "准备订单应收明细和实收记录，核对日期范围、币种和订单编号",
        "按订单编号汇总回款，计算每单应收与实收的差额",
        "列出少收、未匹配和重复记录，交给经办人复核并登记处理结果",
    )),
    (re.compile(r"库存盘点|仓库盘点|盘点库存"), (
        "确定盘点时点，按仓库、库位和商品导出账面数量",
        "登记实盘数量，按相同库位和商品核对账实差异",
        "输出差异清单，交给负责人复核后再决定是否调整库存",
    )),
    (re.compile(r"(?:每日|月度|每月|员工|打卡).{0,6}考勤(?:汇总|核对|统计)"), (
        "收集指定周期的人员、班次和打卡记录",
        "按人员与班次核对打卡，列出缺卡和异常时段",
        "提交异常给负责人复核，生成已确认的考勤汇总",
    )),
)


def requests_workflow(question: str) -> bool:
    if _PLAN_REQUEST.search(question):
        return True
    if re.search(r"价格|价格表|报价|收费|多少钱|买断|权益|试跑|试用|演示|售后|退款", question):
        return False
    return bool(any(pattern.search(question) for pattern, _ in _WORKFLOWS)
                or re.search(r"→|先.{1,100}(?:然后|再).{2,}", question))


def _design_actions(requirements: str) -> list[str]:
    parts = workflow_actions(requirements)
    if len(parts) == 1:
        for pattern, actions in _WORKFLOWS:
            if pattern.search(parts[0]) and not re.search(r"然后|之后|按.+再|→", parts[0]):
                return [parts[0], *("小X建议 · " + action for action in actions)]
    return parts or ["补充业务输入、处理步骤和预期结果"]


def _kind(manifest: dict, artifact: str) -> str | None:
    mid = manifest["id"]
    if mid == HOST_FOUNDATION_EMPLOYEE_PACK_ID or manifest.get("scope") == "account":
        return None
    if artifact != (manifest.get("artifact") or "mod"):
        return None
    if artifact == "employee_pack":
        return "employee"
    if artifact != "mod":
        return None
    # Earlier system manifests predate the classification field. Resolve the
    # published enterprise workspaces, including the common attendance system.
    if mid in ENTERPRISE_ASSIGNABLE_MODS and (mid.startswith("xcagi-") or mid == "attendance-industry"):
        return "system"
    if mid == "xcagi-data-key-audit":
        return "foundation"
    if isinstance(manifest.get("industry"), dict) and manifest["industry"].get("id"):
        return "industry"
    declared = manifest.get("mod_category")
    return declared if declared in ("foundation", "system", "industry") else None


def _score(action: str, mid: str, name: str, manifest: dict) -> int:
    text = action.casefold()
    if re.search(r"(?<![a-z0-9._-])" + re.escape(mid) + r"(?![a-z0-9._-])", text):
        return 100
    if name and name.casefold() in text:
        return 90
    tokens = set(_terms(action)) - _GENERIC
    if not tokens:
        return 0
    # Full, specific package tags or verbatim catalog phrases are stronger
    # evidence than bigram overlap. A shared generic word does not select a Mod.
    tags = manifest.get("tags")
    if isinstance(tags, list) and any(
        isinstance(tag, str) and len(tag) >= 2 and tag.casefold() not in _GENERIC
        and tag.casefold() in text for tag in tags
    ):
        return 70
    description = str(manifest.get("description") or "").casefold()
    for phrase in re.findall(r"[\u3400-\u9fff]{4,}|[a-z][a-z0-9-]{2,}", text):
        for i in range(len(phrase) - 3):
            fragment = phrase[i:i + 4]
            if fragment in ("系统管理", "企业管理", "业务流程", "业务系统", "管理系统", "业务管理"):
                continue
            if fragment in name.casefold() or fragment in description:
                return 60
    return 0


def _private_releases(owner_id: int) -> list[dict]:
    from modstore_server.customer_delivery_catalog import private_release_rows
    from modstore_server.infrastructure.library_paths import cfg
    from modman.repo_config import resolved_library

    library = resolved_library(cfg())
    if not (library.resolve().parent / "customer-delivery-artifacts" / str(owner_id)).is_dir():
        return []
    return list(private_release_rows(owner_id, library).values())


def build_manifest(db, requirements: str, *, owner_id: int | None = None) -> dict:
    actions = _design_actions(requirements)
    if db is None:
        raise CatalogLookupUnavailable("方案目录暂不可用")
    try:
        private = _private_releases(owner_id) if owner_id is not None else []

        private_ids = {row["id"] for row in private}

        @lru_cache(maxsize=1)
        def package_index():
            index = {}
            for row in load_store(strict=True)["packages"]:
                if isinstance(row, dict):
                    key = (row.get("id"), row.get("version"))
                    if key in index and row != index[key]:
                        raise CatalogLookupUnavailable("同一包版本有冲突的登记记录")
                    index[key] = row
            return index

        @lru_cache(maxsize=512)
        def verified(row):
            package = package_index().get((row.pkg_id, row.version))
            return _verified_market_manifest(row, package, require_signature=True)

        steps = []
        pins = {}
        for action in actions:
            matches = []
            terms = [word for word in _terms(action) if word not in _GENERIC]
            if terms:
                query = _matching_catalog_rows(db, terms, (CatalogItem.pkg_id, CatalogItem.name, CatalogItem.description))
                rows = query.order_by(CatalogItem.rank_score.desc(), CatalogItem.id).limit(48)
                for row in rows:
                    if row.pkg_id in private_ids or not _SAFE_ID.fullmatch(row.pkg_id) or not _SAFE_VERSION.fullmatch(row.version):
                        continue
                    manifest = verified(row)
                    if not manifest:
                        continue
                    kind = _kind(manifest, row.artifact)
                    name = str(manifest.get("name") or row.name)[:256]
                    score = _score(action, row.pkg_id, name, manifest)
                    if kind and score:
                        matches.append((score, {"kind": kind, "status": "ready", "name": name,
                                               "package_id": row.pkg_id, "version": row.version, "sha256": row.sha256}))
            for row in private:
                if (row.get("owner_user_id") != owner_id or not _SAFE_ID.fullmatch(row["id"])
                        or not _SAFE_VERSION.fullmatch(row["version"]) or not re.fullmatch(r"[a-f0-9]{64}", row["sha256"])):
                    continue
                name = str(row["name"])[:256]
                score = _score(action, row["id"], name, {})
                if score >= 90:
                    matches.append((score, {"kind": "custom", "status": "ready", "name": name,
                                            "package_id": row["id"], "version": row["version"], "sha256": row["sha256"]}))
            matches.sort(key=lambda pair: (-pair[0], pair[1]["package_id"]))
            # Include one best candidate per type. Two equally weak alternatives
            # of the same type need human clarification, not an arbitrary install.
            chosen = []
            for kind in _LABELS:
                ranked = [(score, item) for score, item in matches if item["kind"] == kind]
                if ranked and (len(ranked) == 1 or ranked[0][0] > ranked[1][0] or ranked[0][0] >= 90):
                    chosen.extend(item for score, item in ranked if score == ranked[0][0])
            for item in chosen:
                pin = (item["kind"], item["version"], item["sha256"])
                if pins.setdefault(item["package_id"], pin) != pin:
                    raise CatalogLookupUnavailable("方案出现相互冲突的包版本，请重新核对目录")
            if len(chosen) > 31:
                raise WorkflowTooLarge("本环节匹配过多商品，请逐项明确需要的模块或员工。")
            if not chosen or (_SPECIAL_RULE.search(action) and not any(item["kind"] == "custom" for item in chosen)):
                chosen.append({"kind": "custom", "status": "pending_custom", "name": action})
            steps.append({"action": action, "items": chosen})
        return {"steps": steps}
    except WorkflowTooLarge:
        raise
    except RECOVERABLE_ERRORS as exc:
        raise CatalogLookupUnavailable("方案目录暂不可用") from exc


def workflow_reply(manifest: dict) -> str:
    def plain(value: str) -> str:
        return re.sub(r"([\\`*_{}\[\]()<>#!|])", r"\\\1", value)

    lines = ["小X按需求整理了以下流程草案，请核对每个环节的操作和交付范围。"]
    for number, step in enumerate(manifest["steps"], 1):
        lines.append(f"\n{number}. {plain(step['action'])}")
        for item in step["items"]:
            if item["status"] == "ready":
                lines.append(f"   - {_LABELS[item['kind']]} · {plain(item['name'])}（{item['package_id']}，v{item['version']}）")
            else:
                lines.append("   - 待定制评估 · 公开目录尚未确认能覆盖此项的包，请核对是否可用现有配置或需要开发。")
    lines.append("\n确认需求后，请从当前咨询页提交原需求。管理员核对范围和报价并授权后，由目标市场账号确认方案，领取本方案对应的企业邀请码，在小C工作区核销。")
    return "\n".join(lines)
