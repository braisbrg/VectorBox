"""Group sync: pure RRF fusion of per-member ranked lists (replaces centroid averaging)."""
from typing import Dict, Iterable, List, Optional, Sequence

LIST_WEIGHTS = {"knn": 1.0, "dir": 0.5, "keyw": 0.3, "wl": 0.3}
RRF_K = 60
QUALITY_WEIGHT = 1.5  # z(VBS) units
MIN_VBS = 40
MIN_RUNTIME = 40
MAX_PER_DIRECTOR = 2


def _rrf_from_ranked(ids: Sequence[int], weight: float, out: Dict[int, float]) -> None:
    """Accumulate reciprocal-rank contributions for one already-ranked list."""
    for rank, mid in enumerate(ids):
        out[mid] = out.get(mid, 0.0) + weight / (RRF_K + rank + 1)


def _zscore(values: Dict[int, float]) -> Dict[int, float]:
    if not values:
        return {}
    xs = list(values.values())
    mean = sum(xs) / len(xs)
    var = sum((x - mean) ** 2 for x in xs) / len(xs)
    sd = var ** 0.5 or 1.0
    return {k: (v - mean) / sd for k, v in values.items()}


def member_lists(
    neighbours: Dict[int, List[int]],
    loved: Iterable[int],
    directors: Optional[List[int]] = None,
    keywords: Optional[List[int]] = None,
    watchlist: Optional[Iterable[int]] = None,
) -> Dict[str, List[int]]:
    """Build per-member ranked lists (`knn`, optional `dir`, `keyw`, `wl`)."""
    votes: Dict[int, float] = {}
    for seed in loved:
        for rank, mid in enumerate(neighbours.get(seed, ())):
            # earlier neighbours weigh more; a film reached by many seeds wins
            votes[mid] = votes.get(mid, 0.0) + 1.0 / (rank + 1)
    knn = sorted(votes, key=lambda m: -votes[m])

    lists = {"knn": knn}
    if directors:
        lists["dir"] = list(directors)
    if keywords:
        lists["keyw"] = list(keywords)
    if watchlist:
        lists["wl"] = list(watchlist)
    return lists


def fuse(
    per_member: Sequence[Dict[str, List[int]]],
    quality: Dict[int, float],
    runtime: Dict[int, float],
    directors_of: Dict[int, List[str]],
    exclude: Optional[set] = None,
    limit: int = 50,
    member_weights: Optional[Sequence[float]] = None,
) -> List[int]:
    """Fuse every member's lists into one ranked list of tmdb_ids."""
    exclude = exclude or set()
    acc: Dict[int, float] = {}
    for idx, lists in enumerate(per_member):
        mw = member_weights[idx] if member_weights and idx < len(member_weights) else 1.0
        for name, ids in lists.items():
            weight = LIST_WEIGHTS.get(name)
            if weight:
                _rrf_from_ranked([i for i in ids if i not in exclude], weight * mw, acc)
    if not acc:
        return []

    zq_all = _zscore({m: min(max(quality.get(m, 0.0), 0.0), 100.0) for m in acc})
    ranked = _zscore(acc)
    scored = {m: ranked[m] + QUALITY_WEIGHT * zq_all[m] for m in acc}

    out: List[int] = []
    used: Dict[str, int] = {}
    for mid in sorted(scored, key=lambda m: -scored[m]):
        # runtime 0 means "unknown", not "short" (CLAUDE.md, gate block): only a known
        # runtime under the floor makes a short.
        if quality.get(mid, 0.0) < MIN_VBS or 0 < runtime.get(mid, 0.0) < MIN_RUNTIME:
            continue
        names = directors_of.get(mid) or ["?"]
        if any(used.get(d, 0) >= MAX_PER_DIRECTOR for d in names):
            continue
        out.append(mid)
        for d in names:
            used[d] = used.get(d, 0) + 1
        if len(out) >= limit:
            break
    return out
