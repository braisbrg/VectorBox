"""Deterministic search relevance benchmark against the golden set (nDCG@10, Recall@20, MRR@5)."""
import argparse
import asyncio
import json
import logging
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import AsyncSessionLocal
from routers.search import SearchRequest, _pick_reference_movie, _run_natural_search
from services import lexical_channel
from services.embedding_service import EmbeddingService
from services.nlp_search import MovieSearchIntent
from services.qdrant_service import QdrantService
from services.tmdb_client import TMDBClient
from tests.fixtures.search_relevance import ENTITY_QUERIES, GRADES, QUERIES

logging.getLogger().setLevel(logging.ERROR)


def dcg(grades: list[int]) -> float:
    return sum((2 ** g - 1) / math.log2(i + 2) for i, g in enumerate(grades))


def ndcg_at(grades_in_order: list[int], ideal: list[int], k: int) -> float:
    best = dcg(sorted(ideal, reverse=True)[:k])
    return dcg(grades_in_order[:k]) / best if best else 0.0


async def eval_descriptive(tmdb, qdrant, emb, verbose):
    rows = []
    for label, kwargs in QUERIES.items():
        graded = GRADES[label]
        intent = MovieSearchIntent(reasoning="eval", **kwargs)
        async with AsyncSessionLocal() as db:
            resp = await _run_natural_search(
                SearchRequest(query=label, forced_intent=intent),
                None, db, tmdb, qdrant, emb,
            )
        # Exclude safety-net items marked outside_filters from ranking quality metrics.
        results = [m for m in (resp.results or []) if not m.get("outside_filters")]
        ids = [m["movie_id"] for m in results]
        got = [graded.get(i, 0) for i in ids]
        ideal = list(graded.values())
        relevant = {i for i, g in graded.items() if g >= 1}
        recall = len(relevant & set(ids[:20])) / len(relevant) if relevant else 0.0
        rows.append({
            "query": label, "n": len(ids),
            "ndcg@10": ndcg_at(got, ideal, 10), "recall@20": recall,
            "irrelevantes@10": sum(1 for g in got[:10] if g == 0),
        })
        if verbose:
            print(f"\n  {label}")
            for m, g in zip(results[:10], got[:10]):
                print(f"     [{g}] {m['title'][:44]} ({m.get('year')})")
    return rows


async def eval_entity():
    rows = []
    for needle, expected, why in ENTITY_QUERIES:
        async with AsyncSessionLocal() as db:
            # Una sola pasada por el mismo camino que usa la búsqueda por título.
            movie = await _pick_reference_movie(db, needle, substring=True)
        rank = 1 if (movie and movie.tmdb_id in expected) else 0
        rows.append({
            "query": needle, "rr": float(rank),
            "got": movie.title if movie else None, "why": why,
        })
    return rows


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--lexical", choices=["on", "off"],
                    help="fuerza el canal léxico (por defecto, lo que traiga el módulo)")
    ap.add_argument("--verbose", action="store_true", help="lista el top-10 con su nota")
    ap.add_argument("--json", action="store_true", help="salida cruda, para comparar pasadas")
    args = ap.parse_args()

    if args.lexical:
        lexical_channel.ENABLED = args.lexical == "on"

    tmdb, qdrant, emb = TMDBClient(), QdrantService(), EmbeddingService()
    desc = await eval_descriptive(tmdb, qdrant, emb, args.verbose)
    ent = await eval_entity()

    if args.json:
        print(json.dumps({"descriptive": desc, "entity": ent}, indent=1, sort_keys=True))
        return 0

    print(f"\n  canal léxico: {'ON' if lexical_channel.ENABLED else 'OFF'}")
    print(f"\n  {'consulta':<22} {'n':>3} {'nDCG@10':>8} {'Recall@20':>10} {'irrel@10':>9}")
    for r in desc:
        print(f"  {r['query']:<22} {r['n']:>3} {r['ndcg@10']:>8.3f} "
              f"{r['recall@20']:>10.3f} {r['irrelevantes@10']:>9}")
    n = len(desc)
    print(f"  {'':<22} {'':>3} {'-' * 8:>8} {'-' * 10:>10}")
    print(f"  {'MEDIA':<22} {'':>3} {sum(r['ndcg@10'] for r in desc) / n:>8.3f} "
          f"{sum(r['recall@20'] for r in desc) / n:>10.3f} "
          f"{sum(r['irrelevantes@10'] for r in desc):>9}")

    print(f"\n  {'entidad':<24} {'ok':>4}  {'devuelve'}")
    for r in ent:
        print(f"  {r['query']:<24} {'si' if r['rr'] else 'NO':>4}  {r['got']}")
    print(f"\n  MRR@5 entidad: {sum(r['rr'] for r in ent) / len(ent):.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
