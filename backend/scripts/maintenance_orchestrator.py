"""Maintenance Orchestrator — runs DB maintenance phases respecting API budgets.

Usage:
    docker compose exec backend python scripts/maintenance_orchestrator.py [--phases ...] [--omdb-budget 500] [--dry-run]
"""
import argparse
import asyncio
import json
import logging
import os
import sys
import time
from datetime import date, datetime, timedelta
from typing import List, Optional

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from config import AsyncSessionLocal
from models.database import ApiBudget, Movie
from scripts.check_embeddings import _re_enrich_movie, check_movie_embedding
from scripts.recalc_vbs_from_db import recalc as recalc_vbs_all
from scripts.reembed_catalog import _build_text as _embed_text, _qdrant_payload
from scripts.refresh_metadata import refresh_movie
from services.embedding_service import EmbeddingService
from services.llm_models import ENRICH_CHAIN as REENRICH_CHAIN, create_async_llm_client
from services.omdb_client import OMDbClient
from services.qdrant_service import QdrantService
from services.tmdb_client import TMDBClient

# force: check_embeddings, imported above, had already set the level to WARNING and the whole run was silent.
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", force=True)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("maintenance")

DEFAULT_OMDB_DAILY_LIMIT = 100_000
REFRESH_STALE_DAYS = 7
NO_OMDB_RETRY_DAYS = 30
REFRESH_DAILY_DAYS = 1
RECENT_RELEASE_DAYS = 90
PAUSE_AFTER_CONSECUTIVE_FAILURES = 25
OUTAGE_PAUSE_SECONDS = 60
MAX_OUTAGE_PAUSES = 10
STREAMING_COUNTRIES = ["es"]
STREAMING_PAGES_PER_TYPE = 1
DEFAULT_PHASES = "10,1,14,6,2,3,4,7,12,13,5,8,9,11"


class _Progress:
    """Throttled progress logger emitting at most once per `min_interval` seconds."""

    def __init__(self, label: str, total: int, min_interval: float = 10.0):
        self.label, self.total, self.min_interval = label, total, min_interval
        self.t0 = self._last = time.monotonic()

    def step(self, done: int) -> None:
        now = time.monotonic()
        if done < self.total and (now - self._last) < self.min_interval:
            return
        self._last = now
        elapsed = now - self.t0
        rate = done / elapsed if elapsed > 0 else 0.0
        eta_min = ((self.total - done) / rate / 60) if rate > 0 else 0.0
        pct = (100 * done / self.total) if self.total else 100.0
        logger.info(f"{self.label} {done}/{self.total} ({pct:.0f}%) · {rate:.1f}/s · ETA {eta_min:.1f}m")


def _build_groq_client():
    return create_async_llm_client(timeout=40.0)


async def _close_llm(client) -> None:
    if client is not None:
        try:
            await client.close()
        except Exception:
            pass


async def get_or_create_today_budget(db, override_limit: Optional[int] = None) -> ApiBudget:
    today = date.today()
    row = (await db.execute(select(ApiBudget).where(ApiBudget.date == today))).scalar_one_or_none()
    if row is None:
        row = ApiBudget(date=today, omdb_calls_used=0, omdb_calls_limit=override_limit or DEFAULT_OMDB_DAILY_LIMIT)
        db.add(row)
        await db.commit()
        await db.refresh(row)
    elif override_limit is not None and row.omdb_calls_limit != override_limit:
        row.omdb_calls_limit = override_limit
        await db.commit()
    return row


async def increment_omdb_used(db, n: int) -> None:
    stmt = (
        pg_insert(ApiBudget)
        .values(date=date.today(), omdb_calls_used=n, omdb_calls_limit=DEFAULT_OMDB_DAILY_LIMIT)
        .on_conflict_do_update(index_elements=["date"], set_={"omdb_calls_used": ApiBudget.omdb_calls_used + n})
    )
    await db.execute(stmt)
    await db.commit()


async def phase_refresh_metadata(omdb_budget: int, dry_run: bool) -> dict:
    """Refresh stale/missing OMDb metadata and VBS bounded by daily budget."""
    stats = {"queued": 0, "refreshed": 0, "skipped_budget": 0, "failed": 0, "omdb_used": 0}
    async with AsyncSessionLocal() as db:
        budget = await get_or_create_today_budget(db)
        budget_cap = min(omdb_budget, max(0, budget.omdb_calls_limit - budget.omdb_calls_used))
        logger.info(f"[Phase 1] OMDb budget: used={budget.omdb_calls_used}/{budget.omdb_calls_limit}, cap={budget_cap}")
        if budget_cap == 0:
            logger.warning("[Phase 1] OMDb budget exhausted, skipping.")
            return stats

        now = datetime.utcnow()
        daily_cutoff = now - timedelta(days=REFRESH_DAILY_DAYS)
        query = (
            select(Movie)
            .where(or_(
                Movie.last_metadata_refresh.is_(None),
                and_(Movie.imdb_vote_count.isnot(None), Movie.last_metadata_refresh < now - timedelta(days=REFRESH_STALE_DAYS)),
                and_(Movie.imdb_vote_count.is_(None), Movie.last_metadata_refresh < now - timedelta(days=NO_OMDB_RETRY_DAYS)),
                and_(Movie.is_upcoming.is_(True), Movie.last_metadata_refresh < daily_cutoff),
                and_(Movie.release_date_es.isnot(None), Movie.release_date_es >= date.today() - timedelta(days=RECENT_RELEASE_DAYS), Movie.last_metadata_refresh < daily_cutoff),
            ))
            .order_by(Movie.popularity.desc().nullslast())
            .limit(budget_cap)
        )
        movies = (await db.execute(query)).scalars().all()
        stats["queued"] = len(movies)
        if dry_run:
            for m in movies[:10]:
                logger.info(f"  DRY-RUN would refresh: {m.id} {m.title} ({m.year}) imdb_votes={m.imdb_vote_count}")
            return stats

        tmdb, omdb, prog = TMDBClient(), OMDbClient(), _Progress("[Phase 1]", len(movies))
        consecutive_failures = 0
        try:
            for i, movie in enumerate(movies, 1):
                if await refresh_movie(movie, tmdb, omdb):
                    stats["refreshed"] += 1
                    stats["omdb_used"] += bool(movie.imdb_id)
                    consecutive_failures = 0
                else:
                    stats["failed"] += 1
                    consecutive_failures += 1
                    if consecutive_failures % PAUSE_AFTER_CONSECUTIVE_FAILURES == 0:
                        if consecutive_failures > PAUSE_AFTER_CONSECUTIVE_FAILURES * MAX_OUTAGE_PAUSES:
                            stats["error"] = f"{consecutive_failures} consecutive failures, stopped after {i}/{len(movies)}"
                            logger.error(f"[Phase 1] {stats['error']}")
                            break
                        # A failed lookup returns at once: 40 seconds offline used to burn 25 films and end the phase.
                        logger.warning(f"[Phase 1] {consecutive_failures} consecutive failures — waiting {OUTAGE_PAUSE_SECONDS}s")
                        await db.commit()
                        await asyncio.sleep(OUTAGE_PAUSE_SECONDS)
                if stats["refreshed"] and stats["refreshed"] % 25 == 0:
                    await db.commit()
                prog.step(i)
            await db.commit()
            await increment_omdb_used(db, stats["omdb_used"])
        finally:
            await tmdb.aclose()
            await omdb.close()
    logger.info(f"[Phase 1] Done: {stats}")
    return stats


async def phase_embedding_audit(limit: int, dry_run: bool) -> dict:
    """Populate embedding_quality_score for movies where NULL (local CPU only)."""
    stats = {"queued": 0, "audited": 0, "low_quality": 0, "no_vector": 0, "remaining": 0}
    base_filter = [Movie.embedding_quality_score.is_(None), Movie.has_enriched_embedding.is_(True)]
    async with AsyncSessionLocal() as db:
        movies = (await db.execute(
            select(Movie).where(*base_filter).order_by(Movie.popularity.desc().nullslast()).limit(limit)
        )).scalars().all()
        stats["queued"] = len(movies)
        if dry_run or not movies:
            pending = (await db.execute(select(func.count(Movie.id)).where(*base_filter))).scalar_one()
            stats["remaining"] = max(0, pending - stats["queued"])
            return stats

        stats["unmeasurable"] = 0
        qdrant, embedding_service, prog = QdrantService(), EmbeddingService(), _Progress("[Phase 2]", len(movies))
        try:
            for i, movie in enumerate(movies, 1):
                prog.step(i)
                # Short overviews produce generic reference texts that loop Phase 3 forever.
                if not movie.overview or len(movie.overview.strip()) < 100:
                    movie.embedding_quality_score = 1.0
                    stats["unmeasurable"] += 1
                    continue
                quality = await check_movie_embedding(movie, qdrant, embedding_service)
                if quality is None:
                    stats["no_vector"] += 1
                    continue
                movie.embedding_quality_score = quality
                stats["low_quality"] += quality < 0.35
                stats["audited"] += 1
                if (stats["audited"] + stats["unmeasurable"]) % 50 == 0:
                    await db.commit()
            await db.commit()
        finally:
            await qdrant.aclose()
        stats["remaining"] = (await db.execute(select(func.count(Movie.id)).where(*base_filter))).scalar_one()
    logger.info(f"[Phase 2] Done: {stats}")
    return stats


async def _run_llm_phase(label: str, where_clauses: list, limit: int, dry_run: bool, worker) -> dict:
    """Shared session/client/progress scaffold for LLM enrichment & backfill phases."""
    from services.cinematic_enricher import DailyLimitExhausted, MIN_OVERVIEW_CHARS

    stats = {"queued": 0, "done": 0, "failed": 0, "stopped_early": False}
    async with AsyncSessionLocal() as db:
        movies = (await db.execute(
            select(Movie)
            .where(*where_clauses, func.length(func.trim(func.coalesce(Movie.overview, ""))) >= MIN_OVERVIEW_CHARS)
            .order_by(Movie.popularity.desc().nullslast())
            .limit(limit)
        )).scalars().all()
        stats["queued"] = len(movies)
        logger.info(f"[{label}] Queued {len(movies)} movies")
        if dry_run or not movies:
            return stats

        groq = _build_groq_client()
        has_gemini = bool(os.getenv("GEMINI_API_KEY", "").strip())
        if groq is None and not has_gemini:
            logger.warning(f"[{label}] No GROQ/GEMINI key — skipping")
            return stats

        qdrant, embedding_service, prog = QdrantService(), EmbeddingService(), _Progress(f"[{label}]", len(movies))
        try:
            for i, movie in enumerate(movies, 1):
                prog.step(i)
                try:
                    ok = await worker(movie, groq, qdrant, embedding_service, has_gemini)
                except DailyLimitExhausted:
                    logger.warning(f"[{label}] Daily limit hit. Stopping early.")
                    stats["stopped_early"] = True
                    break
                except Exception as e:
                    logger.warning(f"[{label}] Failed {movie.title}: {e}")
                    ok = False
                stats["done" if ok else "failed"] += 1
                if stats["done"] and stats["done"] % 25 == 0:
                    await db.commit()
            await db.commit()
        finally:
            await qdrant.aclose()
            await _close_llm(groq)
    return stats


async def phase_embedding_repair(limit: int, dry_run: bool) -> dict:
    """Re-enrich movies flagged as low quality or never LLM-enriched."""
    async def _repair(movie, groq, qdrant, embedding_service, has_gemini):
        ok = await _re_enrich_movie(movie, groq, qdrant, embedding_service, model_chain_override=None if has_gemini else REENRICH_CHAIN)
        if not ok:
            return False
        # Recompute quality score immediately so Phase 2/3 won't re-flag the repaired film.
        try:
            if not movie.overview or len(movie.overview.strip()) < 100:
                movie.embedding_quality_score = 1.0
            elif (new_score := await check_movie_embedding(movie, qdrant, embedding_service)) is not None:
                movie.embedding_quality_score = new_score
        except Exception as e:
            logger.warning(f"[Phase 3] quality recheck failed for {movie.title}: {e}")
        return True

    raw = await _run_llm_phase(
        "Phase 3", [or_(Movie.has_enriched_embedding.is_(False), Movie.embedding_quality_score < 0.35)], limit, dry_run, _repair
    )
    stats = {"queued": raw["queued"], "repaired": raw["done"], "failed": raw["failed"], "stopped_early": raw["stopped_early"]}
    logger.info(f"[Phase 3] Done: {stats}")
    return stats


async def phase_backfill_descriptions(limit: int, dry_run: bool) -> dict:
    """Fill cinematic_description for movies with an enriched embedding but no stored text."""
    from services.cinematic_enricher import generate_cinematic_description_for_movie

    async def _backfill(movie, groq, qdrant, embedding_service, _has_gemini):
        desc, model_used = await generate_cinematic_description_for_movie(movie, groq, prefer_gemini=True)
        if not desc or model_used is None or movie.tmdb_id is None:
            return False
        loop = asyncio.get_running_loop()
        vector = await loop.run_in_executor(
            None,
            lambda: embedding_service.generate_embedding(
                {"title": movie.title, "overview": movie.overview, "genres": movie.genres, "keywords": movie.keywords or []},
                text_override=desc,
            ),
        )
        if vector is None:
            return False
        movie.cinematic_description = desc
        movie.enriched_by_model = model_used
        await qdrant.upsert_movie_vector(movie_id=movie.tmdb_id, vector=vector.tolist(), metadata=_qdrant_payload(movie, enriched=True))
        movie.embedding_quality_score = None
        return True

    raw = await _run_llm_phase(
        "Phase 4", [Movie.has_enriched_embedding.is_(True), or_(Movie.cinematic_description.is_(None), Movie.cinematic_description == "")], limit, dry_run, _backfill
    )
    stats = {"queued": raw["queued"], "filled": raw["done"], "failed": raw["failed"], "stopped_early": raw["stopped_early"]}
    logger.info(f"[Phase 4] Done: {stats}")
    return stats


async def phase_reset_profiles(dry_run: bool) -> dict:
    """Re-cluster every user with ratings and purge orphan clusters."""
    stats = {"clusters_rebuilt": 0, "users_found": 0}
    if dry_run:
        return stats
    from models.database import User, UserCluster, UserRating
    from services.clustering_service import ClusteringService

    qdrant, groq = QdrantService(), _build_groq_client()
    clustering = ClusteringService(qdrant=qdrant)
    try:
        async with AsyncSessionLocal() as db:
            user_ids = (await db.execute(select(User.id).join(UserRating, User.id == UserRating.user_id).distinct())).scalars().all()
            stats["users_found"] = len(user_ids)
            if not user_ids:
                return stats
            wiped = (await db.execute(delete(UserCluster).where(UserCluster.user_id.notin_(user_ids)))).rowcount
            await db.commit()
            if wiped:
                logger.info(f"[Phase 5] removed {wiped} orphan cluster rows")
            prog = _Progress("[Phase 5]", len(user_ids))
            for i, uid in enumerate(user_ids, 1):
                try:
                    await clustering.create_user_clusters(uid, db, groq_client=groq)
                    stats["clusters_rebuilt"] += 1
                except Exception as e:
                    logger.warning(f"[Phase 5] Cluster rebuild failed for user {uid}: {e}")
                    await db.rollback()  # or every user after this one fails too
                prog.step(i)
    finally:
        await _close_llm(groq)
        await qdrant.aclose()
    logger.info(f"[Phase 5] Done: {stats}")
    return stats


async def phase_recalc_vbs(dry_run: bool) -> dict:
    """Recompute VBS from DB columns and sync Qdrant payloads via recalc_vbs_from_db."""
    return await recalc_vbs_all(dry_run=dry_run)


async def phase_vector_presence(dry_run: bool) -> dict:
    """Re-upsert embeddings for films present in Postgres but missing from Qdrant."""
    stats = {"db_total": 0, "qdrant_total": 0, "missing": 0, "upserted": 0, "skipped_no_text": 0, "failed": 0}
    qdrant = QdrantService()
    try:
        async with AsyncSessionLocal() as db:
            movies = (await db.execute(select(Movie).order_by(Movie.id))).scalars().all()
            stats["db_total"] = len(movies)
            qdrant_ids: set[int] = set()
            next_offset = None
            while True:
                points, next_offset = await qdrant.client.scroll(
                    collection_name=QdrantService.COLLECTION_NAME, limit=10_000, offset=next_offset,
                    with_payload=False, with_vectors=False,
                )
                qdrant_ids.update(p.id for p in points)
                if next_offset is None:
                    break
            stats["qdrant_total"] = len(qdrant_ids)
            missing = [m for m in movies if m.tmdb_id not in qdrant_ids]
            stats["missing"] = len(missing)
            if dry_run or not missing:
                return stats

            from services.embedding_service import get_model
            model = get_model()
            loop = asyncio.get_running_loop()
            for i in range(0, len(missing), 64):
                texts, ready = [], []
                for m in missing[i : i + 64]:
                    if t := _embed_text(m):
                        texts.append(t)
                        ready.append(m)
                    else:
                        stats["skipped_no_text"] += 1
                if not texts:
                    continue
                vectors = await loop.run_in_executor(None, lambda ts=texts: model.encode(ts, convert_to_numpy=True, show_progress_bar=False))
                for m, v in zip(ready, vectors):
                    try:
                        await qdrant.upsert_movie_vector(movie_id=m.tmdb_id, vector=v.tolist(), metadata=_qdrant_payload(m))
                        stats["upserted"] += 1
                    except Exception as e:
                        logger.warning(f"[Phase 7] Upsert failed for {m.title}: {e}")
                        stats["failed"] += 1
    finally:
        await qdrant.aclose()
    logger.info(f"[Phase 7] Done: {stats}")
    return stats


async def phase_popular_refresh(dry_run: bool, close_redis: bool = True) -> dict:
    """Refresh the 'Popular on Letterboxd' Redis cache (7d TTL)."""
    from services.cache_service import close_shared_redis, get_shared_redis
    from services.scraper_service import ScraperService
    from services.trending_service import POPULAR_IDS_KEY

    stats = {"slugs_resolved": 0, "with_rating": 0, "cached": False}
    if dry_run:
        return stats
    scraper = ScraperService()
    try:
        items = await scraper.scrape_popular_this_week_resolved()
        stats["slugs_resolved"] = len(items)
        stats["with_rating"] = sum(1 for it in items if it.get("letterboxd_rating") is not None)
        if not items:
            logger.warning("[Phase 8] 0 items scraped — keeping existing Redis cache")
            return stats
        r = get_shared_redis()
        try:
            await r.set(POPULAR_IDS_KEY, json.dumps(items), ex=7 * 24 * 60 * 60)
            stats["cached"] = True
        finally:
            if close_redis:
                await close_shared_redis()
    finally:
        await scraper.close()
    return stats


async def phase_neighbor_table(dry_run: bool) -> dict:
    """Rebuild the precomputed nearest-neighbour table read by group sync."""
    from services.cache_service import close_shared_redis, get_shared_redis

    stats = {"films": 0, "skipped_dry_run": dry_run}
    if dry_run:
        return stats
    from scripts.build_neighbor_table import main as build_neighbor_table
    if (rc := await build_neighbor_table()) != 0:
        logger.error("[Phase 9] neighbour table build failed (rc=%s)", rc)
        return {**stats, "error": rc}
    r = get_shared_redis()
    try:
        if meta := await r.get("knn:v1:meta"):
            stats.update(json.loads(meta))
    finally:
        await close_shared_redis()
    return stats


async def phase_seed_new(limit: int, dry_run: bool) -> dict:
    """Ingest recent and upcoming TMDB releases (bounded daily windows)."""
    from scripts.seed_db import DatabaseSeeder

    async with AsyncSessionLocal() as db:
        before = await db.scalar(select(func.count()).select_from(Movie))
    errors = []
    for strategy in ("upcoming", "recent"):
        try:
            await DatabaseSeeder(limit=limit, strategy=strategy, dry_run=dry_run).run()
        except Exception as e:
            logger.error(f"[Phase 10] strategy {strategy} failed: {e}")
            errors.append(f"{strategy}: {e}")
    async with AsyncSessionLocal() as db:
        after = await db.scalar(select(func.count()).select_from(Movie))
    stats = {"before": before, "after": after, "ingested": after - before}
    if errors:
        stats["error"] = "; ".join(errors)
    logger.info(f"[Phase 10] Done: {stats}")
    return stats


async def phase_streaming_changes(dry_run: bool) -> dict:
    """Sync streaming catalog additions/expirations (MovieOfTheNight 1k req/month cap)."""
    from models.database import StreamingChange
    from services.streaming_availability_client import SERVICE_TO_TMDB_PROVIDER, StreamingAvailabilityClient

    stats = {"paises": 0, "new": 0, "expiring": 0, "guardados": 0, "peticiones": 0, "errores": 0, "cuota_usada": None, "cuota_total": None}
    cliente = StreamingAvailabilityClient()
    if not cliente.enabled:
        logger.warning("[Phase 11] MOVIEOFTHENIGHT_API_KEY missing — skipped")
        await cliente.aclose()
        return stats
    try:
        for pais in STREAMING_COUNTRIES:
            stats["paises"] += 1
            for tipo in ("new", "expiring"):
                if dry_run:
                    continue
                cambios = []
                for servicio in SERVICE_TO_TMDB_PROVIDER:
                    cambios += await cliente.fetch_changes(pais, tipo, [servicio], max_pages=STREAMING_PAGES_PER_TYPE)
                stats[tipo] += len(cambios)
                if not cambios:
                    continue
                async with AsyncSessionLocal() as db:
                    for c in cambios:
                        if not c.get("service"):
                            continue
                        now = datetime.utcnow()
                        stmt = pg_insert(StreamingChange).values(
                            tmdb_id=c["tmdb_id"], country_code=pais, service=c["service"],
                            change_type=c["change_type"], option_type=c["option_type"],
                            effective_at=c["effective_at"], link=c["link"], fetched_at=now,
                        ).on_conflict_do_update(
                            index_elements=["tmdb_id", "country_code", "service", "change_type"],
                            set_={"option_type": c["option_type"], "effective_at": c["effective_at"], "link": c["link"], "fetched_at": now},
                        )
                        await db.execute(stmt)
                        stats["guardados"] += 1
                    await db.commit()
        stats.update(peticiones=cliente.requests_made, errores=cliente.errors, cuota_usada=cliente.quota_used, cuota_total=cliente.quota_granted)
        if stats["errores"]:
            logger.error(f"[Phase 11] {stats['errores']} request(s) failed — results incomplete")
    finally:
        await cliente.aclose()
    logger.info(f"[Phase 11] Done: {stats}")
    return stats


async def phase_integrity(dry_run: bool) -> dict:
    from scripts.check_integrity import run as integrity_run
    summary = await integrity_run(sample=500, vectors=True, repair=not dry_run)
    if not summary["ok"]:
        logger.warning(f"[Phase 12] integrity problems remain: {summary}")
    return summary


async def phase_mood_axes(dry_run: bool) -> dict:
    from scripts.compute_mood_axes import main as compute_mood_axes
    await compute_mood_axes(dry_run)
    return {"ran": True, "dry_run": dry_run}


async def phase_mdblist_sync(limit: int, dry_run: bool) -> dict:
    if not os.getenv("MDBLIST_API_KEY"):
        logger.warning("[Phase 14] MDBLIST_API_KEY not set — skipping Letterboxd sync")
        return {"skipped": "missing_api_key"}
    from scripts.sync_mdblist_ratings import run_sync
    return await run_sync(limit=limit, batch_size=100, dry_run=dry_run, only_recommendable=False)


PHASE_FNS = {
    1: ("refresh_metadata", phase_refresh_metadata),
    2: ("embedding_audit", phase_embedding_audit),
    3: ("embedding_repair", phase_embedding_repair),
    4: ("backfill_descriptions", phase_backfill_descriptions),
    5: ("reset_profiles", phase_reset_profiles),
    6: ("recalc_vbs", phase_recalc_vbs),
    7: ("vector_presence_check", phase_vector_presence),
    8: ("popular_refresh", phase_popular_refresh),
    9: ("neighbor_table", phase_neighbor_table),
    10: ("seed_new", phase_seed_new),
    11: ("streaming_changes", phase_streaming_changes),
    12: ("integrity", phase_integrity),
    13: ("mood_axes", phase_mood_axes),
    14: ("mdblist_sync", phase_mdblist_sync),
}


async def run(
    phases: List[int], omdb_budget: int, embed_limit: int, audit_limit: int,
    seed_limit: int, dry_run: bool, mdblist_limit: int = 2000,
) -> List[str]:
    """Run the phases in order; return the names of those that failed."""
    arg_map = {
        1: {"omdb_budget": omdb_budget},
        2: {"limit": audit_limit},
        3: {"limit": embed_limit},
        4: {"limit": embed_limit},
        10: {"limit": seed_limit},
        14: {"limit": mdblist_limit},
    }
    started = datetime.utcnow()
    logger.info(f"=== Maintenance started {started.isoformat()}Z | phases={phases} dry_run={dry_run} ===")
    summary = {}
    for ph in phases:
        name, fn = PHASE_FNS[ph]
        logger.info(f"--- Phase {ph}: {name} ---")
        try:
            summary[name] = await fn(**arg_map.get(ph, {}), dry_run=dry_run)
        except Exception as e:
            logger.error(f"Phase {ph} ({name}) crashed: {e}")
            summary[name] = {"error": str(e)}
    logger.info(f"=== Done in {(datetime.utcnow() - started).total_seconds():.0f}s ===")
    for name, stats in summary.items():
        logger.info(f"  {name}: {stats}")
    failed = [name for name, stats in summary.items() if stats.get("error")]
    if failed:
        logger.error(f"=== {len(failed)} phase(s) failed: {', '.join(failed)} ===")
    return failed


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--phases", type=str, default=DEFAULT_PHASES)
    parser.add_argument("--omdb-budget", type=int, default=DEFAULT_OMDB_DAILY_LIMIT)
    parser.add_argument("--embed-limit", type=int, default=500)
    parser.add_argument("--audit-limit", type=int, default=20000)
    parser.add_argument("--seed-limit", type=int, default=200)
    parser.add_argument("--mdblist-limit", type=int, default=2000)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    phases = [int(p.strip()) for p in args.phases.split(",") if p.strip()]
    if invalid := [p for p in phases if p not in PHASE_FNS]:
        parser.error(f"Invalid phase numbers: {invalid}. Valid: {sorted(PHASE_FNS)}")
    failed = asyncio.run(run(phases, args.omdb_budget, args.embed_limit, args.audit_limit, args.seed_limit, args.dry_run, mdblist_limit=args.mdblist_limit))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
