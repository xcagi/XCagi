"""Pure token estimation helpers for cognition-domain budgeting."""

from __future__ import annotations

import re

__all__ = ["estimate_tokens", "estimate_messages_tokens"]

_CN_CHAR_PATTERN = re.compile(r"[\u4e00-\u9fff]")
_CN_RUN_PATTERN = re.compile(_CN_CHAR_PATTERN.pattern + "+")
_CN_COUNT_BLOCK = 2048
_EN_WORD_PATTERN = re.compile(r"[a-zA-Z]+")

_CN_CHARS_PER_TOKEN = 1.5
_EN_WORDS_PER_TOKEN = 1.3


def estimate_tokens(text: str | None) -> int:
    """Roughly estimate text tokens for context-window budgeting."""
    if not text:
        return 0
    cn_chars = 0
    if not text.isascii():
        if len(text) <= _CN_COUNT_BLOCK:
            cn_chars = len(_CN_CHAR_PATTERN.findall(text))
        else:
            for start in range(0, len(text), _CN_COUNT_BLOCK):
                end = start + _CN_COUNT_BLOCK
                # Both paths count exactly the same code points. A bounded sample
                # avoids joining many single-character runs in fragmented text.
                sample = _CN_RUN_PATTERN.findall(text, start, start + 64)
                if len("".join(sample)) <= 2 * len(sample):
                    cn_chars += len(_CN_CHAR_PATTERN.findall(text, start, end))
                else:
                    cn_chars += len("".join(_CN_RUN_PATTERN.findall(text, start, end)))
    if len(text) <= _CN_COUNT_BLOCK:
        en_words = len(_EN_WORD_PATTERN.findall(text))
    else:
        en_words = 0
        for start in range(0, len(text), _CN_COUNT_BLOCK):
            en_words += len(_EN_WORD_PATTERN.findall(text, start, start + _CN_COUNT_BLOCK))
            # A word spanning a block boundary is matched in both blocks.
            if start and text[start - 1].isascii() and text[start - 1].isalpha():
                if text[start].isascii() and text[start].isalpha():
                    en_words -= 1
    return int(cn_chars * _CN_CHARS_PER_TOKEN + en_words * _EN_WORDS_PER_TOKEN)


def estimate_messages_tokens(messages: list[dict[str, str]] | None) -> int:
    """Estimate total tokens for OpenAI-style messages."""
    if not messages:
        return 0
    total = 0
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, str):
            total += estimate_tokens(content)
        elif content is not None:
            total += estimate_tokens(str(content))
    return total
