"""Re-embed every movie in the catalog without title (prefers cinematic_description)."""
import asyncio
import logging
import os
import sys

sys.path.append(os.getcwd())

from qdrant_client.models import PointStruct
from sqlalchemy import select
from config import AsyncSessionLocal
from models.database import Movie
from services.embedding_service import embedding_text, get_model
from services.qdrant_service import QdrantService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logging.getLogger("sentence_transformers").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("reembed")
BATCH = 256


def _qdrant_payload(m: Movie, *, enriched: bool | None = None) -> dict:
    from models.external_schemas import qdrant_payload
    return qdrant_payload(m, enriched=enriched)


def _build_text(m: Movie) -> str | None:
    return embedding_text({
        "title": m.title, "overview": m.overview, "genres": m.genres, "keywords": m.keywords,
        "text_override": (m.cinematic_description or "").strip() or None,
    }, include_title=False) or None


async def reembed():
    model, qdrant = get_model(), QdrantService()
    try:
        async with AsyncSessionLocal() as db:
            movies = (await db.execute(select(Movie).order_by(Movie.id))).scalars().all()
        total, skipped, upserted, used_cinematic, used_fallback = len(movies), 0, 0, 0, 0
        logger.info(f"Re-embedding {total} movies (cinematic_description preferred, no title)")
        for i in range(0, total, BATCH):
            texts, chunk_movies = [], []
            for m in movies[i : i + BATCH]:
                if not (t := _build_text(m)):
                    skipped += 1
                    continue
                texts.append(t)
                chunk_movies.append(m)
                if m.cinematic_description and m.cinematic_description.strip():
                    used_cinematic += 1
                else:
                    used_fallback += 1
            if not texts:
                continue
            vectors = model.encode(texts, convert_to_numpy=True, show_progress_bar=False)
            points = [
                PointStruct(id=m.tmdb_id, vector=v.tolist(), payload=_qdrant_payload(m))
                for m, v in zip(chunk_movies, vectors) if m.tmdb_id is not None
            ]
            if points:
                await qdrant.upsert_batch(points)
                upserted += len(points)
            logger.info(f"  {min(i + BATCH, total)}/{total} (upserted={upserted}, skipped={skipped}, cin={used_cinematic}, fb={used_fallback})")
        logger.info(f"Done. Upserted={upserted}, skipped={skipped}, total={total}, cin={used_cinematic}, fb={used_fallback}")
    finally:
        await qdrant.aclose()


if __name__ == "__main__":
    asyncio.run(reembed())
