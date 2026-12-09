"""引用溯源（Citation Tracking）。

解析 LLM 响应中的 `[1][2]` 标记，映射回 `RetrievedChunk`，输出 `citations` 字段。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from .hybrid_retriever import RetrievedChunk

logger = logging.getLogger(__name__)


@dataclass
class Citation:
    """单条引用。"""

    index: int
    text: str
    source: str
    chunk_index: int
    char_range: tuple[int, int]
    source_url: str = ""
    page: int | None = None
    document_id: str = ""


class CitationTracker:
    """
    把 LLM 响应中的 `[1][2]` 标记 → `Citation` 列表。

    用法：
      tracker = CitationTracker(retrieved_chunks=[...])
      response_text, citations = tracker.attach_citations(llm_output)
    """

    CITE_PATTERN = re.compile(r"\[(\d+)\]")

    def __init__(self, retrieved_chunks: list[RetrievedChunk]) -> None:
        self._chunks = retrieved_chunks

    def attach_citations(self, llm_output: str) -> tuple[str, list[Citation]]:
        """
        返回 (clean_text, citations)。
        clean_text 移除 [1][2] 标记；citations 列出每条被引用的 chunk。
        """
        text, citations, _ = self.attach_with_occurrences(llm_output)
        return text, citations

    def attach_with_occurrences(
        self, llm_output: str
    ) -> tuple[str, list[Citation], list[dict[str, int]]]:
        """Offsets are insertion points in the final stripped answer, in Unicode code points."""
        raw = llm_output or ""
        parts: list[str] = []
        occurrences: list[dict[str, int]] = []
        end = offset = 0
        for match in self.CITE_PATTERN.finditer(raw):
            parts.append(raw[end:match.start()])
            offset += match.start() - end
            end = match.end()
            try:
                index = int(match.group(1))
            except ValueError:
                continue
            if 1 <= index <= len(self._chunks):
                occurrences.append({"index": index, "offset": offset})
        parts.append(raw[end:])
        marked_text = "".join(parts)
        leading = len(marked_text) - len(marked_text.lstrip())
        clean_text = marked_text.strip()
        for occurrence in occurrences:
            occurrence["offset"] = max(0, min(len(clean_text), occurrence["offset"] - leading))
        cited_indexes = sorted({item["index"] for item in occurrences})
        citations: list[Citation] = []
        for idx in cited_indexes:
            c = self._chunks[idx - 1]
            citations.append(
                Citation(
                    index=idx,
                    text=c.text,
                    source=c.source,
                    chunk_index=c.chunk_index,
                    char_range=(c.char_start, c.char_end),
                    source_url=c.source_url,
                    page=c.page,
                    document_id=str((c.metadata or {}).get("document_id") or ""),
                )
            )

        return clean_text, citations, occurrences

    def format_for_prompt(self, *, max_chars: int = 3000) -> str:
        """给 LLM 注入引用索引提示，受固定字符预算约束。"""
        return self.format_for_prompt_with_count(max_chars=max_chars)[0]

    def format_for_prompt_with_count(self, *, max_chars: int = 3000) -> tuple[str, int]:
        """Return the prompt and number of evidence entries actually emitted."""
        prompt, count, _, _ = self.format_for_prompt_with_stats(
            max_chars=max_chars,
            max_excerpt_chars=120,
            max_source_chars=None,
        )
        return prompt, count

    def format_for_prompt_with_stats(
        self,
        *,
        max_chars: int = 3000,
        max_excerpt_chars: int | None = 120,
        max_source_chars: int | None = None,
    ) -> tuple[str, int, int, bool]:
        """Return (prompt, visible_count, emitted_excerpt_chars, was_truncated)."""
        if not self._chunks:
            return "", 0, 0, False
        budget = max(0, int(max_chars))
        lines = ["【参考资料】（请在回答中用 [1][2] 等标注来源）："]
        current_len = len(lines[0])
        emitted_excerpt_chars = 0
        was_truncated = False
        for i, c in enumerate(self._chunks, start=1):
            src = c.source_url or (f"chunk_{c.chunk_index}" if c.chunk_index else "source")
            if max_source_chars is not None and len(src) > max_source_chars:
                src = src[: max(1, max_source_chars - 1)] + "…"
            page_info = f", 第{c.page}页" if c.page is not None else ""
            raw_excerpt = c.text.replace("\n", " ")
            excerpt = raw_excerpt
            if max_excerpt_chars is not None and len(excerpt) > max_excerpt_chars:
                excerpt = excerpt[:max_excerpt_chars]
                was_truncated = True
            prefix = f"  [{i}] {src}{page_info}: "
            line = f"{prefix}{excerpt}"
            next_len = current_len + 1 + len(line)
            if next_len > budget:
                avail = budget - current_len - 1 - len(prefix)
                if max_excerpt_chars is None and avail >= 2 and len(excerpt) > avail:
                    excerpt = excerpt[: avail - 1] + "…"
                    line = f"{prefix}{excerpt}"
                    lines.append(line)
                    current_len += 1 + len(line)
                    emitted_excerpt_chars += len(excerpt)
                was_truncated = True
                break
            lines.append(line)
            current_len = next_len
            emitted_excerpt_chars += len(excerpt)
        if len(lines) <= 1:
            return "", 0, 0, was_truncated or bool(self._chunks)
        return "\n".join(lines), len(lines) - 1, emitted_excerpt_chars, was_truncated
