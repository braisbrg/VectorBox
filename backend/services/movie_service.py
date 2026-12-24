"""Movie ingestion, lookup, and self-healing enrichment service."""
import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional
from weakref import WeakValueDictionary

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import Movie
from models.external_schemas import qdrant_payload
from services.embedding_service import EmbeddingService
from services.movie_factory import MovieFactory, extract_release_dates_map
from services.omdb_client import OMDbClient
from services.provider_service import ProviderService
from services.qdrant_service import QdrantService
from services.tmdb_client import TMDBClient

logger = logging.getLogger(__name__)
_enriching_now: set[int] = set()
_ingesting: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()


class MovieService:
    def __init__(self, db: AsyncSession, tmdb: TMDBClient = None, groq_client=None):
        self.db = db
        self._owns_tmdb = tmdb is None
        self.tmdb = tmdb or TMDBClient()
        self._groq_client = groq_client
        self._qdrant = self._embedding = self._omdb = self._provider_service = self._factory = None

    @property
    def qdrant(self) -> QdrantService:
        if self._qdrant is None:
            self._qdrant = QdrantService()
        return self._qdrant

    @property
    def embedding(self) -> EmbeddingService:
        if self._embedding is None:
            self._embedding = EmbeddingService()
        return self._embedding

    @property
    def omdb(self) -> OMDbClient:
        if self._omdb is None:
            self._omdb = OMDbClient()
        return self._omdb

    @property
    def provider_service(self) -> ProviderService:
        if self._provider_service is None:
            self._provider_service = ProviderService(self.db, self.tmdb)
        return self._provider_service

    @property
    def factory(self) -> MovieFactory:
        if self._factory is None:
            self._factory = MovieFactory(self.tmdb, self.omdb, self.embedding, groq_client=self._groq_client)
        return self._factory

    async def get_or_create_movie(self, tmdb_id: int, letterboxd_uri: Optional[str] = None) -> Optional[Movie]:
        """Retrieve a movie from PG or ingest it from TMDB/OMDb if missing."""
        stmt = select(Movie).where(Movie.tmdb_id == tmdb_id)
        movie = (await self.db.execute(stmt)).scalar_one_or_none()
        if movie:
            if letterboxd_uri and not movie.letterboxd_uri:
                movie.letterboxd_uri = letterboxd_uri
                try:
                    await self.db.commit()
                except Exception:
                    await self.db.rollback()
                    raise
            return movie
        movie = await self.ingest_movie(tmdb_id, letterboxd_uri)
        if movie is None:
            movie = (await self.db.execute(stmt)).scalar_one_or_none()
        return movie

    async def ingest_movie(self, tmdb_id: int, letterboxd_uri: Optional[str] = None, skip_qdrant: bool = False) -> Optional[Movie]:
        """Build, validate non-adult, upsert Qdrant FIRST, then commit PG.

        One at a time per film: two feeds missing the same one paid TMDB, OMDb and the LLM twice,
        and the second insert broke on the first.
        """
        lock = _ingesting.setdefault(tmdb_id, asyncio.Lock())
        waited = lock.locked()
        async with lock:
            if waited and (held := (await self.db.execute(select(Movie).where(Movie.tmdb_id == tmdb_id))).scalar_one_or_none()):
                return held
            return await self._ingest(tmdb_id, letterboxd_uri, skip_qdrant)

    async def _ingest(self, tmdb_id: int, letterboxd_uri: Optional[str], skip_qdrant: bool) -> Optional[Movie]:
        try:
            movie, point, providers_raw = await self.factory.build_movie(tmdb_id, letterboxd_uri)
            if not movie:
                return None
            if movie.is_adult:
                logger.warning(f"Rejected adult TMDB title at ingest: tmdb_id={tmdb_id}")
                return None
            # Upsert Qdrant before PG commit so a vector failure aborts ingest atomically.
            if not skip_qdrant and point:
                await self.qdrant.upsert_batch([point])
            self.db.add(movie)
            try:
                await self.db.commit()
                await self.db.refresh(movie)
            except Exception as e:
                await self.db.rollback()
                logger.error(f"DB commit failed ingesting new movie: {e}")
                raise
            if providers_raw:
                providers_list = [p for kind in ("flatrate", "free") for p in providers_raw.get(kind) or ()]
                if providers_list:
                    await self.provider_service.save_providers(movie.id, "ES", providers_list)
            return movie
        except Exception as e:
            await self.db.rollback()
            logger.error(f"Failed to ingest movie tmdb_id={tmdb_id}: {e}", exc_info=True)
            return None

    async def _upsert_movie_embedding(self, movie: Movie, keywords: list, text_override: Optional[str]) -> None:
        loop = asyncio.get_running_loop()
        vector = await loop.run_in_executor(
            None,
            lambda: self.embedding.generate_embedding(
                {"title": movie.title, "overview": movie.overview, "genres": movie.genres, "keywords": keywords},
                text_override=text_override,
            ),
        )
        await self.qdrant.upsert_movie_vector(movie_id=movie.tmdb_id, vector=vector.tolist(), metadata=qdrant_payload(movie))

    async def ensure_vector_exists(self, movie: Movie) -> bool:
        """Idempotently ensure a Qdrant vector exists, preferring `cinematic_description`."""
        try:
            if await self.qdrant.get_vector(movie.tmdb_id):
                return True
            keywords = await self.tmdb.get_movie_keywords(movie.tmdb_id)
            text_override = movie.cinematic_description or None
            await self._upsert_movie_embedding(movie, keywords, text_override=text_override)
            return True
        except Exception as e:
            logger.error(f"Failed to repair vector for {movie.title}: {e}")
            return False

    async def enrich_movie(self, movie: Movie, skip_qdrant: bool = False, force: bool = False) -> bool:
        """Self-heal missing OMDb/VBS, keywords, release dates, and optionally Qdrant vector."""
        if movie.tmdb_id in _enriching_now:
            return False
        _enriching_now.add(movie.tmdb_id)
        try:
            changed = attempted_lookup = False
            details = None
            if movie.vectorbox_score is None or movie.imdb_id is None or movie.imdb_rating is None or force:
                details = await self.tmdb.get_movie_details(movie.tmdb_id)
                attempted_lookup = details is not None
                imdb_id = ((details or {}).get("imdb_id") or "").strip() or None
                if imdb_id:
                    omdb_data = await self.omdb.fetch_movie_data(imdb_id)
                    movie.imdb_id = imdb_id
                    if details.get("vote_count") is not None:
                        movie.vote_count = details["vote_count"]
                    if details.get("vote_average") is not None:
                        movie.vote_average = details["vote_average"]
                    if omdb_data:
                        live = self.omdb.calculate_vectorbox_score(omdb_data, None).breakdown
                        if live.imdb is not None:
                            movie.imdb_rating = live.imdb
                        if live.meta is not None:
                            movie.metacritic_rating = live.meta
                        votes = (omdb_data.imdbVotes or "").replace(",", "").strip()
                        if votes.isdigit():
                            movie.imdb_vote_count = int(votes)
                    if (score := self.omdb.score_row(movie).score) is not None:
                        movie.vectorbox_score = score
                    changed = True

            if movie.keywords is None:
                movie.keywords = (await self.tmdb.get_movie_keywords(movie.tmdb_id)) or []
                changed = True

            if movie.release_dates is None:
                details = details or await self.tmdb.get_movie_details(movie.tmdb_id)
                movie.release_dates = extract_release_dates_map(details)
                changed = True

            if changed or attempted_lookup:
                movie.last_enriched = datetime.now(timezone.utc).replace(tzinfo=None)
                try:
                    await self.db.commit()
                except Exception:
                    await self.db.rollback()
                    raise

            if changed:
                if not skip_qdrant:
                    text_override = movie.cinematic_description or None
                    await self._upsert_movie_embedding(movie, movie.keywords or [], text_override=text_override)
                return True
            return await self.ensure_vector_exists(movie) if not skip_qdrant else False
        except Exception as e:
            logger.error(f"Failed to enrich movie {movie.title}: {e}")
            return False
        finally:
            _enriching_now.discard(movie.tmdb_id)

    async def close(self):
        if self._owns_tmdb:
            await self.tmdb.aclose()
        if self._omdb is not None:
            await self._omdb.close()
        if self._qdrant is not None:
            await self._qdrant.aclose()
