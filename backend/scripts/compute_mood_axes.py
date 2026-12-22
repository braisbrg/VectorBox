"""Project Qdrant catalogue vectors onto mood axes and write percentiles to PG + Qdrant."""
import argparse
import asyncio
import logging
import os
import sys

sys.path.append(os.getcwd())

import numpy as np
from qdrant_client import models as qmodels
from sqlalchemy import bindparam, select, update

from config import AsyncSessionLocal
from models.database import Movie
from services.mood_axes import AXES, ANCHOR_GROUPS, CENTERING_ALPHA, axis_directions, center, to_percentile
from services.qdrant_service import QdrantService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("compute_mood_axes")
BATCH = 500


async def load_catalogue(q: QdrantService):
    ids, vecs, offset = [], [], None
    while True:
        points, offset = await q.client.scroll(
            collection_name=q.COLLECTION_NAME, limit=2000, offset=offset, with_vectors=True, with_payload=False
        )
        for p in points:
            if (dense := QdrantService._dense_of(p.vector)) is not None:
                ids.append(p.id)
                vecs.append(dense)
        if offset is None:
            break
    return ids, np.asarray(vecs, dtype=np.float32)


async def main(dry_run: bool):
    q = QdrantService()
    try:
        ids, X = await load_catalogue(q)
        logger.info("vectores leidos: %s", X.shape)
        Xc = center(X, CENTERING_ALPHA)
        idx = {tmdb_id: i for i, tmdb_id in enumerate(ids)}

        async with AsyncSessionLocal() as db:
            # Anchors go by title, and titles repeat: without an order, 'Solaris' was the 2002 remake.
            rows = (await db.execute(
                select(Movie.tmdb_id, Movie.title).order_by(Movie.vote_count.desc().nullslast(), Movie.id)
            )).all()
        by_title = {}
        for tmdb_id, title in rows:
            by_title.setdefault((title or "").lower(), tmdb_id)

        group_vectors, missing = {}, {}
        for group, titles in ANCHOR_GROUPS.items():
            found = [Xc[idx[by_title[t.lower()]]] for t in titles if by_title.get(t.lower()) in idx]
            if absent := [t for t in titles if by_title.get(t.lower()) not in idx]:
                missing[group] = absent
            if len(found) >= 4:
                group_vectors[group] = np.mean(found, axis=0)
            else:
                logger.error("grupo %r con solo %s anclas: se descarta", group, len(found))
        for group, absent in missing.items():
            logger.warning("anclas no encontradas en %r: %s", group, absent)

        directions = axis_directions(group_vectors)
        if len(directions) != len(AXES):
            logger.error("solo se pudieron construir %s de %s ejes: %s", len(directions), len(AXES), list(directions))
            if not directions:
                return

        raw = {a: Xc @ d for a, d in directions.items()}
        scores = {a: to_percentile(v) for a, v in raw.items()}
        names = list(scores)
        logger.info("correlacion entre ejes (crudos):")
        for a in names:
            logger.info("   %-12s %s", a, "  ".join(f"{b}={np.corrcoef(raw[a], raw[b])[0,1]:+.2f}" for b in names))

        if dry_run:
            logger.info("DRY RUN — no se escribe nada")
            for axis in names:
                top = np.argsort(scores[axis])[::-1][:5]
                logger.info("%s -> alto: %s", axis, ", ".join(str(ids[i]) for i in top))
            return

        # Use Core table so SQLAlchemy 2.0 executemany matches by tmdb_id instead of requiring PK id.
        movies = Movie.__table__
        stmt = (
            update(movies)
            .where(movies.c.tmdb_id == bindparam("b_tmdb"))
            .values(**{f"mood_{a}": bindparam(f"b_{a}") for a in names})
        )
        async with AsyncSessionLocal() as db:
            for start in range(0, len(ids), BATCH):
                end = min(start + BATCH, len(ids))
                params = [{"b_tmdb": ids[i], **{f"b_{a}": float(scores[a][i]) for a in names}} for i in range(start, end)]
                await db.execute(stmt, params)
                await db.commit()
                logger.info("postgres: %s/%s", end, len(ids))

        for start in range(0, len(ids), BATCH):
            end = min(start + BATCH, len(ids))
            ops = [
                qmodels.SetPayloadOperation(set_payload=qmodels.SetPayload(
                    payload={f"mood_{a}": float(scores[a][i]) for a in names}, points=[ids[i]]
                ))
                for i in range(start, end)
            ]
            await q.client.batch_update_points(collection_name=q.COLLECTION_NAME, update_operations=ops)
            logger.info("qdrant: %s/%s", end, len(ids))

        logger.info("listo: %s peliculas, ejes %s", len(ids), names)
    finally:
        await q.aclose()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="calcula y comprueba, no escribe")
    asyncio.run(main(ap.parse_args().dry_run))
