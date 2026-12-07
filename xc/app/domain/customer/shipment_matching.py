"""Customer name matching shared by shipment lookup, templates and number mode."""

import re


def shipment_customer_match_key(value: object) -> str:
    """Preserve branch names inside brackets when matching shipment customers."""
    text = str(value or "").strip().lower()
    text = re.sub(r"(有限责任公司|有限公司|公司|家私|家具|商贸|贸易|建材|装饰)", "", text)
    return re.sub(r"[\s\-_()（）【】\[\]·,，.。/\\]+", "", text)
