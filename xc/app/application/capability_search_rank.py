"""Shared lightweight multilingual capability ranking; never an authority check."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import OrderedDict
from collections.abc import Iterable
from threading import Lock

from app.domain.dataset_rag.vector_similarity import cosine_similarity
from app.utils.operational_errors import RECOVERABLE_ERRORS

_WORDS = re.compile(r"[a-z0-9_]+|[\u3400-\u9fff]+")
_ALIASES = (
    ("商品数量", "商品总数"),
    ("商品个数", "商品总数"),
    ("商品总量", "商品总数"),
    ("市场有多少商品", "市场 商品总数"),
    ("市场有几个商品", "市场 商品总数"),
    ("商品有多少", "商品总数"),
    ("商品有几个", "商品总数"),
    ("交付情况", "交付统计"),
    ("客户交付进度", "客户交付"),
    ("销售单", "销售订单"),
    ("采购单", "采购订单"),
    ("存货", "库存"),
    ("考勤打卡", "考勤"),
    ("工资条", "薪资"),
    ("对账单", "对账"),
    ("售后工单", "售后服务"),
)
_GENERIC = frozenset({"查询", "统计", "查看", "请问", "一下", "多少", "帮我", "数量", "总数"})
# Strip conversational wrappers before splitting into Chinese bigrams; otherwise
# boundary grams such as “查市” and “问客” overwhelm the actual domain words.
_QUERY_WRAPPERS = re.compile(r"请问|麻烦|帮我|给我|查一下|看一下|查询一下|查看一下|有多少|有几个|有几家|是多少")


# Business concepts are search vocabulary, not registered actions or permissions.
_DOMAIN_CONCEPTS = (
    ("库存", "存货", "仓里", "仓储", "仓库", "余量", "现货", "缺货", "inventory", "stock", "warehouse"),
    ("商品", "产品", "货品", "物料", "sku", "product", "goods", "material"),
    ("采购", "进货", "采买", "补货", "purchase", "procurement", "replenishment"),
    ("销售", "卖出", "销货", "sales", "sell"),
    ("交付", "履约", "客户上线", "客户实施", "delivery", "fulfillment", "onboarding"),
    ("出货", "发货", "寄出", "运单", "物流", "shipment", "shipping", "logistics"),
    ("客户", "客商", "买家", "customer", "client"),
    ("供应商", "供货商", "vendor", "supplier"),
    ("考勤", "出勤", "缺勤", "迟到", "打卡", "attendance", "timekeeping"),
    ("薪资", "工资", "薪酬", "payroll", "salary", "wage"),
    ("排班", "班次", "轮班", "shift", "roster", "schedule"),
    ("对账", "账单", "账务核对", "reconciliation", "statement"),
    ("发票", "开票", "票据", "invoice", "billing"),
    ("售后", "维修工单", "客诉", "after-sales", "support_ticket"),
    ("市场", "商店", "商城", "上架", "market", "marketplace", "store"),
    ("员工", "同事", "人员", "岗位", "employee", "staff", "personnel"),
    ("文档", "文件", "报告", "document", "report", "file"),
    ("表格", "工作簿", "电子表格", "excel", "spreadsheet", "workbook"),
    ("预订", "预约", "订房", "booking", "reservation"),
)
_ACTION_CONCEPTS = (
    ("查询", "查看", "查找", "读取", "看看", "检索", "read", "query", "get", "list", "search"),
    ("统计", "总览", "汇总", "合计", "多少", "几个", "几件", "overview", "count", "total", "aggregate"),
    ("新建", "新增", "创建", "录入", "登记", "create", "add", "register"),
    ("修改", "更新", "调整", "更正", "update", "edit", "correct"),
    ("导出", "下载", "export", "download"),
    ("导入", "上传", "import", "upload"),
    ("核验", "核对", "校验", "复核", "verify", "validate", "check"),
)


def _concept_ids(text: str, groups: tuple[tuple[str, ...], ...]) -> set[int]:
    words = set(re.findall(r"[a-z0-9]+", text))
    return {
        index
        for index, aliases in enumerate(groups)
        if any(
            alias in words if alias.isascii() and alias.isalnum() else alias in text
            for alias in aliases
        )
    }


def historical_success_rate(history: dict) -> float:
    """Neutral for missing evidence; smooth small observed samples."""
    completed = history.get("verified_completed")
    failed = history.get("failed")
    if (
        history.get("status") == "observed"
        and type(completed) is int and completed >= 0
        and type(failed) is int and failed >= 0
        and completed + failed > 0
    ):
        return (completed + 1) / (completed + failed + 2)
    return 0.5


def _normalize(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).casefold()
    for source, target in _ALIASES:
        text = text.replace(source, target)
    return text.strip()


def _terms(value: str) -> set[str]:
    terms: set[str] = set()
    for word in _WORDS.findall(value):
        if word.isascii() or len(word) == 1:
            terms.add(word)
        else:
            terms.update(word[i:i + 2] for i in range(len(word) - 1))
    return terms - _GENERIC or terms


def capability_search_score(
    query: str, identity: str, description: str, *, domain: str = ""
) -> int:
    """Exact identity/phrase first, then domain concepts and lexical coverage.

    No embedding/model call, no authorization caching, no popularity override.
    A nonpositive result is not a candidate for a nonempty query.
    """
    query = _normalize(query)[:200]
    identity = _normalize(identity)
    text = f"{identity} {_normalize(description)} {_normalize(domain)}"
    if not query:
        return 0
    if query == identity:
        return 1000
    if query in text:
        return 100 + len(query)
    content = _QUERY_WRAPPERS.sub(" ", query)
    terms = _terms(content) or _terms(query)
    matches = {term for term in terms if term in text}
    domains = _concept_ids(query, _DOMAIN_CONCEPTS) & _concept_ids(text, _DOMAIN_CONCEPTS)
    if not matches and not domains:
        return 0
    actions = _concept_ids(query, _ACTION_CONCEPTS) & _concept_ids(text, _ACTION_CONCEPTS)
    # Action concepts alone cannot turn an unrelated domain into a match.
    return min(
        99, 10 * len(matches) + sum(len(term) for term in matches)
        + 24 * len(domains) + 6 * len(actions),
    )


# Cache immutable descriptor vectors only; never cache task queries or authority.
_VECTOR_LIMIT = 1024
_VECTOR_CACHE: OrderedDict[tuple[str, str], list[float]] = OrderedDict()
_VECTOR_LOCK = Lock()
_SEMANTIC_MIN = 0.80


def _semantic_scores(query: str, descriptors: dict[str, str]) -> dict[str, float]:
    """Reuse the host's already-loaded local model without external disclosure."""
    from app.infrastructure.llm.embedding_service import get_default_embedding_service

    try:
        service = get_default_embedding_service()
        if service is None or service.mode not in {"local", "fastembed"}:
            return {}
        vectors = service.embed_cached_local([query])
        if len(vectors) != 1 or not vectors[0]:
            return {}
        query_vector = vectors[0]
        if not all(map(math.isfinite, query_vector)):
            return {}
        fingerprint = service.embedding_fingerprint
        missing: dict[str, str] = {}
        found: dict[str, list[float]] = {}
        with _VECTOR_LOCK:
            for identity, descriptor in descriptors.items():
                key = (fingerprint, descriptor)
                vector = _VECTOR_CACHE.get(key)
                if vector is None:
                    missing[identity] = descriptor
                else:
                    _VECTOR_CACHE.move_to_end(key)
                    found[identity] = vector
        pending = list(missing.items())
        for start in range(0, len(pending), 64):
            batch = pending[start:start + 64]
            values = service.embed_cached_local([description for _, description in batch])
            if len(values) != len(batch):
                continue
            with _VECTOR_LOCK:
                for (identity, descriptor), vector in zip(batch, values):
                    if len(vector) != len(query_vector) or not all(map(math.isfinite, vector)):
                        continue
                    found[identity] = vector
                    key = (fingerprint, descriptor)
                    _VECTOR_CACHE[key] = vector
                    _VECTOR_CACHE.move_to_end(key)
                while len(_VECTOR_CACHE) > _VECTOR_LIMIT:
                    _VECTOR_CACHE.popitem(last=False)
        result = {}
        for identity, vector in found.items():
            similarity = cosine_similarity(query_vector, vector)
            if math.isfinite(similarity) and similarity >= _SEMANTIC_MIN:
                result[identity] = similarity
        return result
    except RECOVERABLE_ERRORS + (RuntimeError, TypeError, OverflowError):
        return {}


def capability_search_scores(
    query: str, candidates: Iterable[tuple[str, str, str]]
) -> dict[str, int]:
    """Hybrid search: lexical priority, dense paraphrase recall, no grants."""
    rows = list(candidates)
    query = str(query or "").strip()[:200]
    lexical = {
        identity: capability_search_score(query, identity, description, domain=domain)
        for identity, description, domain in rows
    }
    if not query or not rows or any(score == 1000 for score in lexical.values()):
        return lexical
    # Only descriptions, never task data or tool inputs, are indexed.
    descriptors = {
        identity: f"{identity} {description} {domain}"[:1000]
        for identity, description, domain in rows
    }
    for identity, similarity in _semantic_scores(query, descriptors).items():
        old = lexical[identity]
        if old >= 100:
            continue
        semantic = 20 + int(40 * (min(1.0, similarity) - _SEMANTIC_MIN) / (1 - _SEMANTIC_MIN))
        lexical[identity] = min(99, max(old, semantic) + (8 if old else 0))
    return lexical


def capability_contract(spec) -> dict:
    """Serialize the already-authorized action, identically for search and describe."""
    return {
        "tool_id": spec.tool_id,
        "action": spec.action,
        "description": spec.description,
        "input_schema": spec.input_schema,
        "output_schema": spec.output_schema,
        "schema_digest": spec.schema_digest,
        "read_only": spec.read_only,
        "read_only_if_unset": spec.read_only_if_unset,
        "risk": spec.risk,
        "idempotent": spec.idempotent,
        "required_params": spec.required_params,
        "timeout_seconds": spec.timeout_seconds,
        "approval_required": spec.approval_required,
    }
