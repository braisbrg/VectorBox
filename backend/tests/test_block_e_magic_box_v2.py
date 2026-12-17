"""Hermetic tests for Bloque E (Magic Box v2):
1) Native OpenAI JSON schema parsing (replacing instructor)
2) Studio normalization & simple intent fast-path (Ghibli, A24, Pixar, Blumhouse)
3) Local degraded fallback preserving genres / studios / eras
4) Crew fast-path (composers / writers / cinematographers) & post-filtering
5) Kids safety (Family + G/PG, excluding adult animation & Horror)
6) item_to_item_search exclude_adult + watched exclusions
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import routers.search as search_router
import services.nlp_search as nlp_search
from services.magic_search_ranking import (
    has_descriptive_filters,
    intent_complexity,
    movie_passes_post_filter,
    search_fetch_limit,
)
from services.nlp_search import (
    MovieSearchIntent,
    _extract_structured_model,
    ensure_audience_request,
    extract_local_fallback_intent,
    normalize_studios,
    try_parse_simple_intent,
)
from services.search_pipeline import build_qdrant_filters, catalogue_selection, item_to_item_search


def test_native_structured_output_parsing_and_no_instructor_import():
    mod_names = {getattr(val, "__name__", "") for val in vars(nlp_search).values()}
    assert "instructor" not in mod_names

    raw_resp = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=(
                        '```json\n'
                        '{"semantic_query": "atmospheric folk horror", '
                        '"include_genres": ["Horror"], '
                        '"production_companies": ["a24"], '
                        '"reasoning": "A24 horror"}'
                        '\n```'
                    )
                )
            )
        ]
    )
    parsed = _extract_structured_model(raw_resp, MovieSearchIntent)
    assert parsed.include_genres == ["Horror"]
    assert parsed.production_companies == ["A24"]

    # Mock compatibility (SimpleNamespace with direct attribute) still passes through
    mock_obj = SimpleNamespace(selected_items=[])
    assert _extract_structured_model(mock_obj, MovieSearchIntent) is mock_obj


def test_normalize_studios_and_simple_intent_studio_fast_path():
    assert normalize_studios(["ghibli"]) == ["Studio Ghibli"]
    assert normalize_studios(["a24", "Disney"]) == [
        "A24",
        "Walt Disney Pictures",
        "Walt Disney Animation Studios",
        "Walt Disney Productions",
        "Walt Disney Feature Animation",
    ]
    assert normalize_studios(["Syncopy"]) == ["Syncopy"]

    ghibli = try_parse_simple_intent("películas de Studio Ghibli")
    assert ghibli is not None
    assert ghibli.production_companies == ["Studio Ghibli"]
    assert has_descriptive_filters(ghibli)
    assert search_fetch_limit(ghibli) == 150

    a24 = try_parse_simple_intent("terror de A24")
    assert a24 is not None
    assert a24.include_genres == ["Horror"]
    assert a24.production_companies == ["A24"]

    blum = try_parse_simple_intent("terror de Blumhouse de los 2010s")
    assert blum is not None
    assert blum.include_genres == ["Horror"]
    assert blum.production_companies == ["Blumhouse Productions", "Blumhouse Atomic"]
    assert (blum.year_min, blum.year_max) == (2010, 2019)


def test_local_degraded_fallback_preserves_constraints():
    intent = extract_local_fallback_intent("quiero algo de terror de A24 muy bueno", "All models failed")
    assert intent.include_genres == ["Horror"]
    assert intent.production_companies == ["A24"]
    assert has_descriptive_filters(intent)

    scifi80 = extract_local_fallback_intent("algo raro de ciencia ficcion de los 80", "All models failed")
    assert scifi80.include_genres == ["Science Fiction"]
    assert (scifi80.year_min, scifi80.year_max) == (1980, 1989)


def test_kids_safety_audience_request_and_catalogue_selection_filters():
    kids_intent = ensure_audience_request(
        MovieSearchIntent(semantic_query="algo para ver con niños", reasoning="r"),
        "algo para ver con niños",
    )
    assert kids_intent.audience_request is True
    assert kids_intent.include_genres == ["Family"]
    assert kids_intent.mpaa_ratings == ["G", "PG"]


@pytest.mark.asyncio
async def test_catalogue_selection_compiles_kids_safety_and_studio_filters():
    from sqlalchemy.dialects import postgresql

    captured = []

    class _FakeDB:
        async def execute(self, stmt):
            captured.append(stmt)
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))

    await catalogue_selection(
        _FakeDB(),
        80,
        ["Family"],
        watchlist_ids=[10, 20],
        watched_tmdb_ids=[99],
        mpaa_ratings=["G", "PG"],
        exclude_genres=["Horror"],
        production_companies=["Studio Ghibli"],
    )
    sql = str(captured[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "movies.is_adult IS false" in sql
    assert "movies.is_upcoming IS false" in sql
    assert "movies.mpaa_rating" in sql
    assert "movies.production_companies" in sql
    assert "Horror" in sql
    assert "Studio Ghibli" in sql


@pytest.mark.asyncio
async def test_crew_fast_path_resolves_composer_writer_cinematographer():
    for query, expected_role, expected_name, attr in [
        ("música de Hans Zimmer", "composer", "Hans Zimmer", "composers"),
        ("guion de Charlie Kaufman", "writer", "Charlie Kaufman", "writers"),
        ("fotografía de Roger Deakins", "cinematographer", "Roger Deakins", "cinematographers"),
    ]:
        rows = [
            SimpleNamespace(
                tmdb_id=10, title="Film One", overview="O", poster_path="/1.jpg",
                year=2010, runtime=120, genres=["Drama"], vote_average=8.0,
                vectorbox_score=85.0, title_es=None, overview_es=None,
                **{attr: [expected_name]},
            ),
            SimpleNamespace(
                tmdb_id=20, title="Film Two", overview="O2", poster_path="/2.jpg",
                year=2014, runtime=130, genres=["Drama"], vote_average=8.2,
                vectorbox_score=88.0, title_es=None, overview_es=None,
                **{attr: [expected_name]},
            ),
        ]

        class _FakeDB:
            async def execute(self, _stmt):
                return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))

        res = await search_router._try_crew_fast_path(_FakeDB(), query, [], watched_tmdb_ids=[20])
        # watched_tmdb_ids=[20] leaves only 1 unseen (<2), so with [] unseen it returns both:
        assert res is None
        res2 = await search_router._try_crew_fast_path(_FakeDB(), query, [], watched_tmdb_ids=[])
        assert res2 is not None
        assert res2.intent["crew_role"] == expected_role
        assert res2.intent["crew_name"] == expected_name
        assert [r["movie_id"] for r in res2.results] == [10, 20]


def test_qdrant_filter_map_and_post_filter_enforce_studios_and_crew():
    intent = MovieSearchIntent(
        semantic_query="folk horror",
        production_companies=["A24"],
        crew_role="composer",
        crew_name="Hans Zimmer",
        reasoning="r",
    )
    assert intent_complexity(intent) >= 2
    qfilters = build_qdrant_filters(intent, watchlist_ids=[], watched_tmdb_ids=[5])
    assert qfilters["production_companies"] == ["A24"]

    good = SimpleNamespace(
        is_excluded=False, is_adult=False, is_upcoming=False,
        mpaa_rating="R", oscar_wins=0, omdb_countries=["USA"],
        omdb_languages=["English"], awards_text="", vectorbox_score=78.0,
        production_companies=["A24"], composers=["Hans Zimmer"],
    )
    wrong_studio = SimpleNamespace(**{**vars(good), "production_companies": ["Warner Bros. Pictures"]})
    wrong_composer = SimpleNamespace(**{**vars(good), "composers": ["John Williams"]})

    assert movie_passes_post_filter(good, intent) is True
    assert movie_passes_post_filter(wrong_studio, intent) is False
    assert movie_passes_post_filter(wrong_composer, intent) is False


@pytest.mark.asyncio
async def test_item_to_item_search_excludes_adult_upcoming_and_watched():
    qdrant = SimpleNamespace(
        get_vector=AsyncMock(return_value=[0.1, 0.2]),
        search_similar=AsyncMock(return_value=[
            {"movie_id": 100, "score": 0.9, "metadata": {"tmdb_id": 100, "title": "Adult", "is_adult": True}},
            {"movie_id": 101, "score": 0.88, "metadata": {"tmdb_id": 101, "title": "Soon", "is_upcoming": True}},
            {"movie_id": 102, "score": 0.85, "metadata": {"tmdb_id": 102, "title": "Good"}},
        ]),
    )
    out = await item_to_item_search(50, "Ref", qdrant, watchlist_ids=None, watched_tmdb_ids=[77])
    assert [r["movie_id"] for r in out["results"]] == [102]
    sent_filters = qdrant.search_similar.await_args.kwargs["filters"]
    assert sent_filters["exclude_adult"] is True
    assert set(sent_filters["exclude_tmdb_ids"]) == {50, 77}
