from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

import routers.search as search_router
from models.database import Movie
from services.magic_search_ranking import (
    RELAX_TOP_COSINE_FLOOR,
    needs_era_or_country_relaxation,
)
from services.nlp_search import MovieSearchIntent, finalize_intent
from services.phrase_rules import Known, measured_against, read_phrase
from services.search_pipeline import catalogue_selection, item_to_item_search


@pytest.fixture(autouse=True)
def _people_the_catalogue_knows(monkeypatch):
    directors = {"akira kurosawa": "Akira Kurosawa", "alfred hitchcock": "Alfred Hitchcock", "denis villeneuve": "Denis Villeneuve", "ed wood": "Ed Wood"}
    monkeypatch.setattr(search_router, "load_known", AsyncMock(return_value=Known(
        people={key: (name, {"director": 9}) for key, name in directors.items()},
        surnames={"kurosawa": "akira kurosawa", "hitchcock": "alfred hitchcock"},
    )))


def test_public_search_request_allows_safe_cleared_filters_and_rejects_unsafe():
    req = search_router.PublicSearchRequest(
        query="terror de A24 de los 90",
        cleared_filters=["year_min", "year_max", "production_companies"],
    )
    assert req.cleared_filters == ["year_min", "year_max", "production_companies"]

    with pytest.raises(ValidationError):
        search_router.PublicSearchRequest(query="x", forced_intent={"semantic_query": "x"})

    for forbidden_field in ("safe_mode", "quality_gate_bypass", "open_request", "audience_request"):
        with pytest.raises(ValidationError):
            search_router.PublicSearchRequest(query="x", cleared_filters=[forbidden_field])


def test_needs_era_or_country_relaxation_separates_filler_from_healthy():
    filler_21 = [{"score": 0.4706 - i * 0.004} for i in range(21)]
    assert needs_era_or_country_relaxation(filler_21) is True

    healthy_12 = [{"score": 0.5182 - i * 0.008} for i in range(12)]
    assert needs_era_or_country_relaxation(healthy_12) is False
    assert RELAX_TOP_COSINE_FLOOR == pytest.approx(0.49)


def _fake_db_with_rows(rows_per_call):
    calls = {"n": 0}

    async def execute(_stmt):
        idx = min(calls["n"], len(rows_per_call) - 1)
        calls["n"] += 1
        batch = rows_per_call[idx]
        return SimpleNamespace(
            all=lambda: batch,
            scalars=lambda: SimpleNamespace(
                all=lambda: batch,
                first=lambda: batch[0] if batch else None,
            ),
        )

    return SimpleNamespace(execute=execute, scalar=AsyncMock(return_value=0))


@pytest.mark.asyncio
async def test_genre_and_studio_simple_queries_beat_exact_title_collisions(monkeypatch):
    picked = {"called": False}

    async def fail_if_called(*_a, **_kw):
        picked["called"] = True
        return Movie(tmdb_id=452000, title="Western", year=2017, vote_count=122, vectorbox_score=75.2, genres=["Drama"])

    monkeypatch.setattr(search_router, "_pick_reference_movie", fail_if_called)
    monkeypatch.setattr(search_router, "load_vocabulary", AsyncMock(return_value=set()))

    qdrant = MagicMock()
    qdrant.search_similar = AsyncMock(return_value=[
        {"movie_id": 429, "score": 0.62, "metadata": {"tmdb_id": 429, "title": "The Good, the Bad and the Ugly", "year": 1966, "vote_count": 8000, "vote_average": 8.5, "genres": ["Western"], "poster_path": "/x.jpg", "overview": "Gunslinger"}},
    ])
    emb = MagicMock()
    emb.generate_embedding = MagicMock(return_value=np.ones(768, dtype=np.float32))
    tmdb = MagicMock()
    tmdb._make_request = AsyncMock(return_value={"results": []})
    db = _fake_db_with_rows([[Movie(tmdb_id=429, title="The Good, the Bad and the Ugly", year=1966, poster_path="/x.jpg", genres=["Western"], directors=["Sergio Leone"], vectorbox_score=91.0)]])

    res = await search_router._run_natural_search(
        search_router.SearchRequest(query="western"),
        None, db, tmdb, qdrant, emb, redis=None,
    )
    assert picked["called"] is False
    assert res.intent["include_genres"] == ["Western"]
    assert res.results[0]["title"] == "The Good, the Bad and the Ugly"


@pytest.mark.asyncio
async def test_director_beats_low_vote_doc_or_biopic_but_iconic_film_wins(monkeypatch):
    neighbour_row = [Movie(tmdb_id=999, title="Neighbour", title_es="Vecino", year=1995, vote_count=200, vectorbox_score=80.0, poster_path="/p.jpg", genres=["Drama"])]

    async def run_query(q, title_row, rows):
        monkeypatch.setattr(search_router, "_pick_reference_movie", AsyncMock(return_value=title_row))
        db = _fake_db_with_rows([rows])
        qdrant = MagicMock()
        qdrant.get_vector = AsyncMock(return_value=[0.1] * 768)
        qdrant.search_similar = AsyncMock(return_value=[
            {"movie_id": 999, "score": 0.72, "metadata": {"tmdb_id": 999, "title": "Neighbour", "year": 1995, "poster_path": "/p.jpg", "overview": "o", "genres": ["Drama"]}},
        ])
        tmdb = MagicMock()
        emb = MagicMock()
        return await search_router._run_natural_search(
            search_router.SearchRequest(query=q),
            None, db, tmdb, qdrant, emb, redis=None,
        )

    kurosawa_doc = Movie(tmdb_id=57024, title="Kurosawa", year=2000, vote_count=4, vectorbox_score=63.7, genres=["Documentary"])
    kurosawa_films = [
        Movie(tmdb_id=346, title="Seven Samurai", year=1954, directors=["Akira Kurosawa"], vectorbox_score=93.0, poster_path="/ss.jpg"),
        Movie(tmdb_id=11645, title="Ran", year=1985, directors=["Akira Kurosawa"], vectorbox_score=91.0, poster_path="/ran.jpg"),
    ]
    res_k = await run_query("kurosawa", kurosawa_doc, kurosawa_films)
    assert res_k.intent["crew_role"] == "director"
    assert res_k.intent["crew_name"] == "Akira Kurosawa"
    assert res_k.results[0]["title"] == "Seven Samurai"

    hitchcock_biopic = Movie(tmdb_id=112336, title="Hitchcock", year=2012, vote_count=1690, vectorbox_score=57.0, genres=["Drama"])
    hitchcock_films = [
        Movie(tmdb_id=539, title="Psycho", year=1960, directors=["Alfred Hitchcock"], vectorbox_score=92.0, poster_path="/ps.jpg"),
        Movie(tmdb_id=426, title="Vertigo", year=1958, directors=["Alfred Hitchcock"], vectorbox_score=91.5, poster_path="/ve.jpg"),
    ]
    res_h = await run_query("hitchcock", hitchcock_biopic, hitchcock_films)
    assert res_h.intent["crew_name"] == "Alfred Hitchcock"
    assert res_h.results[0]["title"] == "Psycho"

    ed_wood_classic = Movie(tmdb_id=522, title="Ed Wood", year=1994, vote_count=2629, vectorbox_score=86.0, genres=["Comedy", "Drama", "History"])
    res_ew = await run_query("Ed Wood", ed_wood_classic, neighbour_row)
    assert res_ew.intent["semantic_query"] == "Movies like Ed Wood"


@pytest.mark.asyncio
async def test_cleared_filters_removes_filter_without_touching_cache_or_hitting_422(monkeypatch):
    monkeypatch.setattr(search_router, "load_vocabulary", AsyncMock(return_value=set()))
    qdrant = MagicMock()
    qdrant.search_similar = AsyncMock(return_value=[
        {"movie_id": 11, "score": 0.65, "metadata": {"tmdb_id": 11, "title": "Hereditary", "year": 2018, "vote_count": 9000, "vote_average": 8.0, "genres": ["Horror"], "poster_path": "/h.jpg", "overview": "Family grief horror"}},
    ])
    emb = MagicMock()
    emb.generate_embedding = MagicMock(return_value=np.ones(768, dtype=np.float32))
    db = _fake_db_with_rows([[Movie(tmdb_id=11, title="Hereditary", year=2018, poster_path="/h.jpg", genres=["Horror"], production_companies=["A24"], vectorbox_score=85.2)]])

    res = await search_router._run_natural_search(
        search_router.SearchRequest(query="terror de A24", cleared_filters=["include_genres"]),
        None, db, MagicMock(), qdrant, emb, redis=None,
    )
    assert res.intent["include_genres"] is None
    assert res.intent["production_companies"] == ["A24"]
    assert res.results[0]["title"] == "Hereditary"


@pytest.mark.asyncio
async def test_pick_reference_movie_falls_back_to_director_on_low_vote_doc(monkeypatch):
    kurosawa_doc = Movie(tmdb_id=57024, title="Kurosawa", year=2000, vote_count=4, vectorbox_score=63.7, genres=["Documentary"])
    seven_samurai = Movie(tmdb_id=346, title="Seven Samurai", year=1954, directors=["Akira Kurosawa"], vectorbox_score=93.0)
    monkeypatch.setattr(search_router, "_lookup", AsyncMock(return_value=kurosawa_doc))
    db = _fake_db_with_rows([[seven_samurai, Movie(tmdb_id=11645, title="Ran", year=1985, directors=["Akira Kurosawa"], vectorbox_score=91.0)]])

    picked = await search_router._pick_reference_movie(db, "kurosawa", substring=True)
    assert picked.tmdb_id == 346


@pytest.mark.asyncio
async def test_studio_catalogue_selection_excludes_documentaries():
    captured = []

    class _FakeDB:
        async def execute(self, stmt):
            captured.append(stmt)
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))

    await catalogue_selection(
        _FakeDB(),
        70,
        genres=None,
        top_ranked=True,
        exclude_genres=["Documentary"],
        production_companies=["Studio Ghibli"],
    )
    sql = str(captured[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "Documentary" in sql
    assert "Studio Ghibli" in sql


def test_dominant_director_name_resolves_top8_when_surname_splits_tail():
    rows_kurosawa = [
        *[Movie(tmdb_id=i, title=f"Akira {i}", directors=["Akira Kurosawa"]) for i in range(1, 9)],
        Movie(tmdb_id=99, title="Cure", directors=["Kiyoshi Kurosawa"]),
    ]
    assert search_router._dominant_director_name(rows_kurosawa, "kurosawa") == "Akira Kurosawa"

    rows_lee = [
        Movie(tmdb_id=1, title="Inside Man", directors=["Spike Lee"]),
        Movie(tmdb_id=2, title="Toy Story 3", directors=["Lee Unkrich"]),
    ]
    assert search_router._dominant_director_name(rows_lee, "lee") is None


@pytest.mark.asyncio
async def test_prefixed_director_query_bypasses_llm_directly():
    villeneuve_films = [
        Movie(tmdb_id=329865, title="Arrival", year=2016, directors=["Denis Villeneuve"], vectorbox_score=90.8, poster_path="/a.jpg"),
        Movie(tmdb_id=335984, title="Blade Runner 2049", year=2017, directors=["Denis Villeneuve"], vectorbox_score=91.0, poster_path="/b.jpg"),
    ]
    db = _fake_db_with_rows([villeneuve_films])
    res = await search_router._run_natural_search(
        search_router.SearchRequest(query="películas de Denis Villeneuve"),
        None, db, MagicMock(), MagicMock(), MagicMock(), redis=None,
    )
    assert res.intent["crew_role"] == "director"
    assert res.intent["crew_name"] == "Denis Villeneuve"
    assert [r["title"] for r in res.results] == ["Arrival", "Blade Runner 2049"]


def test_finalize_intent_repairs_decades_oscars_open_requests_and_empty_lists():
    heist70 = finalize_intent(
        MovieSearchIntent(semantic_query="stylish heists", year_max=1985, reasoning="ok"),
        "atracos con mucho estilo, cine de los 70",
    )
    assert (heist70.year_min, heist70.year_max) == (1970, 1979)

    cyber50 = finalize_intent(
        MovieSearchIntent(semantic_query="cyberpunk", reasoning="ok"),
        "cyberpunk de los 50",
    )
    assert (cyber50.year_min, cyber50.year_max) == (1950, 1959)

    oscar = finalize_intent(
        MovieSearchIntent(
            semantic_query="Oscar Best Picture",
            awards=["bafta"],
            popularity_vibe="hidden_gem",
            reasoning="ok",
        ),
        "pelis con Oscar a la mejor película",
    )
    assert oscar.awards == ["oscar best film"]  # nobody said BAFTA: a filter of the model's own hides films that fit (2026-12-24)
    assert oscar.min_oscar_wins is None  # and an Oscar for the costumes is not Best Picture (2026-12-25)
    assert oscar.popularity_vibe == "any"

    surprise = finalize_intent(
        MovieSearchIntent(semantic_query="surprising", popularity_vibe="hidden_gem", open_request=False, reasoning="ok"),
        "no sé qué ver, sorpréndeme",
    )
    assert surprise.open_request is True
    assert surprise.popularity_vibe == "any"

    tortilla = finalize_intent(
        MovieSearchIntent(semantic_query="receta de tortilla de patatas", open_request=True, mpaa_ratings=[], reasoning="ok"),
        "receta de tortilla de patatas",
    )
    assert tortilla.open_request is False
    assert tortilla.mpaa_ratings is None


@pytest.mark.asyncio
async def test_catalogue_selection_enforces_oscars_runtime_and_require_all_genres():
    captured = []

    class _FakeDB:
        async def execute(self, stmt):
            captured.append(stmt)
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: []))

    await catalogue_selection(
        _FakeDB(),
        75,
        genres=["Family", "Animation"],
        top_ranked=True,
        require_all_genres=True,
        max_runtime_minutes=100,
        min_oscar_wins=1,
        countries=["Italy"],
    )
    sql = str(captured[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "movies.oscar_wins >= 1" in sql
    assert "movies.runtime <= 100" in sql
    assert "movies.genres @> ARRAY['Family']" in sql or "'Family' = ANY (movies.genres)" in sql
    assert "movies.genres @> ARRAY['Animation']" in sql or "'Animation' = ANY (movies.genres)" in sql
    assert "movies.omdb_countries[1] IN ('Italy')" in sql  # 2026-12-24: the first country, not any it lists


def test_audience_animation_and_country_fallback_guards():
    fam = finalize_intent(
        MovieSearchIntent(semantic_query="kids anim", include_genres=["Family"], reasoning="ok"),
        "family friendly animation under 100 min",
    )
    assert fam.include_genres == ["Family", "Animation"]
    assert fam.mpaa_ratings == ["G", "PG"]

    giallo = finalize_intent(
        MovieSearchIntent(semantic_query="giallo", reasoning="ok"),
        "giallo italiano de los 70",
    )
    assert giallo.countries == ["Italy"]

    # One filter for one word: the country or the language, not the two.
    quinqui = finalize_intent(
        MovieSearchIntent(semantic_query="quinqui", original_language="es", reasoning="ok"),
        "cine quinki español",
    )
    assert (quinqui.countries, quinqui.original_language) == (["Spain"], None)


@pytest.mark.asyncio
async def test_item_to_item_search_filters_stubs_hydrates_vbs_and_applies_shorter():
    qdrant = MagicMock()
    qdrant.get_vector = AsyncMock(return_value=[0.1] * 768)
    qdrant.search_similar = AsyncMock(return_value=[
        {"movie_id": 100, "score": 0.92, "metadata": {"tmdb_id": 100, "title": "Paper Tiger Stub", "vote_count": 2, "runtime": 80}},
        {"movie_id": 101, "score": 0.88, "metadata": {"tmdb_id": 101, "title": "Short Classic", "vote_count": 500, "runtime": 88, "genres": ["Drama"]}},
    ])
    db = _fake_db_with_rows([[
        Movie(tmdb_id=101, title="Short Classic", title_es="Clásico corto", overview_es="Resumen", year=2002, vote_count=500, vectorbox_score=84.5, is_excluded=False, is_upcoming=False),
    ]])
    shorter = read_phrase("something like In the Mood for Love but shorter").compare
    intent = MovieSearchIntent(
        semantic_query="In the Mood for Love", reference_movie="In the Mood for Love", include_genres=["Drama"], reasoning="ok",
        **measured_against(SimpleNamespace(runtime=98, year=2000), shorter),
    )
    out = await item_to_item_search(
        843,
        "In the Mood for Love",
        qdrant,
        db=db,
        intent=intent,
    )
    sent_filters = qdrant.search_similar.await_args.kwargs["filters"]
    assert sent_filters["max_runtime"] == 93
    assert sent_filters["include_genres"] == ["Drama"]
    assert len(out["results"]) == 1
    assert out["results"][0]["vectorbox_score"] == 84.5
    assert out["results"][0]["title_es"] == "Clásico corto"
    assert out["intent"]["max_runtime_minutes"] == 93
