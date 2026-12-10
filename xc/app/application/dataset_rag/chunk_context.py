"""分块上下文：章节标题提取与相邻块窗口扩展（small-to-big 检索）。"""

from __future__ import annotations

import bisect
import re
from typing import Any

_HEADING = re.compile(r"(?m)^(#{1,6})[ \t]([^\n]*)")
_MAX_SECTION_CHARS = 200


class DocumentSectionIndex:
    """Heading spans for repeated chunk lookups within one document."""

    def __init__(self, text: str):
        self._text = text
        self._spans = [match.span(2) for match in _HEADING.finditer(text)]
        self._starts = [start for start, _ in self._spans]

    def title(self, offset: int) -> str:
        if not self._text:
            return ""
        end = max(0, min(len(self._text), int(offset) + 1))
        index = bisect.bisect_right(self._starts, end) - 1
        if index < 0:
            return ""
        start, title_end = self._spans[index]
        return self._text[start : min(title_end, end)].strip()[:_MAX_SECTION_CHARS]

    def metadata(self, offset: int) -> dict[str, str]:
        title = self.title(offset)
        return {"section": title} if title else {}


def section_title(text: str, offset: int) -> str:
    """返回偏移位置之前最近的 Markdown 标题（没有则为空）。"""
    if not text:
        return ""
    end = max(0, min(len(text), int(offset) + 1))
    title = ""
    for match in _HEADING.finditer(text, 0, end):
        title = match.group(2).strip()
    return title[:_MAX_SECTION_CHARS]


def section_metadata(text: str, offset: int) -> dict[str, str]:
    title = section_title(text, offset)
    return {"section": title} if title else {}


def _leading_heading(text: str) -> str:
    """块开头就是 Markdown 标题时返回标题文字。"""
    match = _HEADING.match(str(text or "").lstrip())
    return match.group(2).strip()[:_MAX_SECTION_CHARS] if match else ""


def _has_internal_heading(text: str) -> bool:
    body = text.lstrip()
    first = _HEADING.match(body)
    return _HEADING.search(body, first.end() if first else 0) is not None


def section_context(chunk: Any, siblings: list[Any], *, max_chars: int = 4000) -> str:
    """把命中块扩展到同一章节的完整正文（small-to-big）；不跨文档/版本/章节。"""
    metadata = getattr(chunk, "metadata", None) or {}
    text = str(getattr(chunk, "text", "") or "")
    title = _leading_heading(text) or str(metadata.get("section") or "")
    if not title or _has_internal_heading(text):
        return text
    document_id = str(metadata.get("document_id") or "")
    if not document_id:
        return text
    version = metadata.get("document_version")
    siblings_scoped = sorted(
        (
            item
            for item in siblings
            if str((getattr(item, "metadata", None) or {}).get("document_id") or "") == document_id
            and (getattr(item, "metadata", None) or {}).get("document_version") == version
        ),
        key=lambda item: (item.char_start, item.chunk_index),
    )
    position = next(
        (
            i
            for i, item in enumerate(siblings_scoped)
            if item.chunk_index == chunk.chunk_index
            and item.char_start == chunk.char_start
            and item.char_end == chunk.char_end
            and item.text == text
        ),
        None,
    )
    if position is None:
        return text
    # Find this occurrence, including its heading. Any later heading starts a
    # new section even when its text happens to match the current title.
    start = end = position
    while start > 0 and not _leading_heading(siblings_scoped[start].text):
        previous = siblings_scoped[start - 1]
        previous_title = _leading_heading(previous.text) or (previous.metadata or {}).get("section")
        if previous_title != title or _has_internal_heading(previous.text):
            break
        start -= 1
    while end + 1 < len(siblings_scoped):
        following = siblings_scoped[end + 1]
        if (
            _HEADING.search(following.text.lstrip())
            or (following.metadata or {}).get("section") != title
        ):
            break
        end += 1
    # 从命中块向两侧扩展，保证命中内容一定在预算内。
    budget = max(1, int(max_chars))
    parts: list[str] = [text]
    used = len(parts[0])
    left, right = position - 1, position + 1
    while used < budget and (left >= start or right <= end):
        if left >= start:
            candidate = str(siblings_scoped[left].text or "")
            if used + 1 + len(candidate) <= budget:
                parts.insert(0, candidate)
                used += 1 + len(candidate)
                left -= 1
            else:
                left = -1
        if right <= end:
            candidate = str(siblings_scoped[right].text or "")
            if used + 1 + len(candidate) <= budget:
                parts.append(candidate)
                used += 1 + len(candidate)
                right += 1
            else:
                right = end + 1
    return "\n".join(part for part in parts if part)


def expanded_context(chunk: Any, siblings: list[Any], *, side_chars: int = 500) -> str:
    """把命中块与同文档相邻块拼成上下文窗口；不跨文档、不跨版本。"""
    metadata = getattr(chunk, "metadata", None) or {}
    document_id = str(metadata.get("document_id") or "")
    version = metadata.get("document_version")
    scoped = [
        item
        for item in siblings
        if str((getattr(item, "metadata", None) or {}).get("document_id") or "") == document_id
        and (getattr(item, "metadata", None) or {}).get("document_version") == version
    ]
    if not scoped:
        return str(getattr(chunk, "text", "") or "")
    ordered = sorted(scoped, key=lambda item: (item.char_start, item.chunk_index))

    def _key(item: Any) -> tuple[Any, Any, Any]:
        return (item.char_start, item.chunk_index, item.text[:32])

    position = next(
        (index for index, item in enumerate(ordered) if _key(item) == _key(chunk)),
        0,
    )
    parts: list[str] = []
    if position > 0:
        parts.append(ordered[position - 1].text[-side_chars:])
    parts.append(str(getattr(chunk, "text", "") or ""))
    if position + 1 < len(ordered):
        parts.append(ordered[position + 1].text[:side_chars])
    return "\n".join(part for part in parts if part)
