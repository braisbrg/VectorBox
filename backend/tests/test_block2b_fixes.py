"""Hermetic unit tests covering every Block 2B fix and optimization."""
import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import numpy as np
import pytest

from models.external_schemas import qdrant_payload
from routers.search import _could_be_exact_title
from routers.similar import compute_multi_seed_scores
from services import bm25
from services.cinematic_enricher import generate_cinematic_descriptions_batch
from services.clustering_service import ClusteringService
from services.nlp_search import (
    MovieSearchIntent,
    _SemanticIntentCache,
    parse_user_intent_cached,
    try_parse_simple_intent,
)
from services.provider_service import ProviderService
from services.qdrant_service import QdrantService
from services.recommendation_engine import _score_anchor_candidate
from services.recommendation_service import RecommendationService
from services.search_pipeline import build_qdrant_filters, relax_and_trim_results
from utils.scoring import batch_cosine_similarities


# ── Phase 1: Onboarding requires real ratings or likes ───────────────────────

@pytest.mark.asyncio
async def test_onboarding_ignores_bare_watchlist_and_promotes_real_ratings():
    from services.onboarding_service import maybe_complete_onboarding

    fake_user = SimpleNamespace(
        id=1, onboarding_completed=False, onboarding_ratings_count=0
    )

    class _FakeDB:
        def __init__(self, real_count: int):
            self.real_count = real_count
            self.committed = False
            self.captured_sql = []

        async def execute(self, stmt):
            return SimpleNamespace(scalar_one_or_none=lambda: fake_user)

        async def scalar(self, stmt):
            sql = str(stmt)
            self.captured_sql.append(sql)
            assert "rating IS NOT NULL" in sql
            assert "is_liked IS true" in sql or "is_liked = true" in sql.lower()
            return self.real_count

        async def commit(self):
            self.committed = True

    # Under threshold (e.g. user added 20 bare watchlist items, only 2 rated)
    db_low = _FakeDB(real_count=2)
    flipped_low = await maybe_complete_onboarding(1, db_low)
    assert flipped_low is False
    assert fake_user.onboarding_completed is False
    assert fake_user.onboarding_ratings_count == 2
    assert db_low.committed is True

    # At threshold of real ratings/likes -> flips completed
    db_ok = _FakeDB(real_count=15)
    flipped_ok = await maybe_complete_onboarding(1, db_ok)
    assert flipped_ok is True
    assert fake_user.onboarding_completed is True
    assert fake_user.onboarding_ratings_count == 15


# ── Phase 2: Groq Free-Tier Optimizations ────────────────────────────────────

def test_nlp_prompt_and_schema_stay_slim():
    import inspect
    from services import nlp_search

    src = inspect.getsource(nlp_search.parse_user_intent)
    start = src.index('system_prompt = """') + len('system_prompt = """')
    end = src.index('"""', start)
    sys_prompt = src[start:end]
    schema = json.dumps(nlp_search._json_schema_format(MovieSearchIntent), ensure_ascii=False)  # what is sent: the fields of the rules are not
    total_chars = len(sys_prompt) + len(schema)
    assert total_chars < 5500, f"Prompt+schema regrew to {total_chars} chars (~{total_chars//4} tokens)"


def test_semantic_intent_cache_hits_and_blocks_constraint_collisions():
    cache = _SemanticIntentCache(threshold=0.96)
    v_80 = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
    v_80_close = np.array([0.995, 0.05, 0.0, 0.0], dtype=np.float32)  # cosine ~ 0.9987
    intent_80 = MovieSearchIntent(
        semantic_query="slasher, suspense, supernatural",
        year_min=1980,
        year_max=1989,
        include_genres=["Horror"],
        reasoning="ok",
    )
    cache.put("terror de los 80", v_80, intent_80)

    # Same partition + >0.96 -> hit
    hit = cache.get("peliculas de miedo años 80", v_80_close)
    assert hit is not None
    assert hit.year_min == 1980

    # Different decade number -> MUST NOT collide even with near-identical vector
    assert cache.get("terror de los 90", v_80_close) is None

    # Language/country cue difference -> MUST NOT collide
    intent_jp = MovieSearchIntent(
        semantic_query="slow atmospheric drama",
        countries=["Japan"],
        original_language="ja",
        reasoning="ok",
    )
    cache.put("cine japonés", v_80, intent_jp)
    assert cache.get("cine coreano", v_80_close) is None

    # Failed parse must NEVER be cached
    failed = MovieSearchIntent(semantic_query="x", reasoning="All models failed")
    cache.put("algo de prueba", v_80, failed)
    assert cache.get("algo de prueba", v_80_close) is None


@pytest.mark.asyncio
async def test_parse_user_intent_cached_uses_ram_semantic_before_llm(monkeypatch):
    from services import nlp_search

    nlp_search._semantic_intent_cache.clear()
    calls = 0

    async def fake_parse(q: str, _phrase=None):
        nonlocal calls
        calls += 1
        return MovieSearchIntent(semantic_query="dark psychological thriller", reasoning="llm")

    monkeypatch.setattr(nlp_search, "parse_user_intent", fake_parse)

    class _Embedder:
        def generate_embedding(self, *_args, **_kwargs):
            return np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)

    r1 = await parse_user_intent_cached(None, "psicothriller oscuro", embedding_service=_Embedder())
    r2 = await parse_user_intent_cached(None, "thriller psicologico oscuro", embedding_service=_Embedder())
    assert calls == 1
    assert r1.semantic_query == r2.semantic_query == "dark psychological thriller"


@pytest.mark.parametrize("query,expected_genres,expected_years,expected_countries", [
    ("terror de los 90", ["Horror"], (1990, 1999), None),
    ("80s sci-fi", ["Science Fiction"], (1980, 1989), None),
    ("thrillers coreanos", ["Thriller"], (None, None), ["South Korea"]),
    ("comedias francesas", ["Comedy"], (None, None), ["France"]),
])
def test_try_parse_simple_intent_handles_clean_structured_queries(
    query, expected_genres, expected_years, expected_countries
):
    intent = try_parse_simple_intent(query)
    assert intent is not None
    assert intent.include_genres == expected_genres
    assert (intent.year_min, intent.year_max) == expected_years
    assert intent.countries == expected_countries


@pytest.mark.parametrize("plot", [
    "movies like Inception",
    "la del niño que ve muertos",
    "two strangers who only talk at night",
])
def test_a_plot_the_rules_cannot_read_is_left_for_the_model(plot):
    assert try_parse_simple_intent(plot) is None


@pytest.mark.parametrize("query, kept", [
    ("algo lento y triste sobre el duelo, sin sustos", {"tags": ["grief"], "mood": "moving", "exclude_genres": ["Horror"]}),
    ("películas para ver con mis niños", {"audience_request": True, "mpaa_ratings": ["G", "PG"]}),
    ("un thriller psicológico de los 90 sobre amnesia", {"tags": ["psychological thriller", "amnesia"], "year_min": 1990, "year_max": 1999}),
    ("no se que ver", {"open_request": True}),
])
def test_the_shades_of_a_request_survive_without_the_model(query, kept):
    """These went to the model so as not to lose the second half of the sentence. The rules read it now (2026-12-24)."""
    intent = try_parse_simple_intent(query)
    assert {name: getattr(intent, name) for name in kept} == kept


def test_could_be_exact_title_filters_descriptive_sentences():
    assert _could_be_exact_title("Inception") is True
    assert _could_be_exact_title("The Godfather") is True
    assert _could_be_exact_title("El Padrino") is True
    assert _could_be_exact_title("algo lento y triste sobre el duelo") is False
    assert _could_be_exact_title("películas de terror de los 90") is False


@pytest.mark.asyncio
async def test_generate_cinematic_descriptions_batch_packs_and_falls_back(monkeypatch):
    from services import cinematic_enricher

    single_calls = []

    async def fake_single(**kwargs):
        single_calls.append(kwargs["title"])
        return "Single-call fallback cinematic prose describing tense noir crime and mood.", "fallback-m"

    monkeypatch.setattr(cinematic_enricher, "generate_cinematic_description", fake_single)

    payload_json = json.dumps({
        "10": "Bleak Nordic detective thriller steeped in rainy isolation, guilt, and slow-burn suspense. Mood: bleak, wintry, tense, sombre.",
        "20": "too short",
    })
    fake_client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=AsyncMock(
                    return_value=SimpleNamespace(
                        choices=[SimpleNamespace(message=SimpleNamespace(content=payload_json))]
                    )
                )
            )
        )
    )
    out = await generate_cinematic_descriptions_batch(
        [
            {"tmdb_id": 10, "title": "Film A", "overview": "A long enough synopsis about a winter detective case."},
            {"tmdb_id": 20, "title": "Film B", "overview": "Another valid synopsis that is clearly over twenty chars."},
            {"tmdb_id": 30, "title": "Film C", "overview": "Too short"},
        ],
        fake_client,
        model_chain_override=["mock-model"],
    )
    assert out[10][1] == "mock-model"
    assert "Nordic detective" in out[10][0]
    # Film B came back too short in JSON -> single fallback
    assert single_calls == ["Film B"]
    assert out[20][1] == "fallback-m"
    # Film C failed MIN_OVERVIEW_CHARS -> refused (model_id None)
    assert out[30][1] is None


# ── Phase 3: Search Quality & BM25 Parity ────────────────────────────────────

def test_similar_multi_stops_single_seed_hits_outscoring_consensus():
    q1 = [1.0, 0.0, 0.0, 0.0]
    q2 = [0.0, 1.0, 0.0, 0.0]
    q3 = [0.0, 0.0, 1.0, 0.0]
    # rid=1 matched ALL 3 seeds (~0.577 with blended centroid components)
    v_consensus = [0.577, 0.577, 0.577, 0.0]
    # rid=2 matched ONLY seed q1 strongly (0.78), zero on q2 & q3
    v_single = [0.78, 0.0, 0.0, 0.625]
    scores = compute_multi_seed_scores(
        [1, 2],
        [q1, q2, q3],
        {1: [0.577, 0.577, 0.577], 2: [0.78]},
        {1: v_consensus, 2: v_single},
    )
    assert scores[1] > scores[2]


@pytest.mark.asyncio
async def test_relax_and_trim_drops_low_quality_before_threshold_and_includes_lexical():
    low_q_hits = [
        {"movie_id": i, "score": 0.60, "metadata": {"tmdb_id": i, "vote_count": 2, "vote_average": 2.0}}
        for i in range(1, 10)
    ]
    calls = []

    class _FakeQdrant:
        async def search_similar(self, **kwargs):
            calls.append(kwargs.get("filters") or {})
            return [
                {"movie_id": 99, "score": 0.62, "metadata": {"tmdb_id": 99, "vote_count": 100, "vote_average": 7.5}}
            ]

    intent = MovieSearchIntent(semantic_query="cyberpunk noir", year_min=1950, year_max=1959, reasoning="ok")
    kept, relaxed = await relax_and_trim_results(
        low_q_hits,
        intent,
        _FakeQdrant(),
        [0.1] * 4,
        {"year_min": 1950, "year_max": 1959},
        [],
        lexical_terms=["cyberpunk"],
    )
    assert relaxed == "era"
    assert any(c.get("include_keywords") == ["cyberpunk"] for c in calls)
    assert any(r["movie_id"] == 99 and r.get("outside_filters") == "era" for r in kept)


@pytest.mark.asyncio
async def test_relax_and_trim_triggers_on_low_confidence_even_when_8_hits_exist():
    # E102 regression: 8 padded hits sitting below LOW_CONFIDENCE_MEAN (0.43) must relax!
    padded = [
        {"movie_id": i, "score": 0.31, "metadata": {"tmdb_id": i, "vote_count": 50, "vote_average": 6.5}}
        for i in range(1, 9)
    ]

    class _FakeQdrant:
        async def search_similar(self, **kwargs):
            return [
                {"movie_id": 500, "score": 0.64, "metadata": {"tmdb_id": 500, "vote_count": 200, "vote_average": 7.8}}
            ]

    intent = MovieSearchIntent(semantic_query="cyberpunk", year_min=1950, year_max=1959, reasoning="ok")
    _, relaxed = await relax_and_trim_results(
        padded, intent, _FakeQdrant(), [0.1] * 4, {"year_min": 1950, "year_max": 1959}, []
    )
    assert relaxed == "era"


def test_popularity_vibe_uses_unified_qdrant_key_and_bm25_payload_parity():
    flt = build_qdrant_filters(
        MovieSearchIntent(semantic_query="x", popularity_vibe="hidden_gem", reasoning="ok"), [], []
    )
    assert flt["popularity_vibe"] == "hidden_gem"
    assert "max_vote_count" not in flt
    assert QdrantService.BLOCKBUSTER_MIN_VOTES == 3000
    assert QdrantService.HIDDEN_GEM_MAX_VOTES == 2500

    movie = SimpleNamespace(
        tmdb_id=7, title="Goldfinger", original_title="Goldfinger Orig", title_es="Goldfinger ES",
        year=1964, genres=["Action"], overview="short", poster_path="/a.jpg",
        vote_average=7.7, vote_count=3000, runtime=110, original_language="en",
        keywords=["spy"], directors=["Guy Hamilton"], cast=["Sean Connery"],
        vectorbox_score=80.0, imdb_rating=7.7, metacritic_rating=87,
        overview_es="es", has_enriched_embedding=True, omdb_countries=["United Kingdom"],
        omdb_languages=["English"], mpaa_rating="PG", oscar_wins=1, is_adult=False,
        mood_gravedad=40.0, mood_humanidad=50.0, collection_name="James Bond Collection",
        cinematic_description="glossy espionage thriller",
    )
    p = qdrant_payload(movie)
    assert p["original_title"] == "Goldfinger Orig"
    assert p["collection_name"] == "James Bond Collection"
    txt = bm25.payload_text(p)
    assert "James Bond Collection" in txt
    assert "Goldfinger Orig" in txt


# ── Phase 4: Vectorization, Cache Keys, Provider SWR & Weight Audit ──────────

def test_batch_cosine_and_vectorized_mmr_match_reference():
    v1 = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    v2 = np.array([0.99, 0.14, 0.0], dtype=np.float32)  # very close to v1
    v3 = np.array([0.0, 1.0, 0.0], dtype=np.float32)    # orthogonal to v1
    target = np.array([1.0, 0.0, 0.0], dtype=np.float32)

    sims = batch_cosine_similarities({1: v1, 2: v2, 3: v3}, target)
    assert sims[1] == pytest.approx(1.0)
    assert sims[3] == pytest.approx(0.0)

    cands = [
        {"movie_id": 1, "score": 0.90},
        {"movie_id": 2, "score": 0.89},
        {"movie_id": 3, "score": 0.85},
    ]
    mmr = ClusteringService(qdrant=Mock()).mmr_rerank(cands, {1: v1, 2: v2, 3: v3}, limit=2, lambda_param=0.5)
    # Candidate 3 beats duplicate candidate 2 thanks to MMR diversity penalty
    assert [c["movie_id"] for c in mmr] == [1, 3]


@pytest.mark.asyncio
async def test_signal_cache_key_ignores_exclude_ids_and_filters_on_hit():
    svc = RecommendationService(db=Mock(), tmdb=Mock(), qdrant=Mock())
    seen_keys = []

    class _FakeRedis:
        def __init__(self):
            self.store = {}

        async def get(self, k):
            seen_keys.append(k)
            return self.store.get(k)

        async def set(self, k, v, nx=False, ex=None):
            self.store[k] = v
            return True

        async def setex(self, k, ttl, v):
            self.store[k] = v

        async def eval(self, *_args):
            return 1

    svc.redis = _FakeRedis()
    m1 = SimpleNamespace(id=1, tmdb_id=101)
    m2 = SimpleNamespace(id=2, tmdb_id=102)
    svc._load_cached_signal_movies = AsyncMock(return_value=[m1, m2])
    compute = AsyncMock(return_value=[m1, m2])

    user = SimpleNamespace(id=42)
    res1 = await svc._get_signal_with_cache_and_lock(user, "auteur", {"exclude_ids": [101]}, compute)
    res2 = await svc._get_signal_with_cache_and_lock(user, "auteur", {"exclude_ids": [101, 102]}, compute)

    assert len(set(seen_keys)) == 1
    assert compute.await_count == 1
    assert [m.tmdb_id for m in res1] == [102]
    assert res2 == []


@pytest.mark.asyncio
async def test_provider_service_stale_while_revalidate_schedules_bg_and_returns_fast(monkeypatch):
    from datetime import timedelta

    stale_row = SimpleNamespace(
        movie_id=11,
        providers=[{"provider_id": 8, "provider_name": "Netflix"}],
        last_updated=datetime.now(timezone.utc) - timedelta(days=30),
    )

    class _DB:
        async def execute(self, *_):
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [stale_row]))

    scheduled = []
    monkeypatch.setattr(
        ProviderService,
        "_schedule_background_refresh",
        classmethod(lambda cls, ids, country, tmdb: scheduled.append((ids, country))),
    )
    tmdb = SimpleNamespace(get_watch_providers=AsyncMock())
    out = await ProviderService(_DB(), tmdb).get_providers_batch([11], "ES")
    assert out[11] == [{"provider_id": 8, "provider_name": "Netflix"}]
    assert scheduled == [([11], "ES")]
    tmdb.get_watch_providers.assert_not_awaited()


def test_anchor_candidate_treats_unrated_like_above_neutral():
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    s_neutral = _score_anchor_candidate(None, None, now, is_liked=False)
    s_liked = _score_anchor_candidate(None, None, now, is_liked=True)
    assert s_liked > s_neutral
    assert s_liked == pytest.approx((4.5 / 5.0) * 0.5)
