"""
中文数字解析工具

支持 0-99 的中文数字转换
"""

import re

_CN_DIGITS = {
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
_CN_TENS = re.compile(r"([一二两三四五六七八九]?)十([一二两三四五六七八九]?)")
_CN_NUMERALS = "零〇一二两三四五六七八九十百千万亿"
_CN_NUMBER_TOKEN = re.compile(
    rf"(?<![{_CN_NUMERALS}])[零〇一二两三四五六七八九十][{_CN_NUMERALS}]*"
)


def cn_to_number(cn: str) -> int | None:
    """
    将中文数字转换为整数

    支持范围：零/〇 → 0 到 九十九 → 99

    规则：
    - 个位：零(0) 一(1) 二(2) 两(2) 三(3) 四(4) 五(5) 六(6) 七(7) 八(8) 九(9)
    - 十位：十(10) 十几(11-19) 几十(20/30/.../90) 几十几(21-99)

    Examples:
        零 → 0, 一 → 1, 十 → 10, 十一 → 11, 二十 → 20, 二十八 → 28, 九十九 → 99

    Args:
        cn: 中文数字字符串

    Returns:
        转换后的整数，解析失败返回 None
    """
    if not cn:
        return None

    cn = cn.strip()

    if cn in _CN_DIGITS:
        return _CN_DIGITS[cn]

    match = _CN_TENS.fullmatch(cn)
    if match:
        tens, ones = match.groups()
        return _CN_DIGITS.get(tens, 1) * 10 + _CN_DIGITS.get(ones, 0)

    return None


def extract_number_from_text(text: str) -> int | None:
    """
    从文本中提取中文或阿拉伯数字

    优先提取阿拉伯数字，如果不存在则尝试提取中文数字

    Args:
        text: 原始文本

    Returns:
        提取到的数字，或 None
    """
    if not text:
        return None

    # 先尝试阿拉伯数字
    arabic_match = re.search(r"(\d+)", text)
    if arabic_match:
        try:
            return int(arabic_match.group(1))
        except ValueError:
            pass

    # 匹配完整数词，避免把一百二十截成一或二十。
    cn_match = _CN_NUMBER_TOKEN.search(text)
    if cn_match:
        return cn_to_number(cn_match.group(0))

    return None


def quantity_token_with_unit(text: str, unit: str = "桶") -> str | None:
    """Read the complete numeral before a literal unit in linear time."""
    if not unit:
        return None
    search_from = 0
    while (unit_start := text.find(unit, search_from)) >= 0:
        end = unit_start
        while end and text[end - 1].isspace():
            end -= 1
        start = end
        while start and (text[start - 1].isdecimal() or text[start - 1] in _CN_NUMERALS):
            start -= 1
        if start < end:
            return text[start:end]
        search_from = unit_start + len(unit)
    return None


def parse_quantity_with_unit(text: str, unit: str = "桶") -> int | None:
    """
    从文本中解析 "数字+单位" 形式的数量

    Args:
        text: 原始文本
        unit: 单位名称，默认 '桶'

    Returns:
        解析到的数量，或 None
    """
    if not text:
        return None

    token = quantity_token_with_unit(text, unit)
    if token is None:
        return None
    return int(token) if token.isdecimal() else cn_to_number(token)


# 保持向后兼容
_cn_number = cn_to_number
