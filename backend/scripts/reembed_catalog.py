"""Re-embed every movie in the catalog without title.

Drops title from the encoded text to eliminate token-overlap leakage that
makes BYW/Magic Box pull off-theme neighbours (Howl's → The Howling, Faster
Faster → Fast X). Uses whatever model + dim `EmbeddingService` currently
declares (today `google/embeddinggemma-300m`, 768-dim) — the collection
must already exist with the matching dim.

When `cinematic_description` is present (Groq-enriched, ~99% of catalog), it
is used as the embedding text directly — captures deeper themes than the raw
TMDB overview (e.g. La Chimera's "dreamlike melancholic exploration of
identity and morality" vs. TMDB's plot summary about treasure hunting).

Usage:
    docker compose exec backend python scripts/reembed_catalog.py
"""
import asyncio
import logging
import os
import sys

sys.path.append(os.getcwd())

import numpy as np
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
    """Kept as the name four scripts already import; the payload itself is built
    in models.external_schemas so every writer shares one definition."""
    from models.external_schemas import qdrant_payload
    return qdrant_payload(m, enriched=enriched)


def _build_text(m: Movie) -> str | None:
    """Pick and normalize the canonical embedding text (cinematic_description preferred)."""
    text = embedding_text(
        {
            "title": m.title,
            "overview": m.overview,
            "genres": m.genres,
            "keywords": m.keywords,
            "text_override": (m.cinematic_description or "").strip() or None,
        },
        include_title=False,
    )
    return text or None


async def reembed():
    model = get_model()
    qdrant = QdrantService()

    async with AsyncSessionLocal() as db:
        movies = (await db.execute(select(Movie).order_by(Movie.id))).scalars().all()
        total = len(movies)
        logger.info(f"Re-embedding {total} movies (cinematic_description preferred, no title)")

        skipped = 0
        upserted = 0
        used_cinematic = 0
        used_fallback = 0

        for i in range(0, total, BATCH):
            chunk = movies[i : i + BATCH]
            texts = []
            chunk_movies = []
            for m in chunk:
                t = _build_text(m)
                if not t:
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
                for m, v in zip(chunk_movies, vectors)
                if m.tmdb_id is not None
            ]
            if points:
                await qdrant.upsert_batch(points)
                upserted += len(points)

            logger.info(
                f"  {min(i + BATCH, total)}/{total} processed "
                f"(upserted={upserted}, skipped={skipped}, "
                f"cinematic={used_cinematic}, fallback={used_fallback})"
            )

    logger.info("=" * 60)
    logger.info(
        f"Done. Upserted={upserted}, skipped={skipped} (no text), total={total}, "
        f"cinematic_description used={used_cinematic}, fallback used={used_fallback}"
    )


if __name__ == "__main__":
    asyncio.run(reembed())
