"""Persistent PostgreSQL cache for streaming availability providers."""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Set

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from models.database import Movie, MovieAvailability
from services.tmdb_client import TMDBClient
from utils.countries import normalize_country_code

logger = logging.getLogger(__name__)
_PROVIDER_REFRESH_SEM = asyncio.Semaphore(4)
_INFLIGHT_REFRESHES: Set[tuple[int, str]] = set()
_BG_TASKS: Set[asyncio.Task] = set()


def es_ruido(nombre: str | None) -> bool:
    """Filter redundant 'with Ads' tiers and paid add-on 'Amazon Channel' entries."""
    n = (nombre or "").lower()
    return "amazon channel" in n or "with ads" in n


def provider_names(providers: Optional[List[Dict]]) -> List[str]:
    """Names to show, in TMDB's order: noise out, and no "Movistar Plus+ Ficción Total" beside "Movistar Plus+"."""
    names = list(dict.fromkeys(p["provider_name"] for p in providers or [] if p.get("provider_name") and not es_ruido(p["provider_name"])))
    return [n for n in names if not any(n.startswith(f"{other} ") for other in names)]


class ProviderService:
    CACHE_DURATION_DAYS = 7

    def __init__(self, db: AsyncSession, tmdb: TMDBClient):
        self.db = db
        self.tmdb = tmdb

    @staticmethod
    def _clean_providers(items: List[Dict]) -> List[Dict]:
        return list({
            p["provider_id"]: {"provider_id": p["provider_id"], "provider_name": p["provider_name"]}
            for p in items if not es_ruido(p.get("provider_name"))
        }.values())

    @classmethod
    def _extract_flatrate(cls, providers_data: Dict) -> List[Dict]:
        raw = [p for kind in ("flatrate", "free") for p in providers_data.get(kind) or ()]
        return cls._clean_providers(raw)

    async def _upsert_rows(self, rows: List[Dict]) -> None:
        for start in range(0, len(rows), 500):
            chunk = rows[start : start + 500]
            stmt = insert(MovieAvailability).values(chunk)
            stmt = stmt.on_conflict_do_update(
                index_elements=["movie_id", "country_code"],
                set_={"providers": stmt.excluded.providers, "last_updated": stmt.excluded.last_updated},
            )
            try:
                await self.db.execute(stmt)
                await self.db.commit()
            except Exception as e:
                await self.db.rollback()
                logger.error(f"Failed to upsert providers for {len(chunk)} movies: {e}")
                raise

    @classmethod
    def _schedule_background_refresh(cls, movie_ids: List[int], country_code: str, tmdb: Optional[TMDBClient]) -> None:
        if not movie_ids or tmdb is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        pending = [mid for mid in movie_ids if (mid, country_code) not in _INFLIGHT_REFRESHES][:100]
        if not pending:
            return
        _INFLIGHT_REFRESHES.update((mid, country_code) for mid in pending)

        async def _worker() -> None:
            from config import AsyncSessionLocal
            try:
                async with _PROVIDER_REFRESH_SEM:
                    async with AsyncSessionLocal() as session:
                        await ProviderService(session, tmdb)._fetch_and_upsert_ids(pending, country_code)
            except Exception as e:
                logger.warning("Background provider refresh failed (%s, %d ids): %s", country_code, len(pending), e)
            finally:
                for mid in pending:
                    _INFLIGHT_REFRESHES.discard((mid, country_code))

        task = loop.create_task(_worker())
        _BG_TASKS.add(task)
        task.add_done_callback(_BG_TASKS.discard)

    async def _fetch_and_upsert_ids(self, movie_ids: List[int], country_code: str) -> Dict[int, List[Dict]]:
        if not movie_ids:
            return {}
        movies = (await self.db.execute(select(Movie).options(load_only(Movie.id, Movie.tmdb_id)).where(Movie.id.in_(movie_ids)))).scalars().all()
        await self.db.commit()  # release read locks before external HTTP fan-out
        sem = asyncio.Semaphore(6)

        async def _bounded_fetch(tmdb_id: int):
            async with sem:
                return await self.tmdb.get_watch_providers(tmdb_id, country_code)

        results = await asyncio.gather(*[_bounded_fetch(m.tmdb_id) for m in movies], return_exceptions=True)
        now = datetime.now(timezone.utc)
        rows, fetched = [], {}
        for movie, data in zip(movies, results):
            if isinstance(data, Exception) or data is None:
                continue
            final = self._extract_flatrate(data) if data else []
            fetched[movie.id] = final
            rows.append({"movie_id": movie.id, "country_code": country_code, "providers": final, "last_updated": now})
        if rows:
            try:
                await self._upsert_rows(rows)
            except Exception:
                pass
        return fetched

    async def get_providers(self, movie_id: int, country_code: str = "ES") -> Optional[List[Dict]]:
        """Streaming providers for one movie (stale-while-revalidate). None is "could not find out", not "nowhere"."""
        country_code = normalize_country_code(country_code)
        avail = (await self.db.execute(
            select(MovieAvailability).where(
                MovieAvailability.movie_id == movie_id,
                MovieAvailability.country_code == country_code,
            )
        )).scalar_one_or_none()
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.CACHE_DURATION_DAYS)
        if avail is not None:
            if avail.last_updated is not None and avail.last_updated <= cutoff:
                self._schedule_background_refresh([movie_id], country_code, self.tmdb)
            return avail.providers or []
        return (await self._fetch_and_upsert_ids([movie_id], country_code)).get(movie_id)

    async def get_providers_batch(
        self, movie_ids: List[int], country_code: str = "ES", *, max_live_fetches: int = 20
    ) -> Dict[int, List[Dict]]:
        """Batch lookup with stale-while-revalidate background refresh."""
        if not movie_ids:
            return {}
        movie_ids = list(dict.fromkeys(movie_ids))
        country_code = normalize_country_code(country_code)
        availabilities = (await self.db.execute(
            select(MovieAvailability).where(
                MovieAvailability.movie_id.in_(movie_ids),
                MovieAvailability.country_code == country_code,
            )
        )).scalars().all()
        avail_map = {a.movie_id: a for a in availabilities}
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.CACHE_DURATION_DAYS)
        missing_ids, stale_ids, final_results = [], [], {}
        for mid in movie_ids:
            if avail := avail_map.get(mid):
                final_results[mid] = avail.providers or []
                if avail.last_updated is not None and avail.last_updated <= cutoff:
                    stale_ids.append(mid)
            else:
                missing_ids.append(mid)
        if stale_ids or missing_ids[max_live_fetches:]:
            self._schedule_background_refresh(stale_ids + missing_ids[max_live_fetches:], country_code, self.tmdb)
        if live := missing_ids[:max_live_fetches]:
            final_results.update(await self._fetch_and_upsert_ids(live, country_code))
        return final_results

    async def save_providers(self, movie_id: int, country_code: str, providers_raw: List[Dict]):
        """Persist pre-fetched providers directly without calling TMDB."""
        await self._upsert_rows([{
            "movie_id": movie_id,
            "country_code": normalize_country_code(country_code),
            "providers": self._clean_providers(providers_raw),
            "last_updated": datetime.now(timezone.utc),
        }])
