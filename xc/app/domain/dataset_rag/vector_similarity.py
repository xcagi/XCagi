"""Cosine score for dense embedding lists used in retrieval and chunking."""

from __future__ import annotations

import math
from collections.abc import Callable


def embedding_fingerprint(embedder: Callable[[str], list[float]] | None) -> str:
    owner = getattr(embedder, "__self__", embedder)
    identity = getattr(owner, "embedding_fingerprint", "")
    return identity if isinstance(identity, str) else ""


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)
