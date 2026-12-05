"""Business intent slots, model messages and deterministic customer-name extraction."""

from __future__ import annotations

import re

from app.domain.conversation.services.chinese_number import cn_to_number as parse_chinese_number
from app.utils.operational_errors import RECOVERABLE_ERRORS

INTENT_DESCRIPTIONS = {
    "shipment_generate": "生成发货单、开单、打单、做出货单",
    "customers": "查看客户列表、购买单位、客户管理",
    "products": "查看产品列表、产品规格、产品库",
    "shipments": "查看发货记录、订单列表、出货记录",
    "wechat_send": "发微信、发消息给客户",
    "print_label": "打印标签、标签导出、商标打印、商标",
    "upload_file": "上传文件、导入数据、解析Excel",
    "materials": "原材料库存、材料库查询",
    "shipment_template": "发货单模板、模板设置",
    "template_extract": "提取模板、导出模板、提取Excel模板结构",
    "excel_decompose": "分解Excel、提取词条、表头提取",
    "business_docking": "业务对接、上传Excel、模板提取",
    "template_preview": "模板预览、模板列表、模板管理",
    "shipment_records": "出货记录、出货记录查询、出货记录导出",
    "wechat": "微信联系人、联系人列表、联系人缓存",
    "printer_list": "打印机列表、默认打印机",
    "settings": "系统设置、系统信息、开机启动",
    "tools_table": "工具表、工具能力列表",
    "other_tools": "其他工具",
    "ai_ecosystem": "AI生态、AI能力页",
    "show_images": "查看图片、产品图片",
    "show_videos": "查看视频",
    "greet": "问候、打招呼",
    "goodbye": "告别、再见",
    "help": "请求帮助、功能介绍",
    "negation": "否定指令、不要做某事",
    "customer_export": "导出客户列表、导出Excel",
    "customer_edit": "修改客户信息、修改设置",
    "customer_supplement": "补充客户信息、添加联系人",
}


def cn_to_number(cn: str) -> int:
    """中文数字转整数"""
    return parse_intent_quantity(cn) or 0


def parse_intent_quantity(cn: str) -> int | None:
    """Decode positional numerals and preserve the legacy digit-string fallbacks."""
    if any(unit in cn for unit in "十百千万亿"):
        return parse_chinese_number(cn)
    cn_map = {
        "零": 0,
        "〇": 0,
        "一": 1,
        "二": 2,
        "两": 2,
        "三": 3,
        "四": 4,
        "五": 5,
        "六": 6,
        "七": 7,
        "八": 8,
        "九": 9,
    }
    try:
        if cn in cn_map:
            return cn_map[cn]
        result = 0
        for char in cn:
            if char in cn_map:
                result = result * 10 + cn_map[char]
        return result if result > 0 else int(cn)
    except RECOVERABLE_ERRORS:
        digits = re.search(r"\d+", cn)
        return int(digits.group()) if digits else None


def extract_multi_unit_names(message: str) -> list[str]:
    """Extract one or more customer names from a shipment phrase."""
    clean_message = message
    for prefix in ("发货单", "送货单", "出货单", "开单", "生成"):
        if clean_message.startswith(prefix):
            clean_message = clean_message[len(prefix) :].strip()

    quantity_pattern = r"\d+[桶箱件个]|[一二三四五六七八九十零〇]+[桶箱件个]"
    separators = ["和", "、", ",", "，"]
    if any(separator in clean_message for separator in separators):
        parts = re.split("|".join(re.escape(value) for value in separators), clean_message)
        names = []
        for part in parts:
            part = part.strip()
            if not part:
                continue
            name = extract_name_before_quantity(part, quantity_pattern)
            if name:
                names.append(name)
        if names:
            return names

    name = extract_name_before_quantity(clean_message, quantity_pattern)
    return [name] if name else []


def extract_name_before_quantity(text: str, quantity_pattern: str) -> str | None:
    """Extract a 2-10 character customer name before a quantity token."""
    quantity = re.search(quantity_pattern, text)
    name_part = text[: quantity.start()] if quantity else text
    name_part = name_part.strip().rstrip("和的")
    match = re.match(r"^([^\s\d]{2,10})", name_part)
    if match:
        return match.group(1)
    if 2 <= len(name_part) <= 10:
        return name_part
    return None


SLOT_DEFINITIONS = {
    "unit_name": "购买单位、销售客户（如：七彩乐园、侯雪梅）",
    "model_number": "产品编号、型号（如：9803、2025）",
    "tin_spec": "产品规格、桶规格（如：28、20）",
    "quantity_tins": "产品数量、桶数（如：1桶、3桶、5桶）",
    "contact_person": "联系人姓名（如：向总、张经理）",
    "contact_phone": "联系电话、手机号",
    "contact_address": "联系地址",
    "order_no": "订单编号",
    "keyword": "搜索关键词",
}


def intent_messages(
    message: str,
    context: list[dict[str, str]] | None,
    descriptions: dict[str, str],
    slots: dict[str, str],
) -> list[dict[str, str]]:
    intent_list = "\n".join(f"- {key}: {value}" for key, value in descriptions.items())
    slot_list = "\n".join(f"- {key}: {value}" for key, value in slots.items())

    system_prompt = f"""你是一个业务助手意图分类器。根据用户消息，识别意图和提取关键信息。

可选意图：
{intent_list}

槽位定义：
{slot_list}

分析要求：
1. 识别主意图（intent）
2. 提取所有提到的槽位信息（slots）
3. 如果是否定指令（不要、别），intent为negation，slots为空
4. 数量词需要标注真实数值

回复格式（严格JSON）：
{{"intent": "意图ID", "confidence": 0.0-1.0, "slots": {{"槽位名": "槽位值", ...}}, "reasoning": "简短分析"}}"""

    user_message = message
    if context:
        history = "\n".join(f"{m['role']}: {m['content']}" for m in context[-3:])
        user_message = f"对话历史：\n{history}\n\n当前消息：{message}"
    return [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_message}]
