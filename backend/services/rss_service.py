"""
RSS Service for syncing Letterboxd data and calculating group vibes
"""
import asyncio
import feedparser
import httpx
import logging
from datetime import datetime
from typing import List, Dict, Optional
from sqlalchemy.orm import Session
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy import case, select, func, or_
import numpy as np
from bs4 import BeautifulSoup

from models.database import User, Movie, UserRating
from services.tmdb_client import TMDBClient
from services.qdrant_service import QdrantService
from services.omdb_client import OMDbClient
from services.data_processor import DataProcessor
from services.embedding_service import EmbeddingService

from services.movie_service import MovieService
from services.scraper_service import letterboxd_queue
from utils.scoring import normalize_film_similarity_score

logger = logging.getLogger(__name__)


def rss_watch_count_should_bump(rewatch: bool, incoming_date, existing_date) -> bool:
    """Bump watch_count only on a rewatch with a strictly newer watched_date (idempotent sync)."""
    if not rewatch:
        return False
    if existing_date is None:
        return True
    return incoming_date is not None and incoming_date > existing_date


def _entry_review(entry) -> Optional[str]:
    """The reader's words. An entry without a review carries a "Watched on ..." line in the same field."""
    if not entry.get("id", "").startswith("letterboxd-review-"):
        return None
    soup = BeautifulSoup(entry.get("summary", ""), "html.parser")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    paragraphs = (p.get_text().strip() for p in soup.find_all("p"))
    return DataProcessor._review("\n\n".join(p for p in paragraphs if p))


def rss_rating_upsert(user_id: int, movie_id: int, item: Dict, rewatch_flag: bool):
    """Upsert one RSS diary entry; only overwrites rating/like/review when latest viewing, never blanks fields."""
    incoming = insert(UserRating).excluded
    is_latest = or_(UserRating.watched_date.is_(None), incoming.watched_date >= UserRating.watched_date)
    # None = the source did not say, and what a source does not carry never erases.
    liked = item.get('is_liked')
    return insert(UserRating).values(
        user_id=user_id, movie_id=movie_id, rating=item.get('rating'),
        is_watched=True, is_liked=bool(liked),
        watched_date=item.get('watched_date'), review=item.get('review'),
        watch_count=1, source="letterboxd",
    ).on_conflict_do_update(
        index_elements=["user_id", "movie_id"],
        set_={
            "rating": case((is_latest, func.coalesce(incoming.rating, UserRating.rating)), else_=UserRating.rating),
            "is_watched": True,
            **({} if liked is None else {
                "is_liked": case((is_latest, incoming.is_liked), else_=UserRating.is_liked)}),
            "watched_date": func.greatest(incoming.watched_date, UserRating.watched_date),
            "review": case((is_latest, func.coalesce(incoming.review, UserRating.review)), else_=UserRating.review),
            "watch_count": func.coalesce(UserRating.watch_count, 1) + (1 if rewatch_flag else 0),
            "source": "letterboxd",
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
        self.db = db
        self.tmdb = tmdb
        self.omdb = omdb
        self.qdrant = qdrant
        self.embedding_service = embedding_service
        self._groq_client = None
        self._groq_client_init = False
        self._movie_service = None

    @property
    def groq_client(self):
        if not self._groq_client_init:
            from services.upload_pipeline import create_async_llm_client

            self._groq_client = create_async_llm_client()
            self._groq_client_init = True
        return self._groq_client

    @groq_client.setter
    def groq_client(self, value) -> None:
        self._groq_client = value
        self._groq_client_init = True

    @property
    def movie_service(self) -> MovieService:
        if self._movie_service is None:
            self._movie_service = MovieService(self.db, tmdb=self.tmdb, groq_client=self.groq_client)
        return self._movie_service

    @movie_service.setter
    def movie_service(self, value) -> None:
        self._movie_service = value

    async def aclose(self) -> None:
        """Close owned HTTP/LLM clients so request handlers never leak connections."""
        if self._movie_service is not None:
            try:
                await self._movie_service.close()
            except Exception:
                pass
        if self._groq_client is not None:
            try:
                await self._groq_client.close()
            except Exception:
                pass

    async def fetch_user_rss(self, username: str) -> List[Dict]:
        """
        Fetch and parse Letterboxd RSS feed for a user
        Returns a list of watched movies with metadata
        """
        url = f"https://letterboxd.com/{username}/rss/"
        logger.info(f"Fetching RSS feed for {username}: {url}")

        # Timed httpx fetch + executor parse (feedparser URL fetch blocks without timeout).
        if not await letterboxd_queue.turn():
            return []
        try:
            async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
                resp = await client.get(url, headers={"User-Agent": "VectorBox/1.0 (+rss-sync)"})
                letterboxd_queue.answered(resp.status_code)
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
            raw_year = getattr(entry, "letterboxd_filmyear", None)
            try:
                parsed_year = int(raw_year) if raw_year not in (None, "") else None
            except (ValueError, TypeError):
                parsed_year = None
            from services.csv_parser import CSVParser
            canonical_uri = CSVParser.normalize_letterboxd_uri(getattr(entry, "link", None))
            item = {
                'title': entry.letterboxd_filmtitle,
                'year': parsed_year,
                'uri': canonical_uri,
                'watched_date': None,
                'rating': None,
                'rewatch': False,
                'is_liked': None,
                'review': _entry_review(entry),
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

            # The heart is <letterboxd:memberLike>Yes|No</letterboxd:memberLike>
            if hasattr(entry, 'letterboxd_memberlike'):
                item['is_liked'] = entry.letterboxd_memberlike == 'Yes'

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
        """Fetch the reader's RSS feed and store it."""
        return await self.sync_items(await self.fetch_user_rss(username), user_id)

    async def sync_items(self, items: List[Dict], user_id: int) -> Dict:
        """Store viewings: a film we lack is created from TMDB, then the reader's row is upserted."""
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

        async def _attach_uri_and_enrich(m: Movie, uri: str) -> None:
            if not m.letterboxd_uri:
                m.letterboxd_uri = uri
                try:
                    await self.db.commit()
                except Exception as e:
                    await self.db.rollback()
                    logger.error(f"DB commit failed updating letterboxd_uri: {e}")
                    raise
            await _maybe_enrich(m)

        known_movie_ids = {m.id for m in (*movies_by_tmdb.values(), *movies_by_uri.values())}

        existing_ratings_by_movie_id: Dict[int, "UserRating"] = {}
        if known_movie_ids:
            _er_result = await self.db.execute(
                select(UserRating).where(
                    UserRating.user_id == user_id,
                    UserRating.movie_id.in_(list(known_movie_ids))
                )
            )
            existing_ratings_by_movie_id = {ur.movie_id: ur for ur in _er_result.scalars().all()}

        for item in items:
            stats["processed"] += 1
            try:
                movie = None

                # 1. Try matching by TMDB ID (most accurate)
                if item.get('tmdb_id'):
                    movie = movies_by_tmdb.get(item['tmdb_id'])
                    if movie:
                        await _attach_uri_and_enrich(movie, item['uri'])

                # 2. Fallback: Try matching by Letterboxd URI
                if not movie:
                    movie = movies_by_uri.get(item['uri'])
                    if movie:
                        logger.info(f"Found movie by URI: {movie.title}")
                        await _maybe_enrich(movie)

                # 3. Fallback: Try Title + Year (only if no TMDB ID was provided)
                if not movie and item['year'] and not item.get('tmdb_id'):
                    stmt = select(Movie).where(
                        Movie.title == item['title'],
                        Movie.year == item['year']
                    )
                    result = await self.db.execute(stmt)
                    matches = result.scalars().all()
                    movie = matches[0] if len(matches) == 1 else None
                    if movie:
                        logger.info(f"Found movie by Title+Year: {movie.title}")
                        await _attach_uri_and_enrich(movie, item['uri'])
                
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
            except Exception as e:
                logger.error(f"Error processing item {item.get('title')}: {e}")
                stats["errors"] += 1
                await self.db.rollback()
                
        return stats

    @staticmethod
    def _discoverable_filter(requester_user_id: Optional[int]):
        if requester_user_id is not None:
            return or_(User.group_discoverable.is_(True), User.id == requester_user_id)
        return User.group_discoverable.is_(True)

    async def _collect_member_profile(
        self,
        username: str,
        sources: Optional[Dict[str, str]],
        *,
        db_user: Optional[User] = None,
        requester_user_id: Optional[int] = None,
    ) -> Optional[Dict]:
        """Load one member's taste vector, loved seeds, watchlist IDs, and excluded IDs."""
        from services.user_library import get_watched_tmdb_ids, get_watchlist_tmdb_ids

        user = db_user
        if user is None and (sources or {}).get(username) != "letterboxd":
            user = (
                await self.db.execute(
                    select(User).where(
                        User.username == username,
                        User.is_anonymous.is_(False),
                        self._discoverable_filter(requester_user_id),
                    )
                )
            ).scalar_one_or_none()

        if user:
            loved_ids = list((await self.db.execute(
                select(Movie.tmdb_id).join(UserRating)
                .where(
                    UserRating.user_id == user.id,
                    or_(UserRating.rating >= 4.0, UserRating.is_liked.is_(True)),
                )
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
                "status": "ok" if loved_ids else "low_data",
            }

        return await self._collect_guest_rss_only(username)

    async def _guest_films(self, username: str) -> List[Dict]:
        """A guest's latest films, asked of Letterboxd once an hour: every filter tried in a group asked again."""
        import json as _json
        from services.cache_service import get_shared_redis

        redis, key = get_shared_redis(), f"groupsync:rss:{username.lower()}"
        try:
            if (cached := await redis.get(key)) is not None:
                return _json.loads(cached)
        except Exception as e:
            logger.warning(f"[GroupSync] guest cache unread for {username}: {e}")
        films = [{"tmdb_id": i.get("tmdb_id"), "rating": i.get("rating")} for i in await self.fetch_user_rss(username)]
        try:
            await redis.set(key, _json.dumps(films), ex=3600 if films else 300)
        except Exception as e:
            logger.warning(f"[GroupSync] guest cache unwritten for {username}: {e}")
        return films

    async def _collect_guest_rss_only(self, username: str) -> Optional[Dict]:
        """Network-only guest RSS collector (safe for parallel asyncio.gather)."""
        try:
            items = await self._guest_films(username)
            if not items:
                return None
            target_items = items[:50]
            rated = [i for i in target_items if i.get("rating") is not None]
            if len(rated) >= 10:
                liked = [i for i in rated if i["rating"] >= 3.5]
                if len(liked) >= 5:
                    target_items = liked
                else:
                    target_items = [i for i in target_items if i.get("rating") is None or i["rating"] >= 3.0]
            else:
                target_items = [i for i in target_items if i.get("rating") is None or i["rating"] >= 3.0]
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
                "status": "ok" if tmdb_ids else "low_data",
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
        member_statuses: Optional[Dict[str, str]] = None,
        requester_user_id: Optional[int] = None,
    ) -> List[Dict]:
        """Group Vibe: fuse per-member ranked lists when neighbor table exists, else centroid fallback."""
        user_data: List[Dict] = []
        member_seeds: List[Dict] = []
        watchlist_candidates: set = set()
        watchlist_counts: Dict[int, int] = {}
        excluded_ids: set = set()

        db_lookup_names = [u for u in usernames if (sources or {}).get(u) != "letterboxd"]
        db_users: Dict[str, User] = {}
        if db_lookup_names:
            rows = (
                await self.db.execute(
                    select(User).where(
                        User.username.in_(db_lookup_names),
                        User.is_anonymous.is_(False),
                        self._discoverable_filter(requester_user_id),
                    )
                )
            ).scalars().all()
            db_users = {u.username: u for u in rows}

        profiles: Dict[str, Optional[Dict]] = {}
        guest_names: List[str] = []
        for username in usernames:
            if username in db_users:
                profiles[username] = await self._collect_member_profile(
                    username,
                    sources,
                    db_user=db_users[username],
                    requester_user_id=requester_user_id,
                )
            else:
                guest_names.append(username)

        if guest_names:
            guest_results = await asyncio.gather(*[self._collect_guest_rss_only(u) for u in guest_names])
            for u, prof in zip(guest_names, guest_results):
                profiles[u] = prof

        valid_members = 0
        for username in usernames:
            profile = profiles.get(username)
            if not profile:
                if member_statuses is not None:
                    member_statuses[username] = "unavailable"
                continue
            status = profile.get("status", "ok")
            if member_statuses is not None:
                member_statuses[username] = status
            if profile["loved"] or profile["vector"] is not None:
                valid_members += 1
            member_seeds.append({
                "username": username,
                "loved": profile["loved"],
                "user_id": profile["user_id"],
                "watchlist": profile["watchlist"],
            })
            watchlist_candidates.update(profile["watchlist"])
            for wid in profile["watchlist"]:
                watchlist_counts[wid] = watchlist_counts.get(wid, 0) + 1
            excluded_ids.update(profile["excluded"])
            if profile["vector"] is not None:
                user_data.append({"username": username, "vector": profile["vector"]})

        if valid_members < 2 or not user_data:
            return []

        fused = await self._fused_group_recommendations(
            member_seeds, excluded_ids, limit=limit, session_filters=session_filters, focus=focus,
        )
        if fused is not None:
            return await self._with_member_match(fused, member_seeds)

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

            by_member = {
                u["username"]: float(np.dot(vec, u["vector"]) / (vnorm * (np.linalg.norm(u["vector"]) or 1.0)))
                for u in user_data
            }
            avg_sim = float(np.mean(list(by_member.values())))
            min_sim = min(by_member.values())
            focus_sim = max(0.0, by_member[focus]) if focus in by_member else None
            final_score = focus_sim if focus_sim is not None else avg_sim
            wl_bonus = 0.03 if focus_sim is not None else 0.06
            if min_sim < 0.65:
                final_score *= 0.5
            if watchlist_counts.get(tmdb_id, 0) >= 2:
                final_score += wl_bonus

            scored_results.append((final_score, tmdb_id))

        scored_results.sort(key=lambda x: x[0], reverse=True)
        return await self._with_member_match([tid for _, tid in scored_results[:limit]], member_seeds)

    async def _with_member_match(self, ranked: List[int], member_seeds: List[Dict]) -> List[Dict]:
        """How close each ranked film is to the closest film every member loved, 60..99 like "more like this".

        Not to the member's average: random good films sit at 0.71 of it and the recommended ones at 0.73
        (2026-12-23), so that figure said the same about any film.
        """
        loved = {m["username"]: m["loved"] for m in member_seeds if m.get("loved")}
        vecs = await self._fetch_vectors_map(sorted(set(ranked).union(*loved.values())))
        vecs = {tid: v / n for tid, v in vecs.items() if (n := float(np.linalg.norm(v))) > 0}
        matrices = {name: np.asarray([vecs[t] for t in ids if t in vecs], dtype=np.float32) for name, ids in loved.items()}
        results = []
        for tid in ranked:
            contributors = [
                {"username": name, "score": round(normalize_film_similarity_score(float((mat @ vecs[tid]).max())))}
                for name, mat in matrices.items() if tid in vecs and len(mat)
            ]
            results.append({
                "tmdb_id": tid,
                "score": round(sum(c["score"] for c in contributors) / len(contributors)) if contributors else None,
                "contributors": contributors,
            })
        return results

    ATTR_CAP = 30

    async def _fused_group_recommendations(
        self, member_seeds: List[Dict], excluded_ids: set,
        limit: int = 50, session_filters: Optional[Dict] = None,
        focus: Optional[str] = None,
    ) -> Optional[List[int]]:
        """Fuse per-member ranked lists via Redis neighbour table (returns None to fall back to centroid)."""
        import json as _json
        import os as _os
        from services.cache_service import get_shared_redis
        from services import group_fusion

        NEIGHBOUR_KEY, META_KEY = "knn:v1:{}", "knn:v1:meta"
        seeds = [m for m in member_seeds if m.get("loved")]
        if len(seeds) < 2:
            return None
        redis = get_shared_redis(_os.getenv("REDIS_URL", "redis://redis:6379"))
        if not await redis.get(META_KEY):
            logger.warning("[group-fusion] neighbour table missing — falling back to centroid")
            return None
        wanted = sorted({t for m in seeds for t in m["loved"]})
        raw = await redis.mget([NEIGHBOUR_KEY.format(t) for t in wanted])
        neighbours = {t: _json.loads(v) for t, v in zip(wanted, raw) if v}
        if not neighbours:
            return None

        rows = (await self.db.execute(select(Movie.tmdb_id, Movie.directors, Movie.keywords).where(Movie.tmdb_id.in_(wanted)))).all()
        by_film = {r[0]: (r[1] or [], r[2] or []) for r in rows}
        per_member_attrs, all_dirs, all_keys = [], set(), set()
        for m in seeds:
            dcount, kcount = {}, {}
            for t in m["loved"]:
                d, k = by_film.get(t, ([], []))
                for x in d: dcount[x] = dcount.get(x, 0) + 1
                for x in k: kcount[x] = kcount.get(x, 0) + 1
            # Cap attributes per member so frequent keywords don't scan the full catalogue.
            dirs = dict(sorted(((x, c) for x, c in dcount.items() if c >= 2), key=lambda kv: -kv[1])[:self.ATTR_CAP])
            keys = dict(sorted(((x, c) for x, c in kcount.items() if c >= 3), key=lambda kv: -kv[1])[:self.ATTR_CAP])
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
            watchlist = m.get("watchlist")
            if watchlist is None:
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

        # Apply session filters at source before fusion so top slots stay eligible.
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

        member_weights = [2.0 if (focus and m["username"] == focus) else 1.0 for m in seeds]
        ranked = group_fusion.fuse(
            per_member_lists, quality, runtime, directors_of,
            exclude=excluded_ids | no_elegibles, limit=limit,
            member_weights=member_weights,
        )
        if not ranked:
            logger.warning("[group-fusion] fusion produced nothing — falling back")
            return None

        logger.info("[group-fusion] %d members, %d seeds, pool %d -> %d films",
                    len(seeds), len(wanted), len(pool), len(ranked))
        return ranked

    async def _fetch_vectors_map(self, tmdb_ids: List[int]) -> Dict[int, np.ndarray]:
        """Fetch Qdrant dense vectors keyed by tmdb_id to preserve exact caller ordering."""
        vec_map = await self.qdrant.get_vectors_batch(tmdb_ids)
        return {int(k): np.asarray(v, dtype=np.float32) for k, v in vec_map.items() if v is not None}

    async def _fetch_vectors(self, tmdb_ids: List[int]) -> List[np.ndarray]:
        """Fetch Qdrant dense vectors as numpy arrays (wraps batch retriever)."""
        return list((await self._fetch_vectors_map(tmdb_ids)).values())

    _LIKES_BG_TASKS: set = set()
    _LIKES_SEMAPHORE = asyncio.Semaphore(2)

    @staticmethod
    async def _warm_likes_centroid_bg(username: str, cache_key: str, ttl_s: int, qdrant: QdrantService) -> None:
        """Background likes scraper so group HTTP requests never block on a page and its 50 slugs.

        Static method on purpose: never captures `self` or a request-scoped DB session.
        """
        import json as _json
        import os
        from services.cache_service import get_shared_redis
        from services.scraper_service import ScraperService

        async with RSSService._LIKES_SEMAPHORE:
            scraper = ScraperService()
            tmdb_ids: List[int] = []
            try:
                likes = await scraper.scrape_user_likes(username)
                if not likes:
                    logger.info(f"[GroupSync B-38] no likes scraped for {username}")
                    return
                for it in likes[:50]:
                    slug = it.get("film_slug")
                    if not slug:
                        continue
                    tid = await scraper.get_tmdb_id(slug, it.get("title"), it.get("year"))
                    if tid is not None:
                        tmdb_ids.append(tid)
                    if len(tmdb_ids) >= 50:
                        break
                if not tmdb_ids:
                    logger.info(f"[GroupSync B-38] no likes resolved to tmdb_ids for {username}")
                    return
                vec_map = await qdrant.get_vectors_batch(tmdb_ids) if qdrant else {}
                vectors = [np.asarray(v, dtype=np.float32) for v in vec_map.values() if v is not None]
                if not vectors:
                    logger.info(f"[GroupSync B-38] no Qdrant vectors for {username}'s likes")
                    return
                centroid = np.mean(vectors, axis=0)
                norm = float(np.linalg.norm(centroid))
                if norm == 0:
                    return
                centroid = (centroid / norm).astype(np.float32)
                r = get_shared_redis(os.getenv("REDIS_URL", "redis://redis:6379"))
                await r.set(cache_key, _json.dumps(centroid.tolist()), ex=ttl_s)
                logger.info(
                    f"[GroupSync B-38] likes centroid cached for {username} from {len(tmdb_ids)} films "
                    f"({len(vectors)} vectors hit)"
                )
            except Exception as e:
                logger.warning(f"[GroupSync B-38] background likes enrichment failed for {username}: {e}")
            finally:
                await scraper.close()

    async def _maybe_fetch_likes_centroid(self, username: str) -> Optional[np.ndarray]:
        """Return cached likes centroid immediately; on cold miss schedule background scrape."""
        import json as _json
        import os
        from services.cache_service import get_shared_redis

        r = get_shared_redis(os.getenv("REDIS_URL", "redis://redis:6379"))
        key_user = username.lower()
        cache_key = f"groupsync:likes_vector:{key_user}"
        lock_key = f"groupsync:likes_scraped:{key_user}"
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
                    pass

            if not await r.set(lock_key, "1", ex=ttl_s, nx=True):
                return None

            task = asyncio.create_task(
                RSSService._warm_likes_centroid_bg(username, cache_key, ttl_s, self.qdrant)
            )
            self._LIKES_BG_TASKS.add(task)
            task.add_done_callback(self._LIKES_BG_TASKS.discard)
            return None
        except Exception as e:
            logger.warning(f"[GroupSync B-38] likes enrichment failed for {username}: {e}")
            return None
