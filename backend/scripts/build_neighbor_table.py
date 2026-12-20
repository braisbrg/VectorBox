"""Precompute centered top-20 Qdrant neighbours into Redis (`knn:v1:*`) for group sync."""
import asyncio
import json
import logging
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.qdrant_service import QdrantService  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)
TOP_K, CENTER_ALPHA, BLOCK = 20, 0.5, 2000
KEY, META_KEY = "knn:v1:{}", "knn:v1:meta"


async def main() -> int:
    started = time.perf_counter()
    qdrant = QdrantService()
    try:
        points, _ = await qdrant.client.scroll(
            collection_name=qdrant.COLLECTION_NAME, limit=100_000, with_payload=False, with_vectors=True
        )
    finally:
        await qdrant.aclose()
    usable = [(int(p.id), d) for p in points if (d := QdrantService._dense_of(p.vector)) is not None]
    if not usable:
        logger.error("No vectors in %s — nothing to build", qdrant.COLLECTION_NAME)
        return 1
    ids = np.array([pid for pid, _ in usable])
    vectors = np.array([d for _, d in usable], dtype=np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    logger.info("Loaded %d vectors (%d skipped) in %.1fs", len(vectors), len(points) - len(usable), time.perf_counter() - started)

    centroid = vectors.mean(axis=0)
    centroid /= np.linalg.norm(centroid)
    centred = vectors - CENTER_ALPHA * np.outer(vectors @ centroid, centroid)
    centred /= np.linalg.norm(centred, axis=1, keepdims=True)

    t_knn, total = time.perf_counter(), len(centred)
    neighbours = np.empty((total, TOP_K), dtype=np.int32)
    for start in range(0, total, BLOCK):
        sims = centred[start:start + BLOCK] @ centred.T
        for row in range(sims.shape[0]):
            sims[row, start + row] = -9.0
        part = np.argpartition(-sims, TOP_K, axis=1)[:, :TOP_K]
        rows = np.arange(sims.shape[0])[:, None]
        neighbours[start:start + BLOCK] = part[rows, np.argsort(-sims[rows, part], axis=1)]
    logger.info("kNN top-%d for %d films in %.1fs", TOP_K, total, time.perf_counter() - t_knn)

    import redis.asyncio as aioredis
    redis = aioredis.from_url(os.getenv("REDIS_URL", "redis://redis:6379"), decode_responses=True)
    try:
        t_write, pipe = time.perf_counter(), redis.pipeline()
        for i in range(total):
            pipe.set(KEY.format(int(ids[i])), json.dumps([int(ids[j]) for j in neighbours[i]]))
            if i % 5000 == 4999:
                await pipe.execute()
                pipe = redis.pipeline()
        await pipe.execute()
        await redis.set(META_KEY, json.dumps({
            "films": total, "top_k": TOP_K, "alpha": CENTER_ALPHA,
            "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }))
        logger.info("Wrote %d neighbour lists in %.1fs (total %.1fs)", total, time.perf_counter() - t_write, time.perf_counter() - started)
    finally:
        await redis.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
