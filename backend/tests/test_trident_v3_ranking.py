"""Hermetic tests for Trident v3 ranking (soft sigmoid + normalized MMR + multi-platform audience gate)."""
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
from qdrant_client.models import FieldCondition, Filter

from models.database import Movie
from services.qdrant_service import QdrantService
from services.recommendation_service import (
    SIGNAL_A_AUDIENCE_GATE,
    RecommendationService,
)


class _ScalarResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


@pytest.mark.asyncio
async def test_hybrid_reranking_normalizes_scores_for_mmr_and_uses_soft_sigmoid():
    """M2_soft_sig_k60 softens VBS bias (~1.4x) and scales scores to max == 1.0 before mmr_rerank."""
    m_taste = Movie(
        id=1,
        tmdb_id=1001,
        title="Taste Match",
        year=2022,
        runtime=110,
        genres=["Drama"],
        directors=["Director A"],
        vectorbox_score=65.0,
        is_excluded=False,
    )
    m_canon = Movie(
        id=2,
        tmdb_id=1002,
        title="High VBS Canon",
        year=1960,
        runtime=110,
        genres=["Drama"],
        directors=["Director B"],
        vectorbox_score=95.0,
        is_excluded=False,
    )
    m_mid = Movie(
        id=3,
        tmdb_id=1003,
        title="Mid Match",
        year=2015,
        runtime=110,
        genres=["Drama"],
        directors=["Director C"],
        vectorbox_score=72.0,
        is_excluded=False,
    )

    db = MagicMock()
    db.execute = AsyncMock(return_value=_ScalarResult([m_taste, m_canon, m_mid]))

    qdrant = MagicMock()
    qdrant.get_vectors_batch = AsyncMock(
        return_value={
            1001: np.ones(4, dtype=np.float32).tolist(),
            1002: np.array([1.0, 0.0, 1.0, 0.0], dtype=np.float32).tolist(),
            1003: np.array([0.0, 1.0, 0.0, 1.0], dtype=np.float32).tolist(),
        }
    )

    captured_candidates = []
    svc = RecommendationService(db=db, tmdb=MagicMock(), qdrant=qdrant, redis_client=None)

    def spy_mmr(cands, vecs_map, limit, lambda_param=0.7):
        captured_candidates.extend(cands)
        return cands[:limit]

    svc.clustering.mmr_rerank = spy_mmr
    provider_service = MagicMock()
    provider_service.get_providers_batch = AsyncMock(return_value={})

    # m_taste leads RRF strongly enough (rank 0 vs rank 10 in two lists) to keep #1 under soft sigmoid (~1.4x)
    rrf_scores = {1: 0.033, 2: 0.025, 3: 0.015}
    items = await svc.hybrid_reranking(rrf_scores, "ES", provider_service)

    assert items[0].id == 1001
    assert captured_candidates[0]["score"] == pytest.approx(1.0)
    assert all(0.0 < c["score"] <= 1.0 for c in captured_candidates)


@pytest.mark.asyncio
async def test_qdrant_search_similar_builds_or_audience_gate():
    """min_audience_gate builds a Qdrant Filter(should=[vote_count, imdb_vote_count, letterboxd_vote_count])."""
    qd = object.__new__(QdrantService)
    qd.COLLECTION_NAME = "movies"
    qd.VECTOR_SIZE = 768
    qd.FILTER_KEYS = QdrantService.FILTER_KEYS
    qd.SEARCH_PAYLOAD_FIELDS = QdrantService.SEARCH_PAYLOAD_FIELDS
    qd.client = MagicMock()
    qd.client.query_points = AsyncMock(return_value=MagicMock(points=[]))

    await qd.search_similar(
        query_vector=[0.1] * 768,
        limit=10,
        filters={"min_audience_gate": {"tmdb": 500, "imdb": 5000, "letterboxd": 5000}},
    )

    query_filter = qd.client.query_points.call_args.kwargs["query_filter"]
    should_filters = [c for c in query_filter.must if isinstance(c, Filter) and c.should]
    assert len(should_filters) == 1
    keys = [fc.key for fc in should_filters[0].should if isinstance(fc, FieldCondition)]
    assert keys == ["vote_count", "imdb_vote_count", "letterboxd_vote_count"]


@pytest.mark.asyncio
async def test_signal_a_uses_multi_platform_audience_gate_unless_explicit_min_votes():
    svc = RecommendationService(db=MagicMock(), tmdb=MagicMock(), qdrant=MagicMock(), redis_client=None)
    svc.clustering.get_user_centric_recommendations = AsyncMock(return_value=[])
    svc._get_anti_vector = AsyncMock(return_value=None)

    await svc._compute_vibe_signal_raw(user_id=212, exclude_ids=set(), filters=None, precomputed_anti_vector=None)
    default_filters = svc.clustering.get_user_centric_recommendations.call_args.kwargs["filters"]
    assert default_filters["min_audience_gate"] == SIGNAL_A_AUDIENCE_GATE

    await svc._compute_vibe_signal_raw(
        user_id=212,
        exclude_ids=set(),
        filters={"min_vote_count": 200},
        precomputed_anti_vector=None,
    )
    override_filters = svc.clustering.get_user_centric_recommendations.call_args.kwargs["filters"]
    assert override_filters["min_vote_count"] == 200
    assert "min_audience_gate" not in override_filters
