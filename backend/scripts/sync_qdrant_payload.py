"""Backfill Qdrant filter payload fields from PostgreSQL without touching vectors.

Usage:
    docker compose exec backend python scripts/sync_qdrant_payload.py [--dry-run] [--limit N] [--fill-missing]
"""
import argparse
import asyncio
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select

from config import AsyncSessionLocal
from models.database import Movie
from services.qdrant_service import QdrantService

BATCH = 500
_STAT_KEYS = (
    "countries", "spoken_languages", "mpaa_rating", "oscar_wins",
    "imdb_vote_count", "letterboxd_vote_count", "letterboxd_rating",
)


async def rellenar_claves_ausentes(qd: QdrantService, dry_run: bool, limit: int | None) -> int:
    """Fill missing canonical payload keys from PG without overwriting existing values."""
    from models.external_schemas import qdrant_payload

    puntos: dict[int, set] = {}
    off = None
    while True:
        pts, off = await qd.client.scroll(
            collection_name=qd.COLLECTION_NAME, limit=2000, offset=off, with_payload=True, with_vectors=False
        )
        for p in pts:
            puntos[p.id] = set((p.payload or {}).keys())
        if off is None:
            break

    async with AsyncSessionLocal() as db:
        movies = (await db.execute(select(Movie).where(Movie.tmdb_id.in_(list(puntos))).order_by(Movie.id))).scalars().all()

    faltantes, ausentes, sin_reparacion = Counter(), Counter(), Counter()
    puntos_con_ausencias = escritos = 0
    for m in movies:
        tiene = puntos.get(m.tmdb_id) or set()
        completo = qdrant_payload(m)
        ausente = {k: v for k, v in completo.items() if k not in tiene}
        if ausente:
            puntos_con_ausencias += 1
            for k, v in ausente.items():
                ausentes[k] += 1
                if v is None:
                    sin_reparacion[k] += 1
        hueco = {k: v for k, v in ausente.items() if v is not None}
        if not hueco:
            continue
        faltantes.update(hueco.keys())
        escritos += 1
        if not dry_run:
            await qd.client.set_payload(collection_name=qd.COLLECTION_NAME, payload=hueco, points=[m.tmdb_id], wait=True)
        if limit and escritos >= limit:
            break

    print(f"\n{'Would fill' if dry_run else 'Filled'} {escritos}/{len(puntos)} points; {puntos_con_ausencias} had missing keys.")
    for k, n in ausentes.most_common():
        unfixable = f" ({sin_reparacion[k]} null in PG)" if sin_reparacion.get(k) else ""
        print(f"  {k:24s} missing={n:>5} repairable={faltantes.get(k, 0):>5}{unfixable}")
    return 0


def payload_for(m: Movie) -> dict:
    """Filter-only subset so stale PG text never overwrites fresher enrichments."""
    data = {
        "countries": m.omdb_countries or [],
        "spoken_languages": m.omdb_languages or [],
        "mpaa_rating": m.mpaa_rating,
        "oscar_wins": m.oscar_wins or 0,
        "is_adult": bool(m.is_adult),
    }
    for k in ("imdb_vote_count", "letterboxd_rating", "letterboxd_vote_count"):
        if (val := getattr(m, k, None)) is not None:
            data[k] = val
    return data


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--fill-missing", action="store_true")
    args = ap.parse_args()

    qd = QdrantService()
    await qd.init_payload_indexes()
    if args.fill_missing:
        return await rellenar_claves_ausentes(qd, args.dry_run, args.limit)

    async with AsyncSessionLocal() as db:
        q = select(Movie).where(Movie.tmdb_id.is_not(None)).order_by(Movie.id)
        movies = (await db.execute(q.limit(args.limit) if args.limit else q)).scalars().all()

    stats = Counter()
    for i in range(0, len(movies), BATCH):
        for m in movies[i : i + BATCH]:
            p = payload_for(m)
            for k in _STAT_KEYS:
                if p.get(k):
                    stats[k] += 1
            if not args.dry_run:
                await qd.client.set_payload(collection_name=qd.COLLECTION_NAME, payload=p, points=[m.tmdb_id], wait=False)
        print(f"  {min(i + BATCH, len(movies)):>6}/{len(movies)}")

    print(f"\n{'Would write' if args.dry_run else 'Wrote'} {len(movies)} points")
    for k in _STAT_KEYS:
        print(f"  {k:22s} set={stats[k]:>6} ({100 * stats[k] / max(len(movies), 1):.1f}%)")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
