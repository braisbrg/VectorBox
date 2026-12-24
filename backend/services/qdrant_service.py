"""Qdrant vector database service for semantic search."""
import logging
import math
import os
import time
import traceback
from typing import Dict, List, Optional, Union

from dotenv import load_dotenv
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import (
    Distance, FieldCondition, Filter, HasIdCondition, HnswConfigDiff,
    MatchAny, MatchValue, Modifier, PayloadSchemaType, PointStruct,
    SearchParams, SparseVectorParams, VectorParams,
)

from models.external_schemas import QdrantPayload
from telemetry import get_tracer

load_dotenv()
logger = logging.getLogger(__name__)
_tracer = get_tracer("qdrant")

_last_failure = -math.inf


def _note_failure() -> None:
    global _last_failure
    _last_failure = time.monotonic()


def cache_ttl(seconds: int) -> int:
    """`seconds`, or one minute when Qdrant has just failed to answer.

    Its errors are answered with nothing, so a blink left a reader's taste signal empty for 24 h.
    """
    return min(seconds, 60) if time.monotonic() - _last_failure < 60 else seconds


class QdrantService:
    """Qdrant vector database operations."""

    COLLECTION_NAME = "movies"
    VECTOR_SIZE = 768
    BLOCKBUSTER_MIN_VOTES = 3000
    HIDDEN_GEM_MAX_VOTES = 2500
    HIDDEN_GEM_MIN_RATING = 6.5

    # Shared payload projection for dense and hybrid search callers (avoids TMDB fallback N+1).
    SEARCH_PAYLOAD_FIELDS = [
        "tmdb_id", "title", "year", "vectorbox_score", "vote_count",
        "popularity", "poster_path", "vote_average", "runtime", "genres",
        "overview",
    ]

    FILTER_KEYS = frozenset({
        "include_unenriched", "year_min", "year_max", "genres", "include_genres",
        "min_runtime", "max_runtime", "min_rating", "min_vote_count",
        "max_vote_count", "min_audience_gate", "popularity_vibe", "original_language",
        "include_keywords", "include_tmdb_ids", "exclude_tmdb_ids",
        "production_companies", "min_vectorbox_score", "min_imdb_rating", "min_metacritic",
        "countries", "spoken_languages", "mpaa_ratings", "min_oscar_wins", "exclude_adult", "exclude_shorts_to",
        "mood_gravedad_min", "mood_gravedad_max", "mood_humanidad_min", "mood_humanidad_max",
        "mood_min_votes", "mood_max_votes", "mood_min_vbs",
    })

    def __init__(self):
        self.client = AsyncQdrantClient(url=os.getenv("QDRANT_URL", "http://localhost:6333"))

    async def aclose(self):
        """Close the underlying client (owned instances only; never call on DI singleton)."""
        await self.client.close()

    async def init_collection(self):
        """Initialize the Qdrant collection and idempotent payload indexes."""
        try:
            collection_names = [c.name for c in (await self.client.get_collections()).collections]
            try:
                collection_names += [a.alias_name for a in (await self.client.get_aliases()).aliases]
            except Exception as e:
                logger.warning(f"Could not list Qdrant aliases: {e}")

            if self.COLLECTION_NAME not in collection_names:
                try:
                    await self.client.create_collection(
                        collection_name=self.COLLECTION_NAME,
                        vectors_config=VectorParams(
                            size=self.VECTOR_SIZE,
                            distance=Distance.COSINE,
                            hnsw_config=HnswConfigDiff(m=32, ef_construct=200),
                        ),
                        sparse_vectors_config={"lexical": SparseVectorParams(modifier=Modifier.IDF)},
                    )
                except Exception as e:
                    if "409" not in str(e) and "already exists" not in str(e):
                        raise
            await self.init_payload_indexes()
        except Exception as e:
            logger.error(f"Failed to initialize Qdrant collection: {e}")
            raise

    async def init_payload_indexes(self) -> None:
        """Ensure payload indexes exist for all filtered fields (idempotent)."""
        indexes = [
            ("vectorbox_score", PayloadSchemaType.FLOAT),
            ("vote_count", PayloadSchemaType.INTEGER),
            ("year", PayloadSchemaType.INTEGER),
            ("popularity", PayloadSchemaType.FLOAT),
            ("has_enriched_embedding", PayloadSchemaType.BOOL),
            ("countries", PayloadSchemaType.KEYWORD),
            ("spoken_languages", PayloadSchemaType.KEYWORD),
            ("mpaa_rating", PayloadSchemaType.KEYWORD),
            ("oscar_wins", PayloadSchemaType.INTEGER),
            ("is_adult", PayloadSchemaType.BOOL),
            ("mood_gravedad", PayloadSchemaType.FLOAT),
            ("mood_humanidad", PayloadSchemaType.FLOAT),
            ("genres", PayloadSchemaType.KEYWORD),
            ("runtime", PayloadSchemaType.INTEGER),
            ("vote_average", PayloadSchemaType.FLOAT),
            ("imdb_rating", PayloadSchemaType.FLOAT),
            ("metacritic_rating", PayloadSchemaType.INTEGER),
            ("imdb_vote_count", PayloadSchemaType.INTEGER),
            ("letterboxd_vote_count", PayloadSchemaType.INTEGER),
            ("original_language", PayloadSchemaType.KEYWORD),
            ("keywords", PayloadSchemaType.KEYWORD),
            ("production_companies", PayloadSchemaType.KEYWORD),
        ]
        for field_name, field_schema in indexes:
            try:
                await self.client.create_payload_index(
                    collection_name=self.COLLECTION_NAME,
                    field_name=field_name,
                    field_schema=field_schema,
                )
            except Exception as e:
                if "already exists" not in str(e).lower() and "400" not in str(e):
                    logger.warning(f"Could not create payload index for {field_name}: {e}")

    @staticmethod
    def _with_lexical(point: PointStruct) -> PointStruct:
        """Re-attach sparse `lexical` vector on dense-only writes so upserts never drop it."""
        from services import bm25

        if isinstance(point.vector, dict):
            return point
        sparse = bm25.sparse_from_payload(point.payload or {})
        if sparse is None:
            return point
        return PointStruct(id=point.id, vector={"": point.vector, "lexical": sparse}, payload=point.payload)

    async def upsert_movie_vector(
        self, movie_id: int, vector: List[float], metadata: Union[Dict, QdrantPayload]
    ):
        """Insert or update a movie vector (enforces 768-dim length)."""
        if len(vector) != self.VECTOR_SIZE:
            raise ValueError(f"Vector size mismatch. Expected {self.VECTOR_SIZE}, got {len(vector)}")
        payload = metadata.model_dump(exclude_none=True) if hasattr(metadata, "model_dump") else metadata
        point = self._with_lexical(PointStruct(id=movie_id, vector=vector, payload=payload))
        await self.client.upsert(collection_name=self.COLLECTION_NAME, points=[point])

    async def upsert_batch(self, points: List[PointStruct], check_exists: bool = False):
        """Upsert a batch of points, optionally skipping IDs already present."""
        if not points:
            return
        if check_exists:
            try:
                point_ids = [p.id for p in points]
                existing, _ = await self.client.scroll(
                    collection_name=self.COLLECTION_NAME,
                    scroll_filter=Filter(must=[HasIdCondition(has_id=point_ids)]),
                    limit=len(point_ids),
                    with_payload=False,
                    with_vectors=False,
                )
                existing_ids = {p.id for p in existing}
                points = [p for p in points if p.id not in existing_ids]
                if not points:
                    return
            except Exception as e:
                logger.warning(f"Failed to check existing Qdrant points: {e}")
        await self.client.upsert(
            collection_name=self.COLLECTION_NAME,
            points=[self._with_lexical(p) for p in points],
        )

    async def search_similar(
        self,
        query_vector: List[float],
        limit: int = 20,
        offset: int = 0,
        score_threshold: float = 0.5,
        filters: Optional[Dict] = None,
        with_payload: bool = True,
    ) -> List[Dict]:
        """Vector search with payload filters (enriched gate enabled by default).

        Pass `with_payload=False` when only ids and scores are read: decoding 500 payloads
        costs ten times the search itself.
        """
        if len(query_vector) != self.VECTOR_SIZE:
            raise ValueError("Query vector size mismatch")
        limit = min(limit, 1000)
        filters = filters or {}
        if unknown := set(filters) - self.FILTER_KEYS:
            logger.error("search_similar ignoring unknown filter key(s) %s", sorted(unknown))

        try:
            must_conditions = []
            must_not_conditions = []
            if not filters.get("include_unenriched"):
                must_conditions.append(FieldCondition(key="has_enriched_embedding", match=MatchValue(value=True)))

            if "year_min" in filters and filters["year_min"]:
                must_conditions.append(FieldCondition(key="year", range={"gte": filters["year_min"]}))
            if "year_max" in filters and filters["year_max"]:
                must_conditions.append(FieldCondition(key="year", range={"lte": filters["year_max"]}))
            if "genres" in filters and filters["genres"]:
                must_conditions.append(FieldCondition(key="genres", match=MatchAny(any=filters["genres"])))
            if "include_genres" in filters and filters["include_genres"]:
                must_conditions.append(FieldCondition(key="genres", match=MatchAny(any=filters["include_genres"])))
            if "production_companies" in filters and filters["production_companies"]:
                must_conditions.append(FieldCondition(key="production_companies", match=MatchAny(any=filters["production_companies"])))
            if "min_runtime" in filters and filters["min_runtime"]:
                must_conditions.append(FieldCondition(key="runtime", range={"gte": filters["min_runtime"]}))
            if "max_runtime" in filters and filters["max_runtime"]:
                # gt 0 excludes unknown runtimes (stored as 0).
                must_conditions.append(FieldCondition(key="runtime", range={"gt": 0, "lte": filters["max_runtime"]}))

            if filters.get("exclude_shorts_to"):
                must_not_conditions.append(FieldCondition(key="runtime", range={"gt": 0, "lte": filters["exclude_shorts_to"]}))  # 0 is unknown, not short

            if "popularity_vibe" in filters:
                vibe = filters["popularity_vibe"]
                if vibe == "hidden_gem":
                    must_conditions.append(FieldCondition(key="vote_count", range={"lt": self.HIDDEN_GEM_MAX_VOTES}))
                    must_conditions.append(FieldCondition(key="vote_average", range={"gte": self.HIDDEN_GEM_MIN_RATING}))
                elif vibe == "blockbuster":
                    must_conditions.append(FieldCondition(key="vote_count", range={"gte": self.BLOCKBUSTER_MIN_VOTES}))

            if "exclude_tmdb_ids" in filters and filters["exclude_tmdb_ids"]:
                must_not_conditions.append(HasIdCondition(has_id=filters["exclude_tmdb_ids"]))
            if "include_tmdb_ids" in filters:
                if not filters["include_tmdb_ids"]:
                    return []
                must_conditions.append(HasIdCondition(has_id=filters["include_tmdb_ids"]))

            if "min_vote_count" in filters and filters["min_vote_count"]:
                must_conditions.append(FieldCondition(key="vote_count", range={"gte": filters["min_vote_count"]}))
            if "min_audience_gate" in filters and filters["min_audience_gate"]:
                gate_cfg = filters["min_audience_gate"]
                should_conds = [
                    FieldCondition(key=pkey, range={"gte": gate_cfg[gkey]})
                    for gkey, pkey in (("tmdb", "vote_count"), ("imdb", "imdb_vote_count"), ("letterboxd", "letterboxd_vote_count"))
                    if gate_cfg.get(gkey)
                ]
                if should_conds:
                    must_conditions.append(Filter(should=should_conds))
            if "min_vectorbox_score" in filters and filters["min_vectorbox_score"]:
                must_conditions.append(FieldCondition(key="vectorbox_score", range={"gte": filters["min_vectorbox_score"]}))
            if "max_vote_count" in filters and filters["max_vote_count"]:
                must_conditions.append(FieldCondition(key="vote_count", range={"lte": filters["max_vote_count"]}))

            # Explicit mood checks keep test_qdrant_filter_contract able to inspect each key.
            if filters.get("mood_gravedad_min") is not None:
                must_conditions.append(FieldCondition(key="mood_gravedad", range={"gte": filters["mood_gravedad_min"]}))
            if filters.get("mood_gravedad_max") is not None:
                must_conditions.append(FieldCondition(key="mood_gravedad", range={"lte": filters["mood_gravedad_max"]}))
            if filters.get("mood_humanidad_min") is not None:
                must_conditions.append(FieldCondition(key="mood_humanidad", range={"gte": filters["mood_humanidad_min"]}))
            if filters.get("mood_humanidad_max") is not None:
                must_conditions.append(FieldCondition(key="mood_humanidad", range={"lte": filters["mood_humanidad_max"]}))
            if filters.get("mood_min_votes") is not None:
                must_conditions.append(FieldCondition(key="vote_count", range={"gte": filters["mood_min_votes"]}))
            if filters.get("mood_max_votes") is not None:
                must_conditions.append(FieldCondition(key="vote_count", range={"lt": filters["mood_max_votes"]}))
            if filters.get("mood_min_vbs") is not None:
                must_conditions.append(FieldCondition(key="vectorbox_score", range={"gte": filters["mood_min_vbs"]}))

            if "min_rating" in filters and filters["min_rating"]:
                must_conditions.append(FieldCondition(key="vote_average", range={"gte": filters["min_rating"]}))
            if "original_language" in filters and filters["original_language"]:
                must_conditions.append(FieldCondition(key="original_language", match=MatchValue(value=filters["original_language"])))
            if "include_keywords" in filters and filters["include_keywords"]:
                must_conditions.append(FieldCondition(key="keywords", match=MatchAny(any=filters["include_keywords"])))
            if "countries" in filters and filters["countries"]:
                must_conditions.append(FieldCondition(key="countries", match=MatchAny(any=filters["countries"])))
            if "spoken_languages" in filters and filters["spoken_languages"]:
                must_conditions.append(FieldCondition(key="spoken_languages", match=MatchAny(any=filters["spoken_languages"])))
            if "mpaa_ratings" in filters and filters["mpaa_ratings"]:
                must_conditions.append(FieldCondition(key="mpaa_rating", match=MatchAny(any=filters["mpaa_ratings"])))
            if "min_oscar_wins" in filters and filters["min_oscar_wins"]:
                must_conditions.append(FieldCondition(key="oscar_wins", range={"gte": filters["min_oscar_wins"]}))
            if filters.get("exclude_adult"):
                must_not_conditions.append(FieldCondition(key="is_adult", match=MatchValue(value=True)))
            if "min_imdb_rating" in filters and filters["min_imdb_rating"] is not None:
                must_conditions.append(FieldCondition(key="imdb_rating", range={"gte": filters["min_imdb_rating"]}))
            if "min_metacritic" in filters and filters["min_metacritic"] is not None:
                must_conditions.append(FieldCondition(key="metacritic_rating", range={"gte": filters["min_metacritic"]}))

            qdrant_filter = (
                Filter(must=must_conditions or None, must_not=must_not_conditions or None)
                if (must_conditions or must_not_conditions) else None
            )
            with _tracer.start_as_current_span("qdrant.search") as span:
                span.set_attribute("qdrant.limit", limit)
                span.set_attribute("qdrant.filters", ",".join(sorted(filters)) or "none")
                span.set_attribute("qdrant.threshold", score_threshold)
                results = await self.client.query_points(
                    collection_name=self.COLLECTION_NAME,
                    query=query_vector,
                    limit=limit,
                    offset=offset,
                    score_threshold=score_threshold,
                    query_filter=qdrant_filter,
                    search_params=SearchParams(hnsw_ef=128, exact=False),
                    with_payload=self.SEARCH_PAYLOAD_FIELDS if with_payload else False,
                )
            return [{"movie_id": h.id, "score": h.score, "metadata": h.payload or {}} for h in results.points]
        except Exception as e:
            _note_failure()
            logger.error(f"Vector search failed: {e}\n{traceback.format_exc()}")
            return []

    @staticmethod
    def _dense_of(vector):
        """Extract the dense vector from Qdrant's named-vector dict (or bare list)."""
        return vector.get("") or vector.get("dense") if isinstance(vector, dict) else vector

    async def get_vector(self, movie_id: int) -> Optional[List[float]]:
        """Retrieve the dense vector for a single movie."""
        return (await self.get_vectors_batch([movie_id])).get(movie_id)

    async def get_vectors_batch(self, movie_ids: List[int]) -> Dict[int, List[float]]:
        """Retrieve dense vectors for multiple movies in a single Qdrant call."""
        if not movie_ids:
            return {}
        try:
            points = await self.client.retrieve(
                collection_name=self.COLLECTION_NAME,
                ids=movie_ids,
                with_payload=False,
                with_vectors=[""],
            )
            return {p.id: vec for p in points if (vec := self._dense_of(p.vector)) is not None}
        except Exception as e:
            _note_failure()
            logger.error(f"Failed to batch-retrieve vectors for {len(movie_ids)} movies: {e}")
            return {}
