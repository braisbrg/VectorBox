"""
Maintenance Orchestrator — runs DB maintenance phases respecting OMDb/Groq budgets.

Phases (default order):
  10. seed_new             — ingest recent/upcoming TMDB releases (~15/day each)
   1. refresh_metadata     — OMDb refetch + VBS recalc (stale/unfetched, OMDb budget)
   2. embedding_audit      — compute embedding_quality_score locally
   3. embedding_repair     — re-enrich low-quality / unenriched films (Groq)
   4. backfill_descriptions— fill cinematic_description on enriched films (Groq)
  12. integrity            — repair Qdrant payload & missing/stale vectors locally
  13. mood_axes            — project vectors onto mood axes (PG + Qdrant)
   5. reset_profiles       — rebuild user K-Means clusters
   6. recalc_vbs           — recompute VBS across all films from DB columns
   7. vector_presence_check— backfill missing Qdrant vectors locally
   8. popular_refresh      — refresh Letterboxd Popular Redis cache
  11. streaming_changes    — sync provider catalog changes (capped monthly budget)
   9. neighbor_table       — precompute nearest-neighbor table for group fusion

Usage:
    docker compose exec backend python scripts/maintenance_orchestrator.py [--phases ...] [--omdb-budget 500] [--dry-run]
"""
import argparse
import asyncio
import logging
import os
import sys
import time
from datetime import date, datetime, timedelta
from typing import List, Optional

current_dir = os.path.dirname(os.path.abspath(__file__))
backend_dir = os.path.dirname(current_dir)
sys.path.append(backend_dir)

from sqlalchemy import select, func, or_, and_
from sqlalchemy.dialects.postgresql import insert as pg_insert

from config import AsyncSessionLocal
from models.database import Movie, ApiBudget
from services.tmdb_client import TMDBClient
from services.omdb_client import OMDbClient
from services.qdrant_service import QdrantService
from services.embedding_service import EmbeddingService

# Reuse existing single-movie helpers
from scripts.refresh_metadata import refresh_movie, mark_released_upcoming
from scripts.check_embeddings import check_movie_embedding, _re_enrich_movie
from scripts.reembed_catalog import _build_text as _embed_text, _qdrant_payload

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("maintenance")


class _Progress:
    """Throttled progress logger for the long per-item phase loops.

    Emits one timestamped line at most every `min_interval` seconds (plus a
    guaranteed final line at completion), so you can see a phase is alive
    without spamming the log. Time-based rather than every-N-items so it
    auto-adapts to both fast (recalc_vbs, thousands/s) and slow (Groq, ~1/s)
    phases. Non-TTY friendly: plain INFO lines, no carriage-return bars.
    """

    def __init__(self, label: str, total: int, min_interval: float = 10.0):
        self.label = label
        self.total = total
        self.min_interval = min_interval
        self.t0 = time.monotonic()
        self._last = self.t0

    def step(self, done: int) -> None:
        now = time.monotonic()
        if done < self.total and (now - self._last) < self.min_interval:
            return
        self._last = now
        elapsed = now - self.t0
        rate = done / elapsed if elapsed > 0 else 0.0
        eta_min = ((self.total - done) / rate / 60) if rate > 0 else 0.0
        pct = (100 * done / self.total) if self.total else 100.0
        logger.info(
            f"{self.label} {done}/{self.total} ({pct:.0f}%) · {rate:.1f}/s · ETA {eta_min:.1f}m"
        )


# ---------------------------------------------------------------------------
# OMDb budget helpers (api_budget table)
# ---------------------------------------------------------------------------

DEFAULT_OMDB_DAILY_LIMIT = 100_000  # OMDb Patron tier (paid, $1/mo). Free tier was 1000.


async def get_or_create_today_budget(db, override_limit: Optional[int] = None) -> ApiBudget:
    today = date.today()
    row = (await db.execute(select(ApiBudget).where(ApiBudget.date == today))).scalar_one_or_none()
    if row is None:
        row = ApiBudget(
            date=today,
            omdb_calls_used=0,
            omdb_calls_limit=override_limit or DEFAULT_OMDB_DAILY_LIMIT,
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
    elif override_limit is not None and row.omdb_calls_limit != override_limit:
        row.omdb_calls_limit = override_limit
        await db.commit()
    return row


async def increment_omdb_used(db, n: int) -> None:
    today = date.today()
    stmt = (
        pg_insert(ApiBudget)
        .values(date=today, omdb_calls_used=n, omdb_calls_limit=DEFAULT_OMDB_DAILY_LIMIT)
        .on_conflict_do_update(
            index_elements=["date"],
            set_={"omdb_calls_used": ApiBudget.omdb_calls_used + n},
        )
    )
    await db.execute(stmt)
    await db.commit()


# ---------------------------------------------------------------------------
# Phase 1 — refresh_metadata
# ---------------------------------------------------------------------------

REFRESH_STALE_DAYS = 7   # OMDb Patron tier (100k/day) makes weekly sweeps cheap.
NO_OMDB_RETRY_DAYS = 30  # Aligns with OMDb negative-cache TTL.
REFRESH_DAILY_DAYS = 1   # cadencia de lo que cambia a diario (upcoming + recién estrenadas)
RECENT_RELEASE_DAYS = 90 # cuánto dura el estatus de «recién estrenada»
STOP_AFTER_CONSECUTIVE_FAILURES = 25


async def phase_refresh_metadata(omdb_budget: int, dry_run: bool) -> dict:
    """Refresh stale/missing OMDb metadata and VBS, bounded by daily OMDb budget."""
    stats = {"queued": 0, "refreshed": 0, "skipped_budget": 0, "failed": 0, "omdb_used": 0}

    async with AsyncSessionLocal() as db:
        budget = await get_or_create_today_budget(db)
        remaining = max(0, budget.omdb_calls_limit - budget.omdb_calls_used)
        budget_cap = min(omdb_budget, remaining)
        logger.info(f"[Phase 1] OMDb budget today: used={budget.omdb_calls_used}/{budget.omdb_calls_limit}, remaining={remaining}, will use up to {budget_cap}")

        if budget_cap == 0:
            logger.warning("[Phase 1] OMDb budget exhausted for today, skipping.")
            return stats

        stale_cutoff = datetime.utcnow() - timedelta(days=REFRESH_STALE_DAYS)
        no_omdb_cutoff = datetime.utcnow() - timedelta(days=NO_OMDB_RETRY_DAYS)
        daily_cutoff = datetime.utcnow() - timedelta(days=REFRESH_DAILY_DAYS)
        recent_release_cutoff = date.today() - timedelta(days=RECENT_RELEASE_DAYS)
        query = (
            select(Movie)
            .where(Movie.imdb_id.isnot(None))
            .where(
                or_(
                    Movie.last_metadata_refresh.is_(None),
                    and_(Movie.imdb_vote_count.isnot(None), Movie.last_metadata_refresh < stale_cutoff),
                    # OMDb holes: retry on 30d negative-cache cadence.
                    and_(Movie.imdb_vote_count.is_(None), Movie.last_metadata_refresh < no_omdb_cutoff),
                    # Daily cadence for upcoming & recent ES theatrical releases whose votes/flags move fast.
                    and_(Movie.is_upcoming.is_(True), Movie.last_metadata_refresh < daily_cutoff),
                    and_(
                        Movie.release_date_es.isnot(None),
                        Movie.release_date_es >= recent_release_cutoff,
                        Movie.last_metadata_refresh < daily_cutoff,
                    ),
                )
            )
            .order_by(
                # Prioritize: missing imdb_vote_count first, then most-recently-watched
                # Movie.imdb_vote_count.is_(None).desc(),  # SQLAlchemy can't sort on .is_()
                Movie.popularity.desc().nullslast(),
            )
            .limit(budget_cap)
        )
        movies = (await db.execute(query)).scalars().all()
        stats["queued"] = len(movies)
        logger.info(f"[Phase 1] Queued {len(movies)} movies for refresh")

        if dry_run:
            for m in movies[:10]:
                logger.info(f"  DRY-RUN would refresh: {m.id} {m.title} ({m.year})  imdb_votes={m.imdb_vote_count}")
            if len(movies) > 10:
                logger.info(f"  ... +{len(movies)-10} more")
            return stats

        tmdb = TMDBClient()
        omdb = OMDbClient()
        prog = _Progress("[Phase 1]", len(movies))
        consecutive_failures = 0
        try:
            for i, movie in enumerate(movies, 1):
                ok = await refresh_movie(movie, tmdb, omdb)
                if ok:
                    stats["refreshed"] += 1
                    # Only a success reached OMDb: refresh_movie returns early
                    # when TMDB fails, before the OMDb call. Still an upper
                    # bound — a hit with no imdb_id skips OMDb too — but erring
                    # high protects the budget, unlike counting every failure.
                    stats["omdb_used"] += 1
                    consecutive_failures = 0
                else:
                    stats["failed"] += 1
                    consecutive_failures += 1
                    if consecutive_failures >= STOP_AFTER_CONSECUTIVE_FAILURES:
                        logger.error(
                            f"[Phase 1] {consecutive_failures} consecutive failures — "
                            f"upstream looks down (check container DNS). Stopping after "
                            f"{i}/{len(movies)} instead of churning the rest."
                        )
                        break

                # Persist progress every 25 movies (resilient to interruption)
                if stats["refreshed"] % 25 == 0 and stats["refreshed"] > 0:
                    await db.commit()
                prog.step(i)

            await db.commit()
            await increment_omdb_used(db, stats["omdb_used"])
        finally:
            await tmdb.aclose()
            await omdb.close()

    logger.info(f"[Phase 1] Done: refreshed={stats['refreshed']}, failed={stats['failed']}, omdb_used={stats['omdb_used']}")
    return stats


# ---------------------------------------------------------------------------
# Phase 2 — embedding_audit (no external API)
# ---------------------------------------------------------------------------

async def phase_embedding_audit(limit: int, dry_run: bool) -> dict:
    """Populate embedding_quality_score for movies that have NULL.

    No external API — only local embeddinggemma inference (~15ms/film). The
    `limit` arg is the `--audit-limit` from the orchestrator (default 20000,
    well above current catalog size) and is intentionally NOT tied to
    `--embed-limit` (which gates Groq-budget-bound phases 3/4). A full
    catalog sweep at 10k films takes ~3 min.
    """
    stats = {"queued": 0, "audited": 0, "low_quality": 0, "no_vector": 0, "remaining": 0}

    async with AsyncSessionLocal() as db:
        base_filter = [
            Movie.embedding_quality_score.is_(None),
            Movie.has_enriched_embedding.is_(True),
        ]
        query = (
            select(Movie)
            .where(*base_filter)
            .order_by(Movie.popularity.desc().nullslast())
            .limit(limit)
        )
        movies = (await db.execute(query)).scalars().all()
        stats["queued"] = len(movies)
        logger.info(f"[Phase 2] Queued {len(movies)} movies for embedding audit (limit={limit})")

        if dry_run or not movies:
            # Report how many would still be pending even without processing,
            # so a dry-run on a freshly-seeded catalog is informative.
            total_pending = (await db.execute(
                select(func.count(Movie.id)).where(*base_filter)
            )).scalar_one()
            stats["remaining"] = max(0, total_pending - stats["queued"])
            if dry_run:
                logger.info(f"[Phase 2] DRY-RUN remaining beyond limit: {stats['remaining']}")
            return stats

        stats["unmeasurable"] = 0
        qdrant = QdrantService()
        embedding_service = EmbeddingService()
        prog = _Progress("[Phase 2]", len(movies))
        try:
            for i, movie in enumerate(movies, 1):
                prog.step(i)
                # Skip the cosine check when the reference text would be too
                # thin to be meaningful. Without a real overview the reference
                # is just "Genres: X. Cast: Y" — generic enough to score low
                # against ANY cinematic_description, looping Phase 3 forever
                # without ever fixing anything. Marking these with 1.0
                # ("assumed OK — can't measure") closes the loop while staying
                # honest: we don't claim quality, we claim absence of signal.
                if not movie.overview or len(movie.overview.strip()) < 100:
                    movie.embedding_quality_score = 1.0
                    stats["unmeasurable"] += 1
                    continue

                quality = await check_movie_embedding(movie, qdrant, embedding_service)
                if quality is None:
                    stats["no_vector"] += 1
                    continue
                movie.embedding_quality_score = quality
                if quality < 0.35:
                    stats["low_quality"] += 1
                stats["audited"] += 1

                if (stats["audited"] + stats["unmeasurable"]) % 50 == 0:
                    await db.commit()
            await db.commit()
        finally:
            pass  # services manage their own lifecycle

        # Post-run count: surface partial sweeps loudly so they don't look
        # like "all done" when in reality only the first N got audited.
        total_pending = (await db.execute(
            select(func.count(Movie.id)).where(*base_filter)
        )).scalar_one()
        stats["remaining"] = total_pending

    if stats["remaining"]:
        logger.warning(
            f"[Phase 2] Done: audited={stats['audited']}, low_quality(<0.35)={stats['low_quality']}, "
            f"no_vector={stats['no_vector']} — STILL UNAUDITED: {stats['remaining']} "
            f"(raise --audit-limit or re-run Phase 2)"
        )
    else:
        logger.info(
            f"[Phase 2] Done: audited={stats['audited']}, low_quality(<0.35)={stats['low_quality']}, "
            f"no_vector={stats['no_vector']} — fully drained"
        )
    return stats


# ---------------------------------------------------------------------------
# Phase 3 — embedding_repair (Groq calls)
# ---------------------------------------------------------------------------

def _build_groq_client():
    """Return bounded AsyncOpenAI client (Groq preferred, Gemini fallback)."""
    from services.llm_models import create_async_llm_client
    return create_async_llm_client(timeout=40.0)


from services.llm_models import ENRICH_CHAIN as REENRICH_CHAIN


async def phase_embedding_repair(limit: int, dry_run: bool) -> dict:
    """Re-enrich movies flagged as low quality or never LLM-enriched."""
    from services.cinematic_enricher import DailyLimitExhausted, MIN_OVERVIEW_CHARS

    stats = {"queued": 0, "repaired": 0, "failed": 0, "stopped_early": False}

    async with AsyncSessionLocal() as db:
        query = (
            select(Movie)
            .where(or_(Movie.has_enriched_embedding.is_(False), Movie.embedding_quality_score < 0.35))
            # Skip stubs below MIN_OVERVIEW_CHARS (refused by enricher before any API call).
            .where(func.length(func.trim(func.coalesce(Movie.overview, ""))) >= MIN_OVERVIEW_CHARS)
            .order_by(Movie.popularity.desc().nullslast())
            .limit(limit)
        )
        movies = (await db.execute(query)).scalars().all()
        stats["queued"] = len(movies)
        logger.info(f"[Phase 3] Queued {len(movies)} movies for re-enrichment")

        if dry_run or not movies:
            return stats

        groq = _build_groq_client()
        has_gemini = bool(os.getenv("GEMINI_API_KEY", "").strip())
        if groq is None and not has_gemini:
            logger.warning("[Phase 3] No GROQ/GEMINI key — skipping repair phase")
            return stats
        if len(movies) > 200 and has_gemini:
            logger.info(
                "[Phase 3] Large backlog (%d > 200) — consider running `python scripts/gemini_batch_enrich.py submit --mode weak` for 50%% Batch discount",
                len(movies),
            )

        qdrant = QdrantService()
        embedding_service = EmbeddingService()
        prog = _Progress("[Phase 3]", len(movies))
        chain_override = None if has_gemini else REENRICH_CHAIN
        try:
            for i, movie in enumerate(movies, 1):
                prog.step(i)
                try:
                    ok = await _re_enrich_movie(
                        movie, groq, qdrant, embedding_service,
                        model_chain_override=chain_override,
                    )
                except DailyLimitExhausted as e:
                    logger.warning(f"[Phase 3] Groq daily limit hit ({e}). Stopping early.")
                    stats["stopped_early"] = True
                    break
                except Exception as e:
                    logger.warning(f"[Phase 3] Failed {movie.title}: {e}")
                    stats["failed"] += 1
                    continue
                if ok:
                    stats["repaired"] += 1
                    # B-21 fix (2026-05-15): the re-enriched vector is now in
                    # Qdrant, but Movie.embedding_quality_score still holds the
                    # stale low value. Recompute against the fresh reference
                    # text so the next Phase 2/3 doesn't re-flag the same film
                    # forever. Failures here are non-fatal — repair already
                    # succeeded; quality_score will just stay stale.
                    try:
                        if not movie.overview or len(movie.overview.strip()) < 100:
                            movie.embedding_quality_score = 1.0
                        else:
                            new_score = await check_movie_embedding(
                                movie, qdrant, embedding_service
                            )
                            if new_score is not None:
                                movie.embedding_quality_score = new_score
                    except Exception as e:
                        logger.warning(
                            f"[Phase 3] quality_score recheck failed for {movie.title}: {e}"
                        )
                else:
                    stats["failed"] += 1

                if stats["repaired"] % 25 == 0 and stats["repaired"] > 0:
                    await db.commit()
            await db.commit()
        finally:
            await qdrant.aclose()
            if groq is not None:
                try:
                    await groq.close()
                except Exception:
                    pass

    logger.info(f"[Phase 3] Done: repaired={stats['repaired']}, failed={stats['failed']}, stopped_early={stats['stopped_early']}")
    return stats


# ---------------------------------------------------------------------------
# Phase 4 — backfill_descriptions
# ---------------------------------------------------------------------------

async def phase_backfill_descriptions(limit: int, dry_run: bool) -> dict:
    """Fill cinematic_description for movies that have an enriched embedding but no description."""
    from services.cinematic_enricher import DailyLimitExhausted, MIN_OVERVIEW_CHARS, generate_cinematic_description

    stats = {"queued": 0, "filled": 0, "failed": 0, "stopped_early": False}

    async with AsyncSessionLocal() as db:
        query = (
            select(Movie)
            .where(Movie.has_enriched_embedding.is_(True))
            .where(or_(Movie.cinematic_description.is_(None), Movie.cinematic_description == ""))
            .where(func.length(func.trim(func.coalesce(Movie.overview, ""))) >= MIN_OVERVIEW_CHARS)
            .order_by(Movie.popularity.desc().nullslast())
            .limit(limit)
        )
        movies = (await db.execute(query)).scalars().all()
        stats["queued"] = len(movies)
        logger.info(f"[Phase 4] Queued {len(movies)} movies for description backfill")

        if dry_run or not movies:
            return stats

        groq = _build_groq_client()
        has_gemini = bool(os.getenv("GEMINI_API_KEY", "").strip())
        if groq is None and not has_gemini:
            logger.warning("[Phase 4] No GROQ/GEMINI key — skipping backfill phase")
            return stats

        qdrant = QdrantService()
        embedding_service = EmbeddingService()
        loop = asyncio.get_running_loop()
        prog = _Progress("[Phase 4]", len(movies))
        try:
            for i, movie in enumerate(movies, 1):
                prog.step(i)
                try:
                    desc, model_used = await generate_cinematic_description(
                        title=movie.title or "",
                        overview=movie.overview or "",
                        genres=movie.genres or [],
                        keywords=movie.keywords or [],
                        directors=movie.directors or [],
                        cast=movie.cast or [],
                        year=movie.year or 0,
                        groq_client=groq,
                        original_language=movie.original_language,
                        countries=movie.omdb_countries,
                        runtime=movie.runtime,
                        mpaa_rating=movie.mpaa_rating,
                        tagline=movie.tagline,
                        overview_alt=movie.overview_es,
                        prefer_gemini=True,
                    )
                except DailyLimitExhausted as e:
                    logger.warning(f"[Phase 4] Groq daily limit hit. Stopping early.")
                    stats["stopped_early"] = True
                    break

                if desc and model_used is not None:
                    try:
                        vector = await loop.run_in_executor(
                            None,
                            lambda d=desc, m=movie: embedding_service.generate_embedding(
                                {"title": m.title, "overview": m.overview, "genres": m.genres, "keywords": m.keywords or []},
                                text_override=d,
                            ),
                        )
                        if vector is None or movie.tmdb_id is None:
                            stats["failed"] += 1
                            continue
                        movie.cinematic_description = desc
                        movie.enriched_by_model = model_used
                        await qdrant.upsert_movie_vector(
                            movie_id=movie.tmdb_id,
                            vector=vector.tolist(),
                            metadata=_qdrant_payload(movie, enriched=True),
                        )
                        movie.embedding_quality_score = None
                        stats["filled"] += 1
                    except Exception as e:
                        logger.warning(f"[Phase 4] Vector upsert failed for {movie.title}: {e}")
                        stats["failed"] += 1
                else:
                    stats["failed"] += 1

                if stats["filled"] % 25 == 0 and stats["filled"] > 0:
                    await db.commit()
            await db.commit()
        finally:
            await qdrant.aclose()
            if groq is not None:
                try:
                    await groq.close()
                except Exception:
                    pass

    logger.info(f"[Phase 4] Done: filled={stats['filled']}, failed={stats['failed']}, stopped_early={stats['stopped_early']}")
    return stats


# ---------------------------------------------------------------------------
# Phase 5 — reset_profiles
# ---------------------------------------------------------------------------

async def phase_reset_profiles(dry_run: bool) -> dict:
    """Re-cluster every user with at least one rating and purge orphan clusters."""
    stats = {"clusters_rebuilt": 0, "users_found": 0}
    if dry_run:
        logger.info("[Phase 5] DRY-RUN — would re-cluster every user with at least one rating")
        return stats

    from sqlalchemy import delete
    from models.database import User, UserCluster, UserRating
    from services.clustering_service import ClusteringService

    qdrant = QdrantService()
    groq = _build_groq_client()
    clustering = ClusteringService(qdrant=qdrant)

    async with AsyncSessionLocal() as db:
        user_ids = (await db.execute(
            select(User.id).join(UserRating, User.id == UserRating.user_id).distinct()
        )).scalars().all()
        stats["users_found"] = len(user_ids)
        logger.info(f"[Phase 5] Found {len(user_ids)} users to re-cluster")

        if not user_ids:
            logger.info("[Phase 5] No users to re-cluster, skipping cluster wipe.")
            return stats

        # Only delete orphans here; create_user_clusters replaces each user's rows transactionally.
        wiped = (await db.execute(delete(UserCluster).where(UserCluster.user_id.notin_(user_ids)))).rowcount
        await db.commit()
        if wiped:
            logger.info(f"[Phase 5] removed {wiped} orphan cluster rows (users with no ratings left)")

        prog = _Progress("[Phase 5]", len(user_ids))
        for i, uid in enumerate(user_ids, 1):
            try:
                await clustering.create_user_clusters(uid, db, groq_client=groq)
                stats["clusters_rebuilt"] += 1
            except Exception as e:
                logger.warning(f"[Phase 5] Cluster rebuild failed for user {uid}: {e}")
            prog.step(i)

    if groq is not None:
        try:
            await groq.close()
        except Exception:
            pass

    logger.info(f"[Phase 5] Done: clusters_rebuilt={stats['clusters_rebuilt']}/{stats['users_found']}")
    return stats


# ---------------------------------------------------------------------------
# Phase 6 — recalc_vbs (no external API)
# ---------------------------------------------------------------------------

async def phase_recalc_vbs(dry_run: bool) -> dict:
    """Recompute vectorbox_score for every movie from existing DB columns.

    Mirrors scripts/recalc_vbs_from_db.py — bypasses OMDbClient.__init__ to
    avoid HTTP setup and feeds the calculator a synthetic OMDbResponse built
    from the columns we already store. Catches the two cases Phase 1 misses:
      - films not due for refresh today (Phase 1 selector only picks rows
        with NULL imdb_vote_count or stale >30d last_metadata_refresh),
      - VBS-formula changes that need to propagate to the whole catalog.
    """
    stats = {"total": 0, "updated": 0, "cleared": 0, "unchanged": 0, "payload_synced": 0}

    omdb = OMDbClient.__new__(OMDbClient)  # bypass __init__ — no API calls
    pg_scores: dict[int, Optional[float]] = {}

    async with AsyncSessionLocal() as db:
        movies = (await db.execute(select(Movie).order_by(Movie.id))).scalars().all()
        stats["total"] = len(movies)
        logger.info(f"[Phase 6] Recalculating VBS for {stats['total']} movies (DB-only)")

        if dry_run or not movies:
            return stats

        prog = _Progress("[Phase 6]", len(movies))
        for i, m in enumerate(movies, 1):
            prog.step(i)
            previous = m.vectorbox_score
            vb = omdb.score_row(m)

            if vb.score is None:
                if previous is not None:
                    m.vectorbox_score = None
                    stats["cleared"] += 1
                    if m.tmdb_id is not None:
                        pg_scores[m.tmdb_id] = None
                else:
                    stats["unchanged"] += 1
                continue

            if previous is None or abs((previous or 0) - vb.score) > 0.05:
                m.vectorbox_score = vb.score
                stats["updated"] += 1
            else:
                stats["unchanged"] += 1

            if m.tmdb_id is not None:
                pg_scores[m.tmdb_id] = m.vectorbox_score

            if i % 500 == 0:
                await db.commit()

        await db.commit()

    # Diff against Qdrant payload so any historical PG<->Qdrant drift heals automatically.
    qdrant = QdrantService()
    qd_scores: dict[int, Optional[float]] = {}
    next_offset = None
    while True:
        points, next_offset = await qdrant.client.scroll(
            collection_name=QdrantService.COLLECTION_NAME,
            limit=10_000, offset=next_offset,
            with_payload=["vectorbox_score"], with_vectors=False,
        )
        for pt in points:
            qd_scores[pt.id] = (pt.payload or {}).get("vectorbox_score")
        if next_offset is None:
            break

    for tmdb_id, pg_score in pg_scores.items():
        if tmdb_id not in qd_scores:
            continue  # not in Qdrant at all — that is Phase 7's job, not this one
        qd_score = qd_scores[tmdb_id]
        same = (pg_score is None and qd_score is None) or (
            pg_score is not None and qd_score is not None and abs(pg_score - qd_score) <= 0.05
        )
        if same:
            continue
        try:
            await qdrant.client.set_payload(
                collection_name=QdrantService.COLLECTION_NAME,
                payload={"vectorbox_score": pg_score},
                points=[tmdb_id], wait=False,
            )
            stats["payload_synced"] += 1
        except Exception as e:
            logger.warning(f"[Phase 6] payload sync failed for tmdb={tmdb_id}: {e}")

    logger.info(
        f"[Phase 6] Done: updated={stats['updated']} cleared={stats['cleared']} "
        f"unchanged={stats['unchanged']} payload_synced={stats['payload_synced']}"
    )
    return stats


# ---------------------------------------------------------------------------
# Phase 7 — vector_presence_check (no external API)
# ---------------------------------------------------------------------------

async def phase_vector_presence(dry_run: bool) -> dict:
    """Re-upsert embeddings for films present in Postgres but missing from Qdrant.

    Replaces scripts/heal_vectors.py — that script targeted a 24h time window
    AND re-called Groq for every match, which was an expensive answer to a
    cheaper problem. Most genuine "healing" cases are silently-dropped Qdrant
    upserts where the source text is already in DB; re-encoding from
    `cinematic_description` (or the overview/genres fallback) closes the gap
    without spending Groq quota. Films that have neither a vector nor any
    usable source text are reported as `skipped_no_text` and remain the
    responsibility of Phase 3 (which would re-enrich them via Groq).
    """
    stats = {
        "db_total": 0,
        "qdrant_total": 0,
        "missing": 0,
        "upserted": 0,
        "skipped_no_text": 0,
        "failed": 0,
    }

    qdrant = QdrantService()

    async with AsyncSessionLocal() as db:
        movies = (await db.execute(select(Movie).order_by(Movie.id))).scalars().all()
        stats["db_total"] = len(movies)

        # Scroll all Qdrant point IDs in pages — payload + vectors disabled to
        # keep the membership check cheap (we only need the ID set).
        qdrant_ids: set[int] = set()
        next_offset = None
        while True:
            points, next_offset = await qdrant.client.scroll(
                collection_name=QdrantService.COLLECTION_NAME,
                limit=10_000,
                offset=next_offset,
                with_payload=False,
                with_vectors=False,
            )
            qdrant_ids.update(p.id for p in points)
            if next_offset is None:
                break
        stats["qdrant_total"] = len(qdrant_ids)

        missing_movies = [m for m in movies if m.tmdb_id not in qdrant_ids]
        stats["missing"] = len(missing_movies)
        logger.info(
            f"[Phase 7] DB={stats['db_total']} Qdrant={stats['qdrant_total']} missing={stats['missing']}"
        )

        if dry_run or not missing_movies:
            return stats

        from services.embedding_service import get_model
        model = get_model()
        batch_size = 64

        for i in range(0, len(missing_movies), batch_size):
            chunk = missing_movies[i : i + batch_size]
            texts, ready = [], []
            for m in chunk:
                t = _embed_text(m)
                if not t:
                    stats["skipped_no_text"] += 1
                    continue
                texts.append(t)
                ready.append(m)

            if not texts:
                continue

            # CPU-bound → executor, per the repo invariant. It changes nothing
            # while this phase only runs from the CLI, but scheduler.py already
            # imports phase_popular_refresh from this module, so the day someone
            # schedules phase 7 in-process a bare .encode() would stall the loop
            # for the whole batch.
            loop = asyncio.get_running_loop()
            vectors = await loop.run_in_executor(
                None,
                lambda: model.encode(texts, convert_to_numpy=True, show_progress_bar=False),
            )
            for m, v in zip(ready, vectors):
                try:
                    await qdrant.upsert_movie_vector(
                        movie_id=m.tmdb_id,
                        vector=v.tolist(),
                        metadata=_qdrant_payload(m),
                    )
                    stats["upserted"] += 1
                except Exception as e:
                    logger.warning(f"[Phase 7] Upsert failed for {m.title}: {e}")
                    stats["failed"] += 1

            logger.info(
                f"[Phase 7] {min(i + batch_size, len(missing_movies))}/{len(missing_movies)} processed "
                f"(upserted={stats['upserted']}, skipped_no_text={stats['skipped_no_text']}, failed={stats['failed']})"
            )

    logger.info(
        f"[Phase 7] Done: upserted={stats['upserted']} skipped_no_text={stats['skipped_no_text']} failed={stats['failed']}"
    )
    return stats


# ---------------------------------------------------------------------------
# Phase 8 — popular_refresh (Letterboxd scrape)
# ---------------------------------------------------------------------------

async def phase_popular_refresh(dry_run: bool, close_redis: bool = True) -> dict:
    """Refresh the 'Popular on Letterboxd' Redis cache (7d TTL survives occasional Cloudflare blocks)."""
    import json as _json
    from services.cache_service import close_shared_redis, get_shared_redis
    from services.scraper_service import ScraperService
    from services.trending_service import POPULAR_IDS_KEY

    stats = {"slugs_resolved": 0, "with_rating": 0, "cached": False}
    scraper = ScraperService()
    try:
        if dry_run:
            logger.info(f"[Phase 8] DRY-RUN would scrape popular + write to Redis key={POPULAR_IDS_KEY}")
            return stats

        items = await scraper.scrape_popular_this_week_resolved()
        stats["slugs_resolved"] = len(items)
        stats["with_rating"] = sum(1 for it in items if it.get("letterboxd_rating") is not None)
        if not items:
            logger.warning("[Phase 8] Letterboxd produced 0 items — leaving Redis cache untouched")
            return stats

        r = get_shared_redis()
        try:
            await r.set(POPULAR_IDS_KEY, _json.dumps(items), ex=7 * 24 * 60 * 60)
            stats["cached"] = True
            logger.info(f"[Phase 8] cached {len(items)} items at {POPULAR_IDS_KEY} (with_rating={stats['with_rating']}, TTL 7d)")
        finally:
            if close_redis:
                await close_shared_redis()
    finally:
        await scraper.close()
    return stats


async def phase_neighbor_table(dry_run: bool) -> dict:
    """Rebuild the precomputed nearest-neighbour table read by group sync."""
    import json as _json
    from services.cache_service import close_shared_redis, get_shared_redis

    stats = {"films": 0, "skipped_dry_run": False}
    if dry_run:
        logger.info("[Phase 9] dry-run — would rebuild the neighbour table (~16s)")
        stats["skipped_dry_run"] = True
        return stats

    from scripts.build_neighbor_table import main as build_neighbor_table
    rc = await build_neighbor_table()
    if rc != 0:
        logger.error("[Phase 9] neighbour table build failed (rc=%s) — group sync will fall back to centroid", rc)
        stats["error"] = rc
        return stats

    r = get_shared_redis()
    try:
        meta = await r.get("knn:v1:meta")
        if meta:
            stats.update(_json.loads(meta))
    finally:
        await close_shared_redis()
    logger.info(f"[Phase 9] neighbour table rebuilt: {stats}")
    return stats


# ---------------------------------------------------------------------------
# Phase 10 — seed_new (TMDB discover)
# ---------------------------------------------------------------------------

async def phase_seed_new(limit: int, dry_run: bool) -> dict:
    """Ingest films released or announced since the last run.

    Runs FIRST (see the default --phases order) so everything downstream treats the
    new arrivals as ordinary catalogue: phase 3 enriches them, 6 scores them, 9 puts
    them in the neighbour table. Appended at the end instead, they would sit
    unenriched and invisible to gated recommendations until the NEXT day's run.

    Only `upcoming` and `recent`: both are naturally bounded (~15 films/day each,
    measured 2026-08-06) because they ask TMDB for a moving window. The wide
    strategies — popular, classic, by_language — return their cap on every single
    call; those are catalogue EXPANSION, a decision to take deliberately, never
    something to leave running on a cron.
    """
    from scripts.seed_db import DatabaseSeeder

    stats = {"before": 0, "after": 0, "ingested": 0}

    async with AsyncSessionLocal() as db:
        stats["before"] = await db.scalar(select(func.count()).select_from(Movie))

    for strategy in ("upcoming", "recent"):
        logger.info(f"[Phase 10] seeding strategy={strategy} limit={limit} dry_run={dry_run}")
        try:
            await DatabaseSeeder(limit=limit, strategy=strategy, dry_run=dry_run).run()
        except Exception as e:
            # One dead strategy must not take the whole nightly run with it.
            logger.error(f"[Phase 10] strategy {strategy} failed: {e}")

    async with AsyncSessionLocal() as db:
        stats["after"] = await db.scalar(select(func.count()).select_from(Movie))
    stats["ingested"] = stats["after"] - stats["before"]
    logger.info(f"[Phase 10] catalogue {stats['before']} → {stats['after']} (+{stats['ingested']})")
    return stats


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

async def phase_streaming_changes(dry_run: bool) -> dict:
    """Altas y bajas de catálogo de los servicios de streaming, a `streaming_changes`.

    ÚNICA puerta a la API de MovieOfTheNight, que da **1000 peticiones al mes**. Por eso
    vive aquí y no en el camino de un request: una llamada por usuario agotaría el mes en
    horas. Con 2 páginas por tipo y país son 4 peticiones diarias ≈ 120 al mes, menos del
    15% de la cuota, dejando margen para reintentos y para más países.

    Idempotente: el índice único (tmdb_id, país, servicio, tipo) hace que repetir la pasada
    actualice en vez de duplicar. Se guardan también las películas que aún no tenemos en
    catálogo — el cruce con `Movie` se hace al leer, así que no se pierde el dato mientras
    la ingesta las alcanza.
    """
    from sqlalchemy.dialects.postgresql import insert as _pg_insert
    from models.database import StreamingChange
    from services.streaming_availability_client import (
        StreamingAvailabilityClient, SERVICE_TO_TMDB_PROVIDER,
    )

    stats = {"paises": 0, "new": 0, "expiring": 0, "guardados": 0,
             "peticiones": 0, "errores": 0, "cuota_usada": None, "cuota_total": None}

    cliente = StreamingAvailabilityClient()
    if not cliente.enabled:
        logger.warning("[Phase 11] MOVIEOFTHENIGHT_API_KEY no configurada — fase omitida")
        await cliente.aclose()
        return stats

    try:
        # Query per service so high-churn providers don't starve lower-churn catalogs (1000 req/month cap).
        for pais in STREAMING_COUNTRIES:
            stats["paises"] += 1
            for tipo in ("new", "expiring"):
                if dry_run:
                    logger.info(f"[Phase 11] DRY-RUN pediría {tipo} de {pais} "
                                f"× {len(SERVICE_TO_TMDB_PROVIDER)} servicios")
                    continue
                cambios = []
                for servicio in SERVICE_TO_TMDB_PROVIDER:
                    cambios += await cliente.fetch_changes(pais, tipo, [servicio],
                                                           max_pages=STREAMING_PAGES_PER_TYPE)
                stats[tipo] += len(cambios)
                if not cambios:
                    continue
                async with AsyncSessionLocal() as db:
                    for c in cambios:
                        if not c.get("service"):
                            continue
                        stmt = _pg_insert(StreamingChange).values(
                            tmdb_id=c["tmdb_id"], country_code=pais, service=c["service"],
                            change_type=c["change_type"], option_type=c["option_type"],
                            effective_at=c["effective_at"], link=c["link"],
                            fetched_at=datetime.utcnow(),
                        ).on_conflict_do_update(
                            index_elements=["tmdb_id", "country_code", "service", "change_type"],
                            set_={"option_type": c["option_type"], "effective_at": c["effective_at"],
                                  "link": c["link"], "fetched_at": datetime.utcnow()},
                        )
                        await db.execute(stmt)
                        stats["guardados"] += 1
                    await db.commit()
        stats["peticiones"] = cliente.requests_made
        stats["errores"] = cliente.errors
        stats["cuota_usada"] = cliente.quota_used
        stats["cuota_total"] = cliente.quota_granted
        logger.info(
            f"[Phase 11] new={stats['new']} expiring={stats['expiring']} "
            f"guardados={stats['guardados']} · {stats['peticiones']} peticiones · "
            f"cuota {stats['cuota_usada']}/{stats['cuota_total']}"
        )
        # Sin esto, "hoy no hubo altas ni bajas" y "la API está caída" imprimen la
        # misma línea de stats y el resumen del orquestador las da por buenas.
        if stats["errores"]:
            logger.error(
                f"[Phase 11] {stats['errores']} petición(es) fallaron — new/expiring "
                f"están INCOMPLETOS, no vacíos"
            )
    finally:
        await cliente.aclose()
    return stats


async def phase_integrity(dry_run: bool) -> dict:
    """Payload, vectores y URIs contra su fuente — scripts/check_integrity.py.

    Va tras las fases 3 y 4 porque son las que reescriben descripciones (la 4 sin
    re-embeber) y antes del re-cluster, para que agrupe sobre vectores sanos.
    Repara payload y vectores salvo en ensayo; las URIs sólo las informa.
    """
    from scripts.check_integrity import run as integrity_run
    summary = await integrity_run(sample=500, vectors=True, repair=not dry_run)
    if not summary["ok"]:
        logger.warning(f"[Phase 12] integrity problems remain: {summary}")
    return summary


async def phase_mood_axes(dry_run: bool) -> dict:
    """Mood de todo el catálogo — scripts/compute_mood_axes.py, sin red.

    Los ejes se derivan de las anclas y se proyectan todos los vectores en cada pasada,
    así que una película nueva o re-embebida queda con su mood al día.
    """
    from scripts.compute_mood_axes import main as compute_mood_axes
    await compute_mood_axes(dry_run)
    return {"ran": True, "dry_run": dry_run}


async def phase_mdblist_sync(limit: int, dry_run: bool) -> dict:
    """Sync missing Letterboxd ratings & vote counts via MDBList batch API before recalc_vbs."""
    if not os.getenv("MDBLIST_API_KEY"):
        logger.warning("[Phase 14] MDBLIST_API_KEY not set — skipping Letterboxd sync")
        return {"skipped": "missing_api_key"}
    from scripts.sync_mdblist_ratings import run_sync
    return await run_sync(limit=limit, batch_size=100, dry_run=dry_run, only_recommendable=False)


# Países cuyos cambios de catálogo se siguen, y páginas por tipo. Cada página es UNA
# petición de las 1000 mensuales: 2 países × 2 tipos × 2 páginas = 8/día ≈ 240/mes.
STREAMING_COUNTRIES = ["es"]
STREAMING_PAGES_PER_TYPE = 1  # por SERVICIO desde 2026-08-19, no por país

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
    11: ("streaming_changes", phase_streaming_changes),
    10: ("seed_new", phase_seed_new),
    12: ("integrity", phase_integrity),
    13: ("mood_axes", phase_mood_axes),
    14: ("mdblist_sync", phase_mdblist_sync),
}


async def run(
    phases: List[int],
    omdb_budget: int,
    embed_limit: int,
    audit_limit: int,
    seed_limit: int,
    dry_run: bool,
    mdblist_limit: int = 2000,
) -> None:
    started = datetime.utcnow()
    logger.info(f"=== Maintenance Orchestrator started at {started.isoformat()}Z ===")
    logger.info(f"Phases: {phases}  omdb_budget={omdb_budget}  embed_limit={embed_limit}  audit_limit={audit_limit}  mdblist_limit={mdblist_limit}  dry_run={dry_run}")

    summary = {}
    for ph in phases:
        name, fn = PHASE_FNS[ph]
        logger.info(f"\n--- Running phase {ph}: {name} ---")
        try:
            if ph == 1:
                summary[name] = await fn(omdb_budget=omdb_budget, dry_run=dry_run)
            elif ph == 2:
                # Audit has no API cost — independent (much higher) cap.
                summary[name] = await fn(limit=audit_limit, dry_run=dry_run)
            elif ph in (3, 4):
                summary[name] = await fn(limit=embed_limit, dry_run=dry_run)
            elif ph == 10:
                summary[name] = await fn(limit=seed_limit, dry_run=dry_run)
            elif ph == 14:
                summary[name] = await fn(limit=mdblist_limit, dry_run=dry_run)
            else:  # 5, 6, 7, 8, 11, 12, 13 — only dry_run
                summary[name] = await fn(dry_run=dry_run)
        except Exception as e:
            logger.error(f"Phase {ph} ({name}) crashed: {e}")
            summary[name] = {"error": str(e)}

    elapsed = (datetime.utcnow() - started).total_seconds()
    logger.info(f"\n=== Done in {elapsed:.0f}s ===")
    for name, stats in summary.items():
        logger.info(f"  {name}: {stats}")


DEFAULT_PHASES = "10,1,14,6,2,3,4,7,12,13,5,8,9,11"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--phases",
        type=str,
        default=DEFAULT_PHASES,
        help="Comma-separated phase numbers to run (default: all)",
    )
    parser.add_argument(
        "--omdb-budget",
        type=int,
        default=DEFAULT_OMDB_DAILY_LIMIT,
        help=f"Max OMDb calls for this run (capped by remaining daily limit). Default: {DEFAULT_OMDB_DAILY_LIMIT}",
    )
    parser.add_argument(
        "--embed-limit",
        type=int,
        default=500,
        help="Max movies per Groq-bound embedding phase (3 repair, 4 backfill). Default: 500",
    )
    parser.add_argument(
        "--audit-limit",
        type=int,
        default=20000,
        help="Max movies per Phase 2 embedding audit (no API — only local CPU). "
             "Default 20000 ≈ 2x current catalog, raise if seed grows past that. ~15ms/film.",
    )
    parser.add_argument(
        "--seed-limit",
        type=int,
        default=200,
        help="Max NEW films per strategy in Phase 10 (upcoming, recent). Default: 200 — "
             "both strategies return ~15/day, so this is a runaway guard, not a target.",
    )
    parser.add_argument(
        "--mdblist-limit",
        type=int,
        default=2000,
        help="Max movies per Phase 14 MDBList Letterboxd sync (batch size 100 → <=20 requests). Default: 2000",
    )
    parser.add_argument("--dry-run", action="store_true", help="Show what would happen without writing")

    args = parser.parse_args()
    phases = [int(p.strip()) for p in args.phases.split(",") if p.strip()]
    invalid = [p for p in phases if p not in PHASE_FNS]
    if invalid:
        parser.error(f"Invalid phase numbers: {invalid}. Valid: {sorted(PHASE_FNS)}")

    asyncio.run(run(phases, args.omdb_budget, args.embed_limit, args.audit_limit, args.seed_limit, args.dry_run, mdblist_limit=args.mdblist_limit))


if __name__ == "__main__":
    main()
