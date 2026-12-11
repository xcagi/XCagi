"""分块上下文：章节标题提取与相邻块窗口扩展（small-to-big 检索）。"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.infrastructure.rag import RetrievedChunk

_HEADING = re.compile(r"(?m)^(#{1,6})[ \t]([^\n]*)")
_MAX_SECTION_CHARS = 200


def _section_titles(text: str, offsets: Iterable[int]) -> list[str]:
    if not text:
        return ["" for _ in offsets]
    ends = [max(0, min(len(text), int(offset) + 1)) for offset in offsets]
    spans = [match.span(2) for match in _HEADING.finditer(text, 0, max(ends, default=0))]
    starts = [start for start, _ in spans]
    titles = []
    for end in ends:
        index = bisect_right(starts, end) - 1
        if index < 0:
            titles.append("")
        else:
            start, stop = spans[index]
            # Preserve the old prefix scan even when the offset is inside a heading.
            titles.append(text[start : min(stop, end)].strip()[:_MAX_SECTION_CHARS])
    return titles


def section_title(text: str, offset: int) -> str:
    """返回偏移位置之前最近的 Markdown 标题（没有则为空）。"""
    return _section_titles(text, [offset])[0]


def section_metadata_batch(text: str, offsets: Iterable[int]) -> list[dict[str, str]]:
    """一次扫描文档标题，为每个原始偏移生成章节元数据。"""
    return [{"section": title} if title else {} for title in _section_titles(text, offsets)]


def section_metadata(text: str, offset: int) -> dict[str, str]:
    return section_metadata_batch(text, [offset])[0]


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


_SHEET_MARKER = re.compile(r"(?m)^# sheet:([^\n\r]+)")
_TABLE_MARKER = re.compile(r"(?m)^\[(table|page) \d+\]")


def _table_context(texts: list[str], *, max_chars: int = 4000) -> str:
    """命中片段附近有 ``[table N]`` 时返回完整 Markdown 表格（跨块拼接、有预算）。"""
    started = False
    parts: list[str] = []
    used = 0
    for raw in texts:
        text = str(raw or "")
        markers = list(_TABLE_MARKER.finditer(text))
        if not started:
            marker = next((match for match in markers if match.group(1) == "table"), None)
            if marker is None:
                continue
            started = True
            segment = text[marker.start() :]
        else:
            if markers and markers[0].start() == 0:
                break
            segment = text
        following = _TABLE_MARKER.search(segment, 1)
        if following is not None:
            segment = segment[: following.start()]
        remaining = max_chars - used
        if len(segment) > remaining:
            segment = segment[:remaining]
        parts.append(segment)
        used += len(segment)
        if used >= max_chars or following is not None:
            break
    return "\n".join(part for part in parts if part).strip()


def _join_adjacent(left_start: int, left: str, right_start: int, right: str) -> str | None:
    """Join only a contiguous or text-consistent overlapping chunk."""
    offset = right_start - left_start
    if offset < 0 or offset > len(left) + 1:
        return None
    if offset == len(left) + 1:
        if not left.rstrip().endswith("|") or not right.lstrip().startswith("|"):
            return None
        return left + "\n" + right
    overlap = min(len(right), len(left) - offset)
    if left[offset : offset + overlap] != right[:overlap]:
        return None
    return left + right[overlap:]


def _table_context_for_hit(window: list[tuple[int, str]], hit: int) -> str:
    """Bind the table to the hit, not the first marker in its neighborhood."""
    start, text = window[hit]
    markers = list(_TABLE_MARKER.finditer(text))
    tables = [marker for marker in markers if marker.group(1) == "table"]
    if len(tables) > 1:
        return ""
    if tables:
        marker = tables[0]
        # A row before this marker or a later page boundary makes the hit ambiguous.
        if re.search(r"(?m)^\s*\|", text[: marker.start()]) or any(
            other.start() > marker.start() for other in markers
        ):
            return ""
        anchor = marker.start()
    else:
        if markers or hit == 0 or not text.lstrip().startswith("|"):
            return ""
        previous_start, previous = window[hit - 1]
        previous_markers = list(_TABLE_MARKER.finditer(previous))
        if not previous_markers or previous_markers[-1].group(1) != "table":
            return ""
        anchor = previous_markers[-1].start()
        if previous_start + anchor >= start:
            return ""
        joined = _join_adjacent(previous_start, previous, start, text)
        if joined is None:
            return ""
        # Do not extend a prior table across prose or an unrecognized boundary.
        if any(line.strip() and not line.lstrip().startswith("|") for line in joined[anchor:].splitlines()[1:]):
            return ""
        start, text = previous_start, joined
    for next_start, following in window[hit + 1 :]:
        if _TABLE_MARKER.search(text, anchor + 1) or len(text) - anchor >= 4000:
            break
        joined = _join_adjacent(start, text, next_start, following)
        if joined is None:
            break
        text = joined
    return _table_context([text[anchor:]])


def _attach_document_contexts(
    rows: list[dict[str, Any]], scoped_chunks: list[RetrievedChunk]
) -> None:
    """Project worksheet/table context from this query's current authorized chunks."""

    def key(meta: dict[str, Any]) -> tuple[Any, Any, Any]:
        return meta.get("tenant_id"), meta.get("document_id"), meta.get("document_version")

    hits: dict[tuple[Any, Any, Any], list[dict[str, Any]]] = {}
    for row in rows:
        meta = row.get("metadata") or {}
        if meta.get("document_id"):
            hits.setdefault(key(meta), []).append(row)
    if not hits:
        return

    documents: dict[tuple[Any, Any, Any], list[RetrievedChunk]] = {
        identity: [] for identity in hits
    }
    for chunk in scoped_chunks:
        siblings = documents.get(key(chunk.metadata or {}))
        if siblings is not None:
            siblings.append(chunk)

    for identity, document_rows in hits.items():
        siblings = documents[identity]
        sheets: dict[int, str] = {}
        for chunk in siblings:
            for match in _SHEET_MARKER.finditer(chunk.text):
                # Overlapping chunks can have markers at the same offset. Keep
                # the first in the authorized snapshot, as in the original scan.
                sheets.setdefault(chunk.char_start + match.start(), match.group(1).strip())
        sheet_starts = sorted(sheets)
        siblings.sort(key=lambda item: item.char_start)
        first_position: dict[int, int] = {}
        positioned: list[tuple[int, str]] = []
        for index, chunk in enumerate(siblings):
            offset = chunk.char_start
            first_position.setdefault(offset, index)
            positioned.append((offset, chunk.text))

        for row in document_rows:
            meta = row["metadata"]
            start = row["char_start"]
            markers = _SHEET_MARKER.findall(row.get("text") or "")
            if markers:
                meta["sheet_context"] = "片段含工作表边界：" + "、".join(markers)
            else:
                previous = bisect_right(sheet_starts, start) - 1
                if previous >= 0:
                    meta["sheet_context"] = sheets[sheet_starts[previous]]
            pos = first_position.get(start)
            if pos is None or positioned[pos][1] != (row.get("text") or ""):
                continue
            left = max(0, pos - 1)
            table = _table_context_for_hit(positioned[left : pos + 3], pos - left)
            if table.startswith("[table"):
                meta["table_context"] = table


def _named_sheet_context(
    query: str, top: list[RetrievedChunk], scoped_chunks: list[RetrievedChunk]
) -> list[dict[str, Any]]:
    """Expand matching worksheet text without crossing document or tenant boundaries."""
    selected = {
        ((c.metadata or {}).get("document_id"), (c.metadata or {}).get("document_version"))
        for c in top
        if (c.metadata or {}).get("document_id")
    }
    contexts: list[dict[str, Any]] = []
    for document_id, version in sorted(selected, key=lambda item: (str(item[0]), str(item[1]))):
        document = sorted(
            (
                c
                for c in scoped_chunks
                if (c.metadata or {}).get("document_id") == document_id
                and (c.metadata or {}).get("document_version") == version
            ),
            key=lambda c: c.char_start,
        )
        headers = sorted(
            {
                (c.char_start + match.start(), match.group(1).strip())
                for c in document
                for match in re.finditer(r"(?m)^# sheet:([^\n\r]+)", c.text)
            }
        )
        for index, (start, sheet) in enumerate(headers):
            if len(sheet) < 2 or sheet not in query:
                continue
            end = headers[index + 1][0] if index + 1 < len(headers) else float("inf")
            parts: list[str] = []
            cursor = start
            total = 0
            truncated = False
            for chunk in document:
                chunk_end = chunk.char_start + len(chunk.text)
                left = max(start, cursor, chunk.char_start)
                right = min(end, chunk_end)
                if left >= right:
                    continue
                part = chunk.text[int(left - chunk.char_start) : int(right - chunk.char_start)]
                remaining = 12000 - total
                if len(part) > remaining:
                    part, truncated = part[:remaining], True
                parts.append(part)
                total += len(part)
                cursor = int(right)
                if truncated or total >= 12000:
                    truncated = True
                    break
            if parts:
                contexts.append(
                    {
                        "sheet": sheet,
                        "source": str((document[0].metadata or {}).get("source") or ""),
                        "text": "\n".join(parts),
                        "truncated": truncated,
                    }
                )
            if len(contexts) >= 4:
                return contexts
    return contexts
