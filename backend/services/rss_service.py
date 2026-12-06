"""
RSS Service for syncing Letterboxd data and calculating group vibes
"""
import asyncio
import feedparser
import httpx
import logging
import re
from datetime import datetime
from typing import List, Dict, Optional, Tuple
from sqlalchemy.orm import Session
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy import case, delete, cast, select, Date, func, or_
import numpy as np

from models.database import User, Movie, UserRating
from services.tmdb_client import TMDBClient
from services.qdrant_service import QdrantService
from services.omdb_client import OMDbClient
from services.embedding_service import EmbeddingService

from services.movie_service import MovieService

logger = logging.getLogger(__name__)


def rss_watch_count_should_bump(rewatch: bool, incoming_date, existing_date) -> bool:
    """Decide whether an RSS diary entry should increment watch_count.

    Bump ONLY when Letterboxd flags the entry as a rewatch AND the incoming
    watched_date is strictly later than the one already stored. This is what
    keeps the sync idempotent: re-processing the same diary entry on every cron
    tick must NOT inflate watch_count (the historical Wolf Beach / Eterna bug,
    fixed 2026-05-10). ZIP uploads remain authoritative — they overwrite
    watch_count via `excluded`.

    Extracted to a module-level function so the regression test exercises the
    REAL production rule instead of a hand-copied replica.
    """
    if not rewatch:
        return False
    if existing_date is None:
        return True
    if incoming_date is None:
        return False
    return incoming_date > existing_date


def rss_rating_upsert(user_id: int, movie_id: int, item: Dict, rewatch_flag: bool):
    """The statement that writes one RSS diary entry onto the user's row.

    The feed is the user's latest activity, so an entry decides the film's rating, review
    and like, but only when it is the LATEST viewing we know of: the feed lists newest
    first, so a rewatch with a new rating used to be overwritten by the older entry
    processed right after it, and a stale entry re-read on every sync could undo a
    newer ZIP. And what an entry lacks erases nothing: on Letterboxd a rewatch logged
    without stars leaves the film's rating as it was. Module-level so a test can run it.
    """
    incoming = insert(UserRating).excluded
    # SET expressions read the row as it was before this statement.
    is_latest = or_(UserRating.watched_date.is_(None),
                    incoming.watched_date >= UserRating.watched_date)
    return insert(UserRating).values(
        user_id=user_id,
        movie_id=movie_id,
        rating=item.get('rating'),
        is_watched=True,  # Always True for RSS items
        is_liked=item.get('is_liked', False),
        watched_date=item.get('watched_date'),
        review=item.get('review'),
        watch_count=1,  # initial value for new rows
    ).on_conflict_do_update(
        index_elements=["user_id", "movie_id"],
        set_={
            "rating": case((is_latest, func.coalesce(incoming.rating, UserRating.rating)),
                           else_=UserRating.rating),
            "is_watched": True,
            "is_liked": case((is_latest, incoming.is_liked), else_=UserRating.is_liked),
            # GREATEST skips NULLs in Postgres: no date keeps the stored one, and of
            # two real dates the later viewing stays.
            "watched_date": func.greatest(incoming.watched_date, UserRating.watched_date),
            "review": case((is_latest, func.coalesce(incoming.review, UserRating.review)),
                           else_=UserRating.review),
            "watch_count": (
                func.coalesce(UserRating.watch_count, 1) + 1
                if rewatch_flag
                else func.coalesce(UserRating.watch_count, 1)
            ),
        },
    )


class RSSService:
    def __init__(
        self,
        db: Session,
        tmdb: TMDBClient = None,
        qdrant: QdrantService = None,
        embedding_service: EmbeddingService = None,
        omdb: OMDbClient = None,
    ):
        from services.upload_pipeline import create_async_llm_client

        self.db = db
        self.tmdb = tmdb
        self.omdb = omdb
        self.qdrant = qdrant
        self.embedding_service = embedding_service
        self.groq_client = create_async_llm_client()
        self.movie_service = MovieService(db, tmdb=self.tmdb, groq_client=self.groq_client)

    async def fetch_user_rss(self, username: str) -> List[Dict]:
        """
        Fetch and parse Letterboxd RSS feed for a user
        Returns a list of watched movies with metadata
        """
        url = f"https://letterboxd.com/{username}/rss/"
        logger.info(f"Fetching RSS feed for {username}: {url}")

        # REL-1: fetch the feed via a timed httpx client instead of letting
        # feedparser.parse(url) do its own *unbounded, blocking* urllib fetch
        # (global socket timeout None → can hang the worker forever). Parse the
        # downloaded bytes in an executor so the (CPU-ish) XML parse also stays
        # off the event loop.
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
                resp = await client.get(url, headers={"User-Agent": "VectorBox/1.0 (+rss-sync)"})
                resp.raise_for_status()
                raw = resp.content
        except httpx.HTTPError as e:
            logger.error(f"Error fetching RSS feed for {username}: {e}")
            return []

        feed = await asyncio.get_running_loop().run_in_executor(None, feedparser.parse, raw)

        if feed.bozo:
            logger.error(f"Error parsing RSS feed for {username}: {feed.bozo_exception}")
            return []
            
        watched_items = []
        
        for entry in feed.entries:
            # We only care about watched films, which usually have letterboxd_filmtitle
            if not hasattr(entry, 'letterboxd_filmtitle'):
                continue
                
            # Extract data
            item = {
                'title': entry.letterboxd_filmtitle,
                'year': int(entry.letterboxd_filmyear) if hasattr(entry, 'letterboxd_filmyear') else None,
                'uri': entry.link,
                'watched_date': None,
                'rating': None,
                'rewatch': False,
                'is_liked': False,
            }

            # Parse watched date
            if hasattr(entry, 'letterboxd_watcheddate'):
                try:
                    item['watched_date'] = datetime.strptime(entry.letterboxd_watcheddate, "%Y-%m-%d")
                except ValueError:
                    pass

            # Parse rating (member rating is 0-5)
            if hasattr(entry, 'letterboxd_memberrating'):
                try:
                    item['rating'] = float(entry.letterboxd_memberrating)
                except ValueError:
                    pass

            # Parse rewatch
            if hasattr(entry, 'letterboxd_rewatch'):
                item['rewatch'] = entry.letterboxd_rewatch == 'Yes'

            # Parse like / heart. Letterboxd exposes this as <letterboxd:liked>true|false</letterboxd:liked>
            # in the diary RSS feed. Without this extraction, RSS-only users (no ZIP import)
            # never get is_liked populated.
            if hasattr(entry, 'letterboxd_liked'):
                raw = (entry.letterboxd_liked or '').strip().lower()
                item['is_liked'] = raw in ('true', 'yes', '1')

            # Parse TMDB ID (Crucial for accurate matching)
            if hasattr(entry, 'tmdb_movieid'):
                try:
                    item['tmdb_id'] = int(entry.tmdb_movieid)
                except ValueError:
                    item['tmdb_id'] = None
            else:
                item['tmdb_id'] = None
                
            watched_items.append(item)
            
        return watched_items

    async def sync_user_rss(self, username: str, user_id: int) -> Dict:
        """
        Sync user's RSS feed to database
        1. Fetch RSS
        2. For new movies: fetch TMDB, vectorise, save to DB
        3. Save UserRating
        """
        items = await self.fetch_user_rss(username)
        stats = {"processed": 0, "new_movies": 0, "new_ratings": 0, "updated_ratings": 0, "errors": 0}

        # Pre-fetch existing movies in two batched queries (was N+1 per item)
        all_tmdb_ids = [i['tmdb_id'] for i in items if i.get('tmdb_id')]
        all_uris = [i['uri'] for i in items if i.get('uri')]
        movies_by_tmdb: Dict[int, Movie] = {}
        movies_by_uri: Dict[str, Movie] = {}
        if all_tmdb_ids:
            r = await self.db.execute(select(Movie).where(Movie.tmdb_id.in_(all_tmdb_ids)))
            movies_by_tmdb = {m.tmdb_id: m for m in r.scalars().all()}
        if all_uris:
            r = await self.db.execute(select(Movie).where(Movie.letterboxd_uri.in_(all_uris)))
            movies_by_uri = {m.letterboxd_uri: m for m in r.scalars().all()}

        # Skip enrichment for movies enriched in the last 7 days
        from datetime import datetime as _dt, timedelta as _td, timezone as _tz
        enrich_cutoff = _dt.now(_tz.utc) - _td(days=7)

        async def _maybe_enrich(m: Movie) -> None:
            le = m.last_enriched
            if le is not None:
                if le.tzinfo is None:
                    le = le.replace(tzinfo=_tz.utc)
                if le >= enrich_cutoff:
                    return
            await self.movie_service.enrich_movie(m)

        # N+1 FIX: Pre-fetch all existing UserRatings for this user in one query.
        # The loop below previously fired one SELECT per item; now it's a single batch.
        # We collect all internal movie IDs we already know about from our batch lookups.
        _known_movie_ids: set[int] = set()
        for m in movies_by_tmdb.values():
            _known_movie_ids.add(m.id)
        for m in movies_by_uri.values():
            _known_movie_ids.add(m.id)

        existing_ratings_by_movie_id: Dict[int, "UserRating"] = {}
        if _known_movie_ids:
            _er_result = await self.db.execute(
                select(UserRating).where(
                    UserRating.user_id == user_id,
                    UserRating.movie_id.in_(list(_known_movie_ids))
                )
            )
            existing_ratings_by_movie_id = {ur.movie_id: ur for ur in _er_result.scalars().all()}

        for item in items:
            stats["processed"] += 1
            try:
                movie = None

                # 1. Try matching by TMDB ID (Most accurate)
                if item.get('tmdb_id'):
                    movie = movies_by_tmdb.get(item['tmdb_id'])

                    if movie:
                        # Update URI if missing
                        if not movie.letterboxd_uri:
                            movie.letterboxd_uri = item['uri']
                            try:
                                await self.db.commit()
                            except Exception as e:
                                await self.db.rollback()
                                logger.error(f"DB commit failed updating letterboxd_uri: {e}")
                                raise
                    if movie:
                        await _maybe_enrich(movie)

                # 2. Fallback: Try matching by Letterboxd URI
                if not movie:
                    movie = movies_by_uri.get(item['uri'])

                    if movie:
                         logger.info(f"Found movie by URI: {movie.title}")
                         await _maybe_enrich(movie)

                # 3. Fallback: Try Title + Year (Only if no TMDB ID was provided)
                if not movie and item['year'] and not item.get('tmdb_id'):
                    stmt = select(Movie).where(
                        Movie.title == item['title'],
                        Movie.year == item['year']
                    )
                    result = await self.db.execute(stmt)
                    movie = result.scalar_one_or_none()
                    if movie:
                        logger.info(f"Found movie by Title+Year: {movie.title}")
                        # Update URI if missing
                        if not movie.letterboxd_uri:
                            movie.letterboxd_uri = item['uri']
                            try:
                                await self.db.commit()
                            except Exception as e:
                                await self.db.rollback()
                                logger.error(f"DB commit failed updating letterboxd_uri: {e}")
                                raise
                        await _maybe_enrich(movie)
                
                # 4. If movie doesn't exist, fetch from TMDB and create it
                if not movie:
                    tmdb_id = item.get('tmdb_id')
                    
                    if not tmdb_id:
                        # If we don't have an ID from RSS, we must search (fallback)
                        logger.info(f"No TMDB ID in RSS for {item['title']}. Searching TMDB...")
                        search_result = await self.tmdb.search_movie(item['title'], item['year'], strict=True)
                        
                        if not search_result:
                            logger.warning(f"Could not find movie on TMDB: {item['title']}")
                            stats["errors"] += 1
                            continue
                            
                        # Strict Year Check
                        if item['year']:
                            result_date = search_result.get('release_date', '')
                            result_year = int(result_date[:4]) if result_date else None
                            if result_year and abs(result_year - item['year']) > 1:
                                logger.warning(f"Rejected TMDB match for {item['title']} ({item['year']}): Found {search_result['title']} ({result_year})")
                                stats["errors"] += 1
                                continue
                        
                        tmdb_id = search_result['id']
                    else:
                        logger.info(f"Using TMDB ID from RSS: {tmdb_id} for {item['title']}")

                    # Use MovieService to get or create (with full enrichment)
                    movie = await self.movie_service.get_or_create_movie(
                        tmdb_id=tmdb_id, 
                        letterboxd_uri=item['uri']
                    )
                    
                    if movie:
                        stats["new_movies"] += 1
                    else:
                        stats["errors"] += 1
                        continue
                # 7. Upsert rating safely
                # Use pre-fetched batch map for known movies; fall back to a live query for
                # movies just created via get_or_create_movie (not in the initial batch).
                if movie.id in existing_ratings_by_movie_id:
                    existing_rating = existing_ratings_by_movie_id[movie.id]
                else:
                    existing_rating_result = await self.db.execute(
                        select(UserRating).where(
                            UserRating.user_id == user_id,
                            UserRating.movie_id == movie.id
                        )
                    )
                    existing_rating = existing_rating_result.scalar_one_or_none()

                # watch_count bump rule (idempotent):
                #   - Only when RSS flags this entry as a rewatch (<letterboxd:rewatch>Yes</...>).
                #   - AND the incoming watched_date is strictly later than the existing one.
                # Both conditions together prevent the historical bug where Wolf Beach,
                # Eterna, etc. ended up with watch_count=3 simply because the RSS sync
                # re-processed the same diary entry on every cron tick. ZIP uploads
                # remain authoritative — they overwrite watch_count via excluded.
                incoming_date = item.get('watched_date')
                existing_date = existing_rating.watched_date if existing_rating else None
                rewatch_flag = rss_watch_count_should_bump(
                    bool(item.get('rewatch')), incoming_date, existing_date
                )

                stmt = rss_rating_upsert(user_id, movie.id, item, rewatch_flag)

                try:
                    result = await self.db.execute(stmt)
                    # Check if a row was inserted or updated using pre-fetched existing_rating
                    if result.rowcount > 0:
                        if existing_rating is None:
                            stats["new_ratings"] += 1
                        else:
                            stats["updated_ratings"] += 1
                    await self.db.commit()
                except Exception as e:
                    await self.db.rollback()
                    logger.error(f"DB commit failed syncing rss item: {e}")
                    raise

                
                # CLEANUP: Check for "Phantom Movies" (Same date, different movie, NOT in RSS)
                # This fixes the "Away" vs "Spirited Away" issue where both might exist on the same date
                if item['watched_date']:
                    # Get all TMDB IDs from the current RSS feed to know what is "valid"
                    rss_tmdb_ids = {i.get('tmdb_id') for i in items if i.get('tmdb_id')}
                    
                    # Find other ratings for this user on this same date
                    stmt = select(UserRating).join(Movie).where(
                        UserRating.user_id == user_id,
                        cast(UserRating.watched_date, Date) == item['watched_date'].date(),
                        UserRating.movie_id != movie.id
                    )
                    result = await self.db.execute(stmt)
                    conflicts = result.scalars().all()
                    
                    for conflict in conflicts:
                        # If the conflicting movie is NOT in our RSS feed, it's likely a phantom/incorrect match
                        # We need to fetch the movie to check its TMDB ID
                        conflict_movie = await self.db.get(Movie, conflict.movie_id)
                        if conflict_movie and conflict_movie.tmdb_id not in rss_tmdb_ids:
                            logger.warning(f"Removing phantom rating: {conflict_movie.title} on {item['watched_date'].date()} (Not in RSS)")
                            await self.db.delete(conflict)
                            stats["processed"] += 1 # Count as an action

                try:
                    await self.db.commit()
                except Exception as e:
                    await self.db.rollback()
                    logger.error(f"DB commit failed syncing rss item: {e}")
                    raise
            except Exception as e:
                logger.error(f"Error processing item {item.get('title')}: {e}")
                stats["errors"] += 1
                await self.db.rollback()
                
        return stats

    async def _collect_member_profile(
        self, username: str, sources: Optional[Dict[str, str]]
    ) -> Optional[Dict]:
        """Load one member's taste vector, loved seeds, watchlist IDs, and excluded IDs."""
        from services.user_library import get_watched_tmdb_ids, get_watchlist_tmdb_ids

        user = None
        if (sources or {}).get(username) != "letterboxd":
            user = (await self.db.execute(select(User).where(User.username == username))).scalar_one_or_none()

        if user:
            loved_ids = list((await self.db.execute(
                select(Movie.tmdb_id).join(UserRating)
                .where(UserRating.user_id == user.id, UserRating.rating >= 4.0)
                .order_by(UserRating.watched_date.desc().nulls_last())
                .limit(300)
            )).scalars().all())
            vectors = await self._fetch_vectors(loved_ids[:50])
            user_vector = np.mean(vectors, axis=0) if vectors else None
            watchlist_ids = await get_watchlist_tmdb_ids(self.db, user.id)
            watched_ids = await get_watched_tmdb_ids(self.db, user.id)
            return {
                "username": username,
                "user_id": user.id,
                "loved": loved_ids,
                "vector": user_vector,
                "watchlist": watchlist_ids,
                "excluded": watched_ids,
            }

        try:
            items = await self.fetch_user_rss(username)
            if not items:
                return None
            target_items = items[:50]
            rated = [i for i in target_items if i.get("rating") is not None]
            if len(rated) >= 10:
                liked = [i for i in rated if i["rating"] >= 3.5]
                if len(liked) >= 5:
                    target_items = liked
            tmdb_ids = [i["tmdb_id"] for i in target_items if i.get("tmdb_id")]
            vectors = await self._fetch_vectors(tmdb_ids) if tmdb_ids else []
            user_vector = np.mean(vectors, axis=0) if vectors else None

            likes_vector = await self._maybe_fetch_likes_centroid(username)
            if likes_vector is not None:
                if user_vector is not None and len(likes_vector) == len(user_vector):
                    blended = 0.6 * user_vector + 0.4 * likes_vector
                    norm = float(np.linalg.norm(blended))
                    if norm > 0:
                        user_vector = blended / norm
                elif user_vector is None:
                    user_vector = likes_vector

            return {
                "username": username,
                "user_id": None,
                "loved": tmdb_ids,
                "vector": user_vector,
                "watchlist": set(),
                "excluded": {i["tmdb_id"] for i in items if i.get("tmdb_id")},
            }
        except Exception as e:
            logger.error(f"Error processing guest user {username}: {e}")
            return None

    async def get_group_recommendations_hybrid(
        self,
        usernames: List[str],
        sources: Optional[Dict[str, str]] = None,
        focus: Optional[str] = None,
        limit: int = 50,
        session_filters: Optional[Dict] = None,
    ) -> List[Dict]:
        """Group Vibe: fuse per-member ranked lists when neighbor table exists, else centroid fallback."""
        user_data: List[Dict] = []
        member_seeds: List[Dict] = []
        watchlist_candidates: set = set()
        watchlist_counts: Dict[int, int] = {}
        excluded_ids: set = set()

        for username in usernames:
            profile = await self._collect_member_profile(username, sources)
            if not profile:
                continue
            member_seeds.append({"username": username, "loved": profile["loved"], "user_id": profile["user_id"]})
            watchlist_candidates.update(profile["watchlist"])
            for wid in profile["watchlist"]:
                watchlist_counts[wid] = watchlist_counts.get(wid, 0) + 1
            excluded_ids.update(profile["excluded"])
            if profile["vector"] is not None:
                user_data.append({"username": username, "vector": profile["vector"]})

        if not user_data:
            return []

        fused = await self._fused_group_recommendations(
            member_seeds, excluded_ids, watchlist_counts, user_data,
            limit=limit, session_filters=session_filters,
        )
        if fused is not None:
            return fused

        final_candidates = list(watchlist_candidates - excluded_ids)
        seen_cands = set(final_candidates)
        per_user_limit = max(50, int(400 / len(user_data)))
        for i, u in enumerate(user_data):
            try:
                hits = await self.qdrant.search_similar(
                    query_vector=u["vector"].tolist(),
                    limit=per_user_limit,
                    score_threshold=0.0,
                    filters={"exclude_tmdb_ids": list(excluded_ids)},
                )
                for res in hits:
                    mid = res["movie_id"]
                    if mid not in seen_cands and mid not in excluded_ids:
                        seen_cands.add(mid)
                        final_candidates.append(mid)
            except Exception as e:
                logger.error(f"Error in discovery search for user {i}: {e}")

        candidate_vectors_map = await self.qdrant.get_vectors_batch(final_candidates)
        scored_results = []
        for tmdb_id in final_candidates:
            raw_vec = candidate_vectors_map.get(tmdb_id)
            if raw_vec is None:
                continue
            vec = np.asarray(raw_vec, dtype=np.float32)
            vnorm = float(np.linalg.norm(vec))
            if vnorm == 0:
                continue

            similarities = []
            contributors = []
            for u in user_data:
                u_vec = u["vector"]
                sim = float(np.dot(vec, u_vec) / (vnorm * (np.linalg.norm(u_vec) or 1.0)))
                similarities.append(sim)
                contributors.append({"username": u["username"], "score": max(0.0, sim)})

            avg_sim = float(np.mean(similarities))
            min_sim = float(np.min(similarities))
            focus_sim = next((c["score"] for c in contributors if c["username"] == focus), None) if focus else None
            final_score = focus_sim if focus_sim is not None else avg_sim
            wl_bonus = 0.03 if focus_sim is not None else 0.06
            if min_sim < 0.65:
                final_score *= 0.5
            if watchlist_counts.get(tmdb_id, 0) >= 2:
                final_score += wl_bonus

            scored_results.append({
                "tmdb_id": tmdb_id,
                "score": final_score,
                "avg_sim": avg_sim,
                "min_sim": min_sim,
                "is_watchlist": tmdb_id in watchlist_candidates,
                "contributors": contributors,
            })

        scored_results.sort(key=lambda x: x["score"], reverse=True)
        return scored_results[:limit]

    # How many directors/keywords per member reach the candidate query. See the
    # comment at the capping site: uncapped it selects three quarters of the
    # catalogue and costs 4x the time.
    ATTR_CAP = 30

    async def _fused_group_recommendations(
        self, member_seeds: List[Dict], excluded_ids: set,
        watchlist_counts: Dict[int, int], user_data: Optional[List[Dict]] = None,
        limit: int = 50, session_filters: Optional[Dict] = None,
    ) -> Optional[List[Dict]]:
        """Rank by fusing one list per member. Returns None when the precomputed
        neighbour table is absent, which hands the caller back to the centroid path.

        Two Postgres queries regardless of group size, one MGET for every seed's
        neighbours (1.5 ms for 350) and one small vector fetch for the display
        score. Nothing here queries Qdrant per film — that is the whole point.
        """
        import json as _json
        import os as _os

        from services.cache_service import get_shared_redis
        from services import group_fusion

        NEIGHBOUR_KEY = "knn:v1:{}"      # written by scripts/build_neighbor_table.py
        META_KEY = "knn:v1:meta"

        seeds = [m for m in member_seeds if m.get("loved")]
        if len(seeds) < 2:
            return None

        redis = get_shared_redis(_os.getenv("REDIS_URL", "redis://redis:6379"))
        if not await redis.get(META_KEY):
            logger.warning(
                "[group-fusion] neighbour table missing — falling back to the centroid path. "
                "Run scripts/build_neighbor_table.py"
            )
            return None
        wanted = sorted({t for m in seeds for t in m["loved"]})
        raw = await redis.mget([NEIGHBOUR_KEY.format(t) for t in wanted])
        neighbours = {t: _json.loads(v) for t, v in zip(wanted, raw) if v}
        if not neighbours:
            logger.warning("[group-fusion] no neighbours resolved for %d seeds — falling back", len(wanted))
            return None

        # Structured lists: directors and keywords this member loves repeatedly.
        # Two queries total: what their films are made of, then what else shares it.
        rows = (await self.db.execute(
            select(Movie.tmdb_id, Movie.directors, Movie.keywords).where(Movie.tmdb_id.in_(wanted))
        )).all()
        by_film = {r[0]: (r[1] or [], r[2] or []) for r in rows}
        per_member_attrs, all_dirs, all_keys = [], set(), set()
        for m in seeds:
            dcount, kcount = {}, {}
            for t in m["loved"]:
                d, k = by_film.get(t, ([], []))
                for x in d: dcount[x] = dcount.get(x, 0) + 1
                for x in k: kcount[x] = kcount.get(x, 0) + 1
            # Only the strongest attributes. Uncapped, a 300-film library yields
            # 485 "recurring" keywords that between them touch 15.326 of the
            # 20.418 films — that is not a structured signal, it is the catalogue.
            # It also cost 407 ms in Postgres; the cap brings it to 111 ms.
            dirs = dict(sorted(((x, c) for x, c in dcount.items() if c >= 2),
                               key=lambda kv: -kv[1])[:self.ATTR_CAP])
            keys = dict(sorted(((x, c) for x, c in kcount.items() if c >= 3),
                               key=lambda kv: -kv[1])[:self.ATTR_CAP])
            per_member_attrs.append((dirs, keys))
            all_dirs |= set(dirs); all_keys |= set(keys)

        candidates_by_attr = []
        if all_dirs or all_keys:
            conds = []
            if all_dirs: conds.append(Movie.directors.overlap(list(all_dirs)))
            if all_keys: conds.append(Movie.keywords.overlap(list(all_keys)))
            candidates_by_attr = (await self.db.execute(
                select(Movie.tmdb_id, Movie.directors, Movie.keywords).where(or_(*conds))
            )).all()

        per_member_lists = []
        for m, (dirs, keys) in zip(seeds, per_member_attrs):
            dir_hits, key_hits = {}, {}
            for tid, d, k in candidates_by_attr:
                if tid in excluded_ids:
                    continue
                strength = max((dirs.get(x, 0) for x in (d or [])), default=0)
                if strength:
                    dir_hits[tid] = strength
                strength = sum(keys.get(x, 0) for x in (k or []))
                if strength:
                    key_hits[tid] = strength
            watchlist = []
            if m.get("user_id"):
                watchlist = list((await self.db.execute(
                    select(Movie.tmdb_id).join(UserRating, Movie.id == UserRating.movie_id).where(
                        UserRating.user_id == m["user_id"], UserRating.is_watchlist.is_(True)
                    )
                )).scalars().all())
            per_member_lists.append(group_fusion.member_lists(
                neighbours=neighbours,
                loved=m["loved"],
                directors=sorted(dir_hits, key=lambda t: -dir_hits[t]),
                keywords=sorted(key_hits, key=lambda t: -key_hits[t]),
                watchlist=[t for t in watchlist if t not in excluded_ids],
            ))

        pool = {t for lists in per_member_lists for ids in lists.values() for t in ids} - excluded_ids
        meta = (await self.db.execute(
            select(Movie.tmdb_id, Movie.vectorbox_score, Movie.runtime, Movie.directors, Movie.year)
            .where(Movie.tmdb_id.in_(list(pool)))
            # The neighbour table holds every point, the 55 excluded films too (1,208
            # appearances as a neighbour, 2026-11-09). Left out here, they score 0 and
            # fuse() drops them under MIN_VBS.
            .where(Movie.is_excluded.is_(False), Movie.is_adult.is_(False))
        )).all()
        quality = {r[0]: (r[1] or 0.0) for r in meta}
        runtime = {r[0]: (r[2] or 0.0) for r in meta}
        directors_of = {r[0]: (r[3] or []) for r in meta}

        # Filtros de sesión EN ORIGEN, igual que las filas anchas del feed
        # (`feed_service._apply_filters`: "the 3 wide rows filter AT SOURCE").
        # Aquí no hay consulta a Qdrant a la que colgar un filtro de payload —los
        # candidatos salen de la tabla de vecinos precalculada— así que el origen es
        # este pool, y `exclude` es la puerta que ya existía para entrar.
        #
        # La diferencia importa: post-filtrando, la fusión gastaba sus 50 puestos en
        # películas que luego se caían y "2010+ y Q>=80 y menos de 90 min" sobrevivía
        # 0 de 50. Excluyendo antes, esos 50 puestos son 50 películas elegibles.
        no_elegibles: set = set()
        sf = session_filters or {}
        if sf:
            years = {r[0]: r[4] for r in meta}
            for t in pool:
                y, q, rt = years.get(t), quality.get(t), runtime.get(t)
                if sf.get("year_min") and (not y or y < sf["year_min"]):
                    no_elegibles.add(t)
                elif sf.get("year_max") and (not y or y > sf["year_max"]):
                    no_elegibles.add(t)
                elif sf.get("max_runtime") and (not rt or rt > sf["max_runtime"]):
                    no_elegibles.add(t)
                elif sf.get("min_score") is not None and (not q or q < sf["min_score"]):
                    no_elegibles.add(t)
            logger.info(
                "[group-fusion] filtros en origen: %d de %d candidatos elegibles",
                len(pool) - len(no_elegibles), len(pool),
            )

        ranked = group_fusion.fuse(
            per_member_lists, quality, runtime, directors_of,
            exclude=excluded_ids | no_elegibles, limit=limit,
        )
        if not ranked:
            logger.warning("[group-fusion] fusion produced nothing — falling back")
            return None

        # The ORDER is the recommendation; `score` stays the real mean cosine so the
        # UI keeps showing a similarity it can defend rather than a rank in disguise.
        sims = {}
        vectors = await self._fetch_vectors(ranked)
        if vectors and len(vectors) == len(ranked):
            # Reuse the centroids the caller already built — refetching each
            # member's 50 vectors here cost one Qdrant round trip per member for
            # a number that is only ever displayed.
            by_name = {u["username"]: u["vector"] for u in (user_data or [])}
            centroids = []
            for m in seeds:
                c = by_name.get(m["username"])
                if c is None:
                    mv = await self._fetch_vectors(m["loved"][:50])
                    if not mv:
                        continue
                    c = np.mean(mv, axis=0)
                centroids.append(c / (np.linalg.norm(c) or 1.0))
            for tid, vec in zip(ranked, vectors):
                v = np.asarray(vec, dtype=np.float32)
                v = v / (np.linalg.norm(v) or 1.0)
                sims[tid] = [float(np.dot(v, c)) for c in centroids]

        logger.info("[group-fusion] %d members, %d seeds, pool %d -> %d films",
                    len(seeds), len(wanted), len(pool), len(ranked))
        results = []
        for tid in ranked:
            member_sims = sims.get(tid) or []
            results.append({
                "tmdb_id": tid,
                "score": float(np.mean(member_sims)) if member_sims else 0.0,
                "avg_sim": float(np.mean(member_sims)) if member_sims else 0.0,
                "min_sim": float(np.min(member_sims)) if member_sims else 0.0,
                "is_watchlist": watchlist_counts.get(tid, 0) > 0,
                # Per-member COSINE, same contract as the centroid path. The
                # ranking mass that actually put the film here would be more
                # honest, but group-vibe-picker.tsx derives three things from
                # this field — the predict column, its sort, and the agreement
                # indicator (`1 - (max - min)`), which reads ~0 the moment the
                # values are a normalised share instead of a similarity. Changing
                # the meaning needs the frontend in the same commit.
                "contributors": [
                    {"username": m["username"], "score": float(max(0.0, s))}
                    for m, s in zip(seeds, member_sims)
                ],
            })
        return results

    async def _fetch_vectors(self, tmdb_ids: List[int]) -> List[np.ndarray]:
        """Fetch Qdrant dense vectors as numpy arrays (wraps batch retriever)."""
        vec_map = await self.qdrant.get_vectors_batch(tmdb_ids)
        return [np.array(v) for v in vec_map.values()]

    async def _maybe_fetch_likes_centroid(self, username: str) -> Optional[np.ndarray]:
        """B-38: build a centroid from `/{user}/likes/films/` for the
        RSS-only guest branch of group-sync.

        Gated by a 6h Redis lock (`groupsync:likes_scraped:{username}`) so
        a single bad actor cannot trigger repeated scrapes by re-hitting
        `/api/rss/group/vibe`. The computed centroid itself is cached
        (`groupsync:likes_vector:{username}`) with the same TTL — within
        the lock window, subsequent group-sync calls hit Redis only.

        Failures (network, no likes, no resolvable slugs, all films missing
        from Qdrant) return None — caller treats that as "no enrichment",
        never as a hard error.
        """
        import json as _json
        import os
        from services.cache_service import get_shared_redis
        from services.scraper_service import ScraperService

        r = get_shared_redis(os.getenv("REDIS_URL", "redis://redis:6379"))
        cache_key = f"groupsync:likes_vector:{username}"
        lock_key = f"groupsync:likes_scraped:{username}"
        ttl_s = 6 * 60 * 60

        try:
            cached = await r.get(cache_key)
            if cached:
                try:
                    arr = np.array(_json.loads(cached), dtype=np.float32)
                    if arr.size:
                        logger.info(f"[GroupSync B-38] likes-centroid cache hit for {username}")
                        return arr
                except Exception:
                    pass  # corrupt cache — fall through to rebuild

            # Lock present but no usable cache → a previous scrape failed,
            # don't retry until the lock TTL expires.
            if await r.get(lock_key):
                logger.info(f"[GroupSync B-38] {username} under cooldown, skipping likes scrape")
                return None

            # Take the lock first so concurrent group-sync calls don't both
            # scrape. NX makes the SET atomic.
            await r.set(lock_key, "1", ex=ttl_s, nx=True)

            scraper = ScraperService()
            tmdb_ids: List[int] = []
            try:
                likes = await scraper.scrape_user_likes(username, max_pages=10)
                if not likes:
                    logger.info(f"[GroupSync B-38] no likes scraped for {username}")
                    return None
                for it in likes[:50]:
                    slug = it.get("film_slug")
                    if not slug:
                        continue
                    tid = await scraper.get_tmdb_id(slug)
                    if tid is not None:
                        tmdb_ids.append(tid)
                    if len(tmdb_ids) >= 50:
                        break
            finally:
                await scraper.close()

            if not tmdb_ids:
                logger.info(f"[GroupSync B-38] no likes resolved to tmdb_ids for {username}")
                return None

            vectors = await self._fetch_vectors(tmdb_ids)
            if not vectors:
                logger.info(f"[GroupSync B-38] no Qdrant vectors for {username}'s likes")
                return None

            centroid = np.mean(vectors, axis=0)
            norm = float(np.linalg.norm(centroid))
            if norm == 0:
                return None
            centroid = (centroid / norm).astype(np.float32)

            try:
                await r.set(cache_key, _json.dumps(centroid.tolist()), ex=ttl_s)
            except Exception as e:
                logger.warning(f"[GroupSync B-38] cache write failed for {username}: {e}")

            logger.info(
                f"[GroupSync B-38] likes centroid built for {username} from {len(tmdb_ids)} films "
                f"({len(vectors)} vectors hit)"
            )
            return centroid

        except Exception as e:
            logger.warning(f"[GroupSync B-38] likes enrichment failed for {username}: {e}")
            return None
