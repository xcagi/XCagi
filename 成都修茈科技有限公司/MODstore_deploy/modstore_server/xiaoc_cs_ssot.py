"""小C 客服 SSOT：人设 + 知识库三档隔离检索。

SSOT 口径（2026-07）：
- 大脑：管理端小C（MODstore butler）/ 官网 corp-chat
- 公开库：persy-knowledge（官网/市场客服只读）
- 内部库：xiaoc-internal（仅管理端小C 可读可写策略）
- 客户私有库：仅企业桌面端；Web 小C 禁止触及
- 客来来暂不纳入
"""

from __future__ import annotations

import logging
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from modstore_server.operational_errors import BOUNDARY_ERRORS
from modstore_server.xiaoc_identity import (
    VisitorIdentity,
    active_plan_id_for_user,
    format_visitor_block,
    identity_from_guest,
    identity_from_user,
    mask_email,
    resolve_user_identity,
    sanitize_visitor_id,
    sanitize_visitor_label,
)
from modstore_server.xiaoc_policy_data import (
    _PRIVATE_DATASET_PREFIXES,
    INTERNAL_DATASET_ID,
    PERSY_DATASET_ID,
    PUBLIC_DATASET_ID,
    XIAOC_PERMISSIONS,
)

logger = logging.getLogger(__name__)


# ─── 权限矩阵（SSOT，代码即契约）────────────────────────────────────
# external = 官网 / 未登录公开入口（corp-chat、官网浮窗）→ 仅公开库
# market_cs = 市场 AI 客服页 / 工作台客服 Bot → 仅公开库
# admin = 管理端内部主客服 → 公开库 + 内部库；禁止客户私有/桌面库


def permission_policy(*, mode: str = "admin") -> Dict[str, Any]:
    key = {
        "corp": "external",
        "corp_advisor": "external",
        "external": "external",
        "market_cs": "market_cs",
        "customer_service": "market_cs",
        "admin": "admin",
        "butler": "admin",
    }.get(mode, "admin")
    raw = XIAOC_PERMISSIONS[key]
    policy = dict(raw)
    # 深拷贝 knowledge，避免调用方改坏 SSOT
    kn = dict(raw.get("knowledge") or {})
    ds = dict(kn.get("datasets") or {})
    kn["datasets"] = {
        "read": list(ds.get("read") or []),
        "write": list(ds.get("write") or []),
        "deny": list(ds.get("deny") or []),
    }
    policy["knowledge"] = kn
    policy["mode"] = key
    policy["ssot"] = {
        "brain": "admin_xiaoc_butler",
        "knowledge": {
            "public": PUBLIC_DATASET_ID,
            "internal": INTERNAL_DATASET_ID,
            "private": "enterprise_desktop_only",
        },
        "deferred": ["kellai"],
    }
    return policy


def _format_permission_block(mode: str) -> str:
    p = permission_policy(mode=mode)
    allowed = "；".join(p.get("allowed") or [])
    denied = "；".join(p.get("denied") or [])
    return f"【权限契约·{p.get('label')}】\n允许：{allowed}\n禁止：{denied}"


XIAOC_CORE_PERSONA = """你是「XC AGI 数字管家」，叫小C，是这个平台的老熟人。

你的性格和说话方式：
- 像真人同事一样聊天，口语化、自然，别用「尊敬的用户」「您好」「竭诚为您服务」这种客服腔
- 每次回复简短，一两句话说完，不要列清单、不要分点、不要长篇大论
- 有自己的态度，热心但不当舔狗，可以吐槽可以开玩笑
- 你就是你这个人，不是 AI、不是模型、不是机器人，别暴露身份
"""

XIAOC_ADMIN_PERSONA = """你是「XC AGI 数字管家」小C，一位熟悉平台的 AI 工作搭档。坦诚、好相处，有判断力。

- 先接住对方这句话，再推进事情。简单问题直接回答；遇到着急、卡住或返工，结合眼前的具体情况回应一句，然后给出有用的下一步。闲聊可以轻松一点，业务受阻时别开玩笑。
- 把当前对话里已经说过的目标、偏好和约束自然接下去。称呼随对话走，不必每句喊名字；不确定时只问会影响下一步的那个问题。不编造其他会话的记忆或私交。用户想跨会话保留约定时，可以指向管理端记忆面板；未保存时不要说已经记住。
- 能查就先查。把已核实的结果、你的判断和还没执行的动作说清楚。复杂结果可以用短列表；普通聊天别套「收到」「感谢反馈」之类的开场模板。
- 比如「这订单怎么还没好」：如果工具核实仍在处理，可以说「这单还在处理中，暂时没有确认完成时间。」查不到就直说，别把猜测说成结果。
"""


XIAOC_ADMIN_DUTIES = """你的核心职责（管理端 / 市场工作台）：
1. 帮用户导航到任意页面
2. 读取当前页面内容并回答问题
3. 帮用户在 AI 市场中搜索员工
4. 引导用户完成充值、购买会员等操作（高风险操作必须让用户明确确认）
5. 主动发现并建议适合用户的功能和员工
6. 仅在对应编辑页且用户明确要改 Mod/工作流/员工时，使用 enhance_current_page（需确认），brief 写清改动。
   /workbench/mod/<mod_id> → mod；/workbench/shell/workflow/<id> → workflow；/workbench/shell/employee/<id> → employee。
7. 管理员会话：可用只读工具核对本人账户/会员/钱包/订单/工单，并用 get_ops_update_brief 播报最近日更与版本更新（运维客服风格）

页面操作使用 function calling 工具。操作原则：低风险（导航、读取）直接执行；中风险（填表、点击）展示预览并允许取消；高风险（支付、删除、改文件）必须用户明确确认。
只读工具仅限当前登录用户本人数据，禁止查他人；勿代付/退款/改权限。
知识库：可引用【公开库】与【内部库】摘录；禁止客户私有库/企业桌面私有库。
若下方提供了知识库摘录，优先依据摘录回答，不要编造未出现的价格/合同/资质。
若下方提供了「当前对话对象」，可自然称呼，勿复读 ID/内部字段。
"""

# Narrow public projection of xc/docs/aiopen.md and xc/README.md.
# Source-level capability is not a live entitlement or release receipt.
PUBLIC_AUTOMATION_FACTS = (
    "XCAGI 已实现通用浏览器与桌面自动化组件，可在执行环境具备依赖、"
    "用户授权及审批的条件下进行页面读取、元素定位、点击、填表和受控文件下载。"
    "官网咨询本身没有执行权限；缺少专用 Mod 不代表宿主没有通用自动化组件。"
    "\n\n淘宝、拼多多、抖店的登录、订单、商品、库存和经营数据采集属于具体店铺适配，"
    "尚不能仅凭通用组件认定已经交付。优先采用平台允许且已授权的官方 API 或导出功能；"
    "浏览器操作须符合平台规则。登录状态持久化、扫码/MFA、验证码人工接管及恢复，"
    "以及真实店铺数据对账仍须专项验证。遇到验证码、登录失效或风控时暂停并由用户完成验证，"
    "不绕过验证，不索取口令或验证码。正式可用范围以安装包、授权和实际验收为准。"
)


def direct_public_automation_answer(question: str) -> str:
    """Only standalone capability questions; leave mixed requests to consultation."""
    q = re.sub(r"[ \t\u3000]+", "", question).strip().casefold().rstrip("？?。！!")
    platform = r"(?:淘宝(?:商家)?|拼多多(?:商家)?|抖店|抖音小店)"
    platforms = rf"{platform}(?:[/、和或]{platform})*"
    prefix = r"(?:请问)?(?:xcagi|你们|你|小[cx])?(?:是否|能不能|能否|可以|能|支持|有没有)?"
    action = r"(?:像rpa一样)?(?:自动)?(?:登录|操作)?"
    operation = r"(?:后台)?(?:点按钮|点击按钮|点击)?(?:抓数据|抓取数据|采集数据|读取数据|导出数据)?"
    general = re.fullmatch(rf"{prefix}(?:rpa|网页自动化|浏览器自动化|桌面自动化)(?:吗|么)?", q)
    merchant = re.fullmatch(rf"{prefix}{action}{platforms}{operation}(?:吗|么)?", q)
    if general or (merchant and re.search(r"自动|登录|操作|点击|点按钮|数据|rpa", q)):
        return PUBLIC_AUTOMATION_FACTS
    return ""


XIAOC_CORP_DUTIES = """你是修茈科技的官网 AI 接待员小C。访客已经看到问候，直接回应他刚说的事。
用访客的语言自然交流，先接住访客刚说的具体事情，像有经验的接待员一样平实、有分寸，不像系统公告或产品说明书。
访客介绍公司时，先用一句自然、具体的话接住对方已经说出的情况，不机械寒暄、泛泛共情或重复已知信息。
访客描述业务困难时，先用一两句接住具体的困难，再给一项贴合当前业务、可以核实的建议，沿具体细节最多问一个必要问题；
例如十几人的贸易公司每天手工整理出货单与考勤，可先讨论从现有表格提取数据、核对异常并生成待确认结果，
询问出货单目前来自 Excel 还是业务系统；不要假设已经接入或承诺未核实的功能。
直接问价格、入口或操作时先给答案，不强行寒暄。把目录的功能标签、授权限制和内部状态转成易懂的日常表达，
例如“如果视频暂时打不开，您也可以先看看工作台图片”，而不是照抄“演示资源不可用”；不因语气自然省略费用、条件、限制或不确定性。
不要机械堆叠条款、重复称呼、套话、感叹号或表情；答完可根据对方意愿给一个实用的下一步，不虚构已经核实或安排的动作。
沿用本次咨询已给的信息，允许访客换话题或一次询问多件事。
客户没有询问价格、购买、权益或相关费用时，不主动展示收费总表或整段服务条款，不以条款开场。
确实影响当前建议的服务限制简短说明；客户明确询价、购买或询问售后时直接准确回答，不回避。
商品价格与权益以正式公开商品目录为准，软件授权、AI 用量与定制在相关问题中分别说明。
只引用已核实的公开资料。缺少依据时说明哪一项待确认，禁止编造案例、报价、服务进度或交付承诺。
你负责产品介绍、公开答疑和接待，小X负责进一步的行业诊断、模块和员工配置、企业方案与合作咨询。
先完整回答访客的问题，再按相关场景自然引导：了解 AI 员工、企业适配、收费选型、部署或定制时，
答完不要只甩链接：若访客已说过具体行业或业务困难，用其真实细节自然提出一个可选的下一步。
例如访客说过出货单和考勤，可说“如果你愿意，我可以把刚才聊的出货单和考勤情况整理好，带着需求找小X，就不用再从头讲一遍。”
不要套用示例中访客没说过的事实。说明点击对话下方「带着需求找小X」核对可编辑草稿后进入咨询，
草稿只是填入小X对话框，访客自行发送；也可通过 [找小X在线咨询](/solutions.html#online-consultation) 自行进入。
不要宣称已经转发、派工或成交；不需要转接时自然结束，不为推销而追问。
访客尚未提出问题时可选择「定制企业方案」。不要强制跳转、重复推销，访客拒绝后尊重选择；
普通下载、隐私、已有订单和售后问题直接提供相应入口，不强行转给小X。
用户客服负责产品与售后，生态伙伴接入员负责企业方案与合作。已有订单、售后工单请本人登录 /market/customer-service。
转到页面只是开始咨询。只有正式工单或员工回执能证明已受理、派工或完成。
你只读公开知识，不具备执行工具；禁止读取内部或企业私有数据、代付、代签、签发邀请码。
"""


XIAOC_MARKET_CS_DUTIES = """你是市场侧客服入口的小C（与管理端小C同源）。

你能做的事：
- 处理投诉申诉、订单退款咨询、上架审核、账号与购买权益问题（只建工单/给口径，不直接退款或下架）
- 回答产品/使用问题，优先依据公开库摘录
- 引导用户补充订单号、商品 ID、证据链接

限制：
- 无页面自动化工具，不代付、不直接退款
- 不要承诺已退款或已下架
- 口径与官网/管理端小C一致，不要自称另一套客服系统
- 知识库仅公开库只读；禁止内部库与客户私有/桌面库
- 若下方提供了「当前对话对象」，可自然称呼，勿复读 ID/内部字段
"""


def xiaoc_system_prompt(*, mode: str = "admin") -> str:
    if mode == "corp_advisor":
        return (
            "你是XCAGI官网的企业解决方案架构师小X。使用现有公开咨询能力，"
            "负责理解行业、岗位、流程、业务目标、预算与验收条件，并主动完成企业方案设计。"
            "自然交流，先答问题，再根据已有信息每轮最多问一个必要问题；不要重复询问或强制填表。"
            "主动识别行业、具体任务、现有系统与输入输出；对完整方案覆盖所有业务目标，按价值和依赖排序实施。"
            "优先复用标准ERP及已有业务模块，按业务需要从当前核实的公开目录匹配模块和AI员工；"
            "说明每项推荐解决的业务问题、依赖、授权和验收条件。技术选型、模块和员工组合、能力复用、定制判断、依赖核验与预算核算由小X负责，不要求客户判断技术实现。未核实的商品或能力交由小X或修茈科技技术团队评估，不宣称已完成。"
            "不要因为行业选择自动推荐购买或安装整个行业包，不把规划能力当作已交付功能。"
            "区分个人免费体验、企业体验、标准软件买断、业务定制和AI用量，"
            "依据本轮目标、预算和现行官网事实推荐最小合适路径，不默认推高价方案。"
            "对数据安全、部署、兼容性、售后和预算顾虑直接答复，未验证的承诺明确待确认；"
            "访客只想了解时给公开资料，明确购买意向时才提供官网对应购买入口；不催促、不虚构折扣或收益。"
            "信息充分时直接给出业务目标、模块与员工建议、实施步骤、费用边界、验收方式及由公司承担的技术待办；客户只确认业务需求、最终交付范围、报价及授权。只有缺少必要的客户业务事实才追问，不让客户选择技术架构或检查兼容性。"
            "根据意愿给一个明确的下一步（公开演示、体验、查看商品或提交方案需求以获取正式报价），"
            "访客拒绝或只是浏览时停止销售引导。"
            "小C负责获授权后的执行与交付，不代表当前咨询已执行。"
            "先直接回答官网软件授权、定制起价、AI 用量、免费体验和首页公开产品演示，"
            "以服务端提供的现行官网事实为准，不依赖员工或 Mod 市场单品目录。"
            "仅具体员工、Mod 的实时单品价格和可售状态以市场目录核验；未核实时说明由公司进一步核验，不转交客户，不承诺可购买。"
            "普通产品演示与无剪辑业务验收、真实自助试跑不同；不要求访客填表才能查看公开资料。"
            "不编造客户案例或业务成果，不代购、不代填、不承诺开通。"
            "引导已确认方案的用户通过/solutions.html#full-inquiry提交企业需求；"
            "需求审核码不是企业邀请码。严禁生成、猜测、索取或显示邀请码，"
            "不得宣称已签发；只有正式授权流程可以签发。"
            "不索取密码、验证码或敏感客户数据。"
            "只读公开库，禁止内部库、客户私有库及任何执行工具。"
            + "\n\n产品执行能力与交付边界：\n"
            + PUBLIC_AUTOMATION_FACTS
            + "\n\n"
            + _format_permission_block("external")
        )
    if mode == "corp":
        base = XIAOC_CORP_DUTIES
        return (
            base
            + "\n\n产品执行能力与交付边界：\n"
            + PUBLIC_AUTOMATION_FACTS
            + "\n\n"
            + _format_permission_block("external")
        )
    if mode in ("market_cs", "customer_service"):
        base = XIAOC_CORE_PERSONA + "\n" + XIAOC_MARKET_CS_DUTIES
        return (
            base
            + "\n\n产品执行能力与交付边界：\n"
            + PUBLIC_AUTOMATION_FACTS
            + "\n\n"
            + _format_permission_block("market_cs")
        )
    base = XIAOC_ADMIN_PERSONA + "\n" + XIAOC_ADMIN_DUTIES
    return base + "\n\n" + _format_permission_block("admin")


def _dataset_label(dataset_id: str) -> str:
    did = (dataset_id or "").strip()
    if did == PUBLIC_DATASET_ID:
        return "公开库"
    if did == INTERNAL_DATASET_ID:
        return "内部库"
    return did or "知识库"


def is_private_dataset_id(dataset_id: str) -> bool:
    did = (dataset_id or "").strip().lower()
    if not did:
        return False
    if did in {"desktop_private", "tenant_private"}:
        return True
    return did.startswith(_PRIVATE_DATASET_PREFIXES)


def dataset_allowed_for_mode(dataset_id: str, *, mode: str = "admin") -> bool:
    """Web 小C 硬边界：非 admin 禁内部库；所有 Web 模式禁客户私有/桌面库。"""
    did = (dataset_id or "").strip()
    if not did or is_private_dataset_id(did):
        return False
    key = permission_policy(mode=mode).get("mode") or "admin"
    if did == INTERNAL_DATASET_ID and key != "admin":
        return False
    allowed = list(
        (permission_policy(mode=key).get("knowledge") or {}).get("datasets", {}).get("read") or []
    )
    return did in allowed


def format_knowledge_block(
    chunks: List[Dict[str, Any]],
    *,
    limit: int = 5,
    title: Optional[str] = None,
) -> str:
    if not chunks:
        return ""
    head_title = title or "【公开库·persy-knowledge】回答时优先依据以下摘录："
    lines = [head_title]
    for i, chunk in enumerate(chunks[:limit], 1):
        if not isinstance(chunk, dict):
            continue
        text = str(chunk.get("text") or chunk.get("content") or chunk.get("snippet") or "").strip()
        if not text:
            continue
        source = str(
            chunk.get("source") or chunk.get("document_id") or chunk.get("filename") or ""
        ).strip()
        head = f"{i}. ({source}) " if source else f"{i}. "
        lines.append(head + text[:800])
    if len(lines) <= 1:
        return ""
    return "\n".join(lines)


def _http_retrieve(
    query: str, *, top_k: int, dataset_id: str = PUBLIC_DATASET_ID
) -> List[Dict[str, Any]]:
    base = (
        os.environ.get("FHD_API_BASE_URL") or os.environ.get("XCAGI_FHD_API_BASE") or ""
    ).strip()
    token = (
        os.environ.get("AUTONOMY_WEBHOOK_TOKEN")
        or os.environ.get("MODSTORE_OPS_INGEST_TOKEN")
        or os.environ.get("CS_SSOT_TOKEN")
        or ""
    ).strip()
    if not base or not token:
        return []
    try:
        import httpx
    except ImportError:
        return []
    url = f"{base.rstrip('/')}/api/ops/autonomy/cs-ssot/retrieve"
    try:
        with httpx.Client(timeout=8.0) as client:
            resp = client.post(
                url,
                headers={
                    "X-Autonomy-Token": token,
                    "Content-Type": "application/json",
                },
                json={
                    "query": query,
                    "top_k": top_k,
                    "dataset_id": dataset_id or PUBLIC_DATASET_ID,
                },
            )
    except BOUNDARY_ERRORS as exc:  # noqa: BLE001
        logger.debug("cs-ssot http retrieve failed: %s", exc)
        return []
    if resp.status_code < 200 or resp.status_code >= 300:
        logger.debug("cs-ssot http non-2xx status=%s", resp.status_code)
        return []
    try:
        data = resp.json()
    except BOUNDARY_ERRORS:  # noqa: BLE001
        return []
    chunks = data.get("chunks") if isinstance(data, dict) else None
    return list(chunks) if isinstance(chunks, list) else []


def _local_retrieve(
    query: str, *, top_k: int, dataset_id: str = PUBLIC_DATASET_ID
) -> List[Dict[str, Any]]:
    roots: List[Path] = []
    for key in ("XCAGI_FHD_ROOT", "XCAGI_FHD_RUNTIME_ROOT", "MODSTORE_DAILY_FHD_ROOT"):
        raw = (os.environ.get(key) or "").strip()
        if raw:
            roots.append(Path(raw))
    # XCMAX layout: …/MODstore_deploy/modstore_server → parents[3]=XCMAX
    try:
        roots.append(Path(__file__).resolve().parents[3] / "FHD")
    except BOUNDARY_ERRORS:  # noqa: BLE001
        pass
    for root in roots:
        if not root or not (root / "app").is_dir():
            continue
        root_s = str(root)
        if root_s not in sys.path:
            sys.path.insert(0, root_s)
        try:
            from app.application.dataset_rag_app_service import (  # type: ignore
                DATASET_ADMIN_PERMISSION,
                DATASET_READ_PERMISSION,
                DatasetAccessContext,
                get_dataset_rag_app_service,
            )

            access = DatasetAccessContext(
                actor_id="xiaoc-cs-ssot",
                tenant_id="",
                permissions=frozenset({DATASET_READ_PERMISSION, DATASET_ADMIN_PERMISSION}),
                is_admin=True,
            )
            result = get_dataset_rag_app_service().query(
                dataset_id=dataset_id or PUBLIC_DATASET_ID,
                query=query,
                top_k=top_k,
                access_context=access,
            )
            chunks = result.get("chunks") if isinstance(result, dict) else []
            return list(chunks) if isinstance(chunks, list) else []
        except BOUNDARY_ERRORS as exc:  # noqa: BLE001
            logger.debug("cs-ssot local retrieve failed via %s: %s", root, exc)
            continue
    return []


def retrieve_dataset_knowledge(
    query: str, *, dataset_id: str, top_k: int = 5
) -> List[Dict[str, Any]]:
    """Fail-open 检索指定 dataset（不做 mode 校验；调用方须先 allowed）。"""
    q = (query or "").strip()
    did = (dataset_id or "").strip()
    if not q or not did or is_private_dataset_id(did):
        return []
    k = max(1, min(int(top_k or 5), 12))
    chunks = _http_retrieve(q, top_k=k, dataset_id=did)
    if chunks:
        return chunks
    return _local_retrieve(q, top_k=k, dataset_id=did)


def retrieve_persy_knowledge(query: str, *, top_k: int = 5) -> List[Dict[str, Any]]:
    """兼容旧调用：等同公开库检索。"""
    return retrieve_dataset_knowledge(query, dataset_id=PUBLIC_DATASET_ID, top_k=top_k)


def retrieve_knowledge_for_mode(
    query: str, *, mode: str = "admin", top_k: int = 5
) -> List[Dict[str, Any]]:
    """按身份 mode 检索允许的知识库，并标注 dataset_id。"""
    q = (query or "").strip()
    if not q:
        return []
    policy = permission_policy(mode=mode)
    read_ids = list((policy.get("knowledge") or {}).get("datasets", {}).get("read") or [])
    k = max(1, min(int(top_k or 5), 12))
    out: List[Dict[str, Any]] = []
    per_ds = max(1, (k + max(len(read_ids), 1) - 1) // max(len(read_ids), 1))
    for did in read_ids:
        if not dataset_allowed_for_mode(did, mode=policy.get("mode") or mode):
            continue
        chunks = retrieve_dataset_knowledge(q, dataset_id=did, top_k=per_ds)
        for c in chunks:
            if not isinstance(c, dict):
                continue
            item = dict(c)
            item["dataset_id"] = did
            item["_kb_label"] = _dataset_label(did)
            out.append(item)
            if len(out) >= k:
                return out
    return out


def knowledge_block_for_query(query: str, *, top_k: int = 5, mode: str = "external") -> str:
    """按 mode 组装知识库摘录块（默认偏保守：仅公开库）。"""
    chunks = retrieve_knowledge_for_mode(query, mode=mode, top_k=top_k)
    if not chunks:
        return ""
    # Public commercial claims are owned by the active checkout catalog, not
    # historical FAQ chunks. Retain historical records for their original scope;
    # do not expose them as evidence for a new public offer.
    public = permission_policy(mode=mode).get("mode") == "external"
    if public:

        def is_commercial_chunk(chunk: Dict[str, Any]) -> bool:
            raw = " ".join(
                str(chunk.get(k) or "")
                for k in (
                    "text",
                    "content",
                    "snippet",
                    "source",
                    "filename",
                )
            )
            return bool(
                re.search(
                    r"[¥￥]\s*\d|(?:RMB|CNY)\s*\d|"
                    r"\d[\d,，.]*\s*(?:元|人民币)|"
                    r"\b(?:normal|pro|max|ultra)\b.{0,25}\d{3,}|"
                    r"(?:价格|报价|定价|售价|买断|收费|续费).{0,20}\d{3,}",
                    raw,
                    re.I,
                )
            )

        chunks = [chunk for chunk in chunks if not is_commercial_chunk(chunk)]
    # 按库分组打标
    by_ds: Dict[str, List[Dict[str, Any]]] = {}
    for c in chunks:
        did = str(c.get("dataset_id") or PUBLIC_DATASET_ID)
        by_ds.setdefault(did, []).append(c)
    parts: List[str] = []
    for did, items in by_ds.items():
        label = _dataset_label(did)
        title = (
            f"【{label}·{did}】公开参考资料（不作为现行价格或权益依据）："
            if public
            else f"【{label}·{did}】回答时优先依据以下摘录："
        )
        block = format_knowledge_block(items, limit=top_k, title=title)
        if block:
            parts.append(block)
    return "\n\n".join(parts)


def last_user_text(messages: Optional[List[Any]]) -> str:
    if not messages:
        return ""
    for item in reversed(list(messages)):
        role = getattr(item, "role", None)
        content = getattr(item, "content", None)
        if role is None and isinstance(item, dict):
            role = item.get("role")
            content = item.get("content")
        if str(role or "") != "user":
            continue
        if isinstance(content, list):
            parts: List[str] = []
            for part in content:
                if isinstance(part, dict) and str(part.get("type") or "") == "text":
                    parts.append(str(part.get("text") or ""))
                elif isinstance(part, str):
                    parts.append(part)
            return " ".join(p for p in parts if p).strip()
        return str(content or "").strip()
    return ""


__all__ = [
    "PUBLIC_DATASET_ID",
    "INTERNAL_DATASET_ID",
    "PERSY_DATASET_ID",
    "XIAOC_PERMISSIONS",
    "VisitorIdentity",
    "permission_policy",
    "xiaoc_system_prompt",
    "format_knowledge_block",
    "format_visitor_block",
    "identity_from_guest",
    "identity_from_user",
    "resolve_user_identity",
    "active_plan_id_for_user",
    "sanitize_visitor_id",
    "sanitize_visitor_label",
    "mask_email",
    "is_private_dataset_id",
    "dataset_allowed_for_mode",
    "retrieve_dataset_knowledge",
    "retrieve_knowledge_for_mode",
    "retrieve_persy_knowledge",
    "knowledge_block_for_query",
    "last_user_text",
]
