"""BM25 sparse vectors (IDF computed server-side by Qdrant Modifier.IDF)."""
from __future__ import annotations

import re
import unicodedata

K1 = 1.2
B = 0.75
DEFAULT_AVG_LEN = 95.4
_STOP = frozenset("""
a al algo an and any are as at be been both but by can de del did do does el en
for from had has have he her his how i if in into is it its la las le lo los me
mi my no nor not o of on once only or other our out over own para por que quien
se she should so some su sus such than that the their them then there these they
this those through to too un una uno unos up very was we were what when where
which while who whom why will with y you your
""".split())

_WORD = re.compile(r"[a-z0-9]+")


def tokenize(text: str) -> list[str]:
    """Lowercase, accent-folded, stopword-filtered tokens."""
    folded = "".join(
        c for c in unicodedata.normalize("NFKD", text or "")
        if not unicodedata.combining(c)
    ).lower()
    return [w for w in _WORD.findall(folded) if len(w) > 1 and w not in _STOP]


def term_index(term: str) -> int:
    """Deterministic 32-bit FNV-1a index (never Python randomized hash())."""
    h = 2166136261
    for ch in term.encode("utf-8"):
        h = ((h ^ ch) * 16777619) & 0xFFFFFFFF
    return h


def document_vector(text: str, avg_len: float = DEFAULT_AVG_LEN) -> dict[int, float]:
    """Vector sparse de un documento: {índice: peso BM25 sin IDF}."""
    tokens = tokenize(text)
    if not tokens:
        return {}
    counts: dict[str, int] = {}
    for t in tokens:
        counts[t] = counts.get(t, 0) + 1
    norm = K1 * (1.0 - B + B * (len(tokens) / (avg_len or 1.0)))
    return {term_index(t): (tf * (K1 + 1.0)) / (tf + norm) for t, tf in counts.items()}


def payload_text(payload: dict, *, title_boost: int = 3) -> str:
    """BM25 text built strictly from a Qdrant payload dict."""
    parts: list[str] = []
    for _ in range(title_boost):
        parts += [
            payload.get("title") or "",
            payload.get("original_title") or "",
            payload.get("title_es") or "",
        ]
    for key in ("directors", "cast", "keywords", "genres"):
        value = payload.get(key) or []
        parts.append(" ".join(value[:8] if key == "cast" else value))
    parts.append(payload.get("collection_name") or "")
    parts.append(payload.get("cinematic_description") or payload.get("overview") or "")
    return " ".join(p for p in parts if p)


def sparse_from_payload(payload: dict):
    """`models.SparseVector` para un payload, o None si no hay texto."""
    from qdrant_client.models import SparseVector

    weights = document_vector(payload_text(payload or {}))
    if not weights:
        return None
    return SparseVector(indices=list(weights.keys()), values=list(weights.values()))
