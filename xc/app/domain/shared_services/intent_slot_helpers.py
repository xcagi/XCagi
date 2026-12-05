"""Business intent slots, model messages and deterministic customer-name extraction."""

from __future__ import annotations

import re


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
