"""What the Magic Box does with a request on 2026-12-24, when it was measured phrase by phrase.

Three faults, each with its test: the order was the VBS order whatever was asked; "corta" set no running time in the
site's own example ("corta y rara, como las de Lanthimos" opened with a 141-minute film); and a request made only of
filters was compared with a bare word, so "cine francés" brought documentaries about cinema.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from routers.search import SearchRequest, _run_natural_search
from services.nlp_search import FILTERS_ONLY, MovieSearchIntent, finalize_intent
from services.phrase_rules import Known
from services.search_pipeline import hydrate_and_rank_results


@pytest.mark.asyncio
@pytest.mark.parametrize("better_match, other", [
    # The road movie nobody argues with came third, behind a better scored one.
    (("Easy Rider", 0.60, 81), ("Paris, Texas", 0.56, 94)),
    # And quality keeps its say: the closest film of "folk horror" is a poor one.
    (("Viy", 0.642, 72), ("Evil Eye", 0.651, 49)),
])
async def test_what_fits_best_opens_the_row_unless_it_is_poor(better_match, other):
    films = {i: film for i, film in enumerate((other, better_match), start=1)}
    rows = [SimpleNamespace(
        id=i, tmdb_id=i, vectorbox_score=vbs, imdb_rating=None, metacritic_rating=None, title_es=None, overview_es=None,
        is_excluded=False, is_adult=False, is_upcoming=False,
    ) for i, (_, _, vbs) in films.items()]
    db = MagicMock(execute=AsyncMock(return_value=MagicMock(scalars=lambda: MagicMock(all=lambda: rows))))
    providers = MagicMock(return_value=MagicMock(get_providers_batch=AsyncMock(return_value={})))

    results = await hydrate_and_rank_results(
        [{"movie_id": i, "score": cos, "metadata": {"tmdb_id": i, "title": title, "overview": "x", "poster_path": "/p.jpg"}}
         for i, (title, cos, _) in films.items()],
        "the request", MovieSearchIntent(semantic_query="x", reasoning="t", include_genres=["Drama"]), "ES", db, MagicMock(),
        provider_service_cls=providers, es_filter_fn=list,
    )

    assert [r["title"] for r in results] == [better_match[0], other[0]]


@pytest.mark.parametrize("query, minutes", [
    ("corta y rara, como las de Lanthimos", (40, 90)),
    ("algo de terror que no sea muy largo", (40, 90)),
    ("thriller corto", (40, 90)),
    ("something short and weird", (40, 90)),
    ("short comedy", (40, 90)),
    ("cortos de animación", (None, 40)),
    ("short films about love", (None, 40)),
    # Not a running time: a verb, a comparison (the reference film's own cap handles it), a title, a distance.
    ("un asesino que corta cabezas", (None, None)),
    ("una mujer corta con su marido", (None, None)),
    ("como Drive pero más corta", (None, None)),
    ("The Big Short", (None, None)),
    ("drama sobre una relación a distancia", (None, None)),
])
def test_short_is_a_running_time(query, minutes):
    intent = finalize_intent(MovieSearchIntent(semantic_query="x", reasoning="t"), query)
    assert (intent.min_runtime_minutes, intent.max_runtime_minutes) == minutes


def test_the_minutes_the_parser_read_are_kept():
    intent = finalize_intent(MovieSearchIntent(semantic_query="x", reasoning="t", max_runtime_minutes=20), "algo corto de 20 minutos")
    assert (intent.min_runtime_minutes, intent.max_runtime_minutes) == (None, 20)


def test_like_someone_does_not_ask_for_their_own_films():
    """The parser sometimes answered with a film of theirs and the person: the site's own example gave 0 results."""
    intent = finalize_intent(MovieSearchIntent(
        semantic_query="surreal", reasoning="t", reference_movie="The Lobster", crew_role="director", crew_name="Yorgos Lanthimos",
    ), "corta y rara, como las de Lanthimos")
    assert (intent.reference_movie, intent.crew_role, intent.crew_name) == ("The Lobster", None, None)


@pytest.mark.asyncio
async def test_a_reference_with_nothing_near_falls_back_to_the_subject():
    intent = MovieSearchIntent(semantic_query="surreal", reasoning="t", reference_movie="The Lobster", max_runtime_minutes=45)
    film = SimpleNamespace(tmdb_id=1, title="The Lobster", runtime=119)
    qdrant = MagicMock(search_similar=AsyncMock(return_value=[]))
    with patch("routers.search._pick_reference_movie", AsyncMock(return_value=film)), \
         patch("routers.search._item_to_item_search", AsyncMock(return_value={"results": [], "intent": {}, "hidden_watched": 0})), \
         patch("routers.search.load_vocabulary", AsyncMock(return_value=frozenset())):
        await _run_natural_search(
            SearchRequest(query="x", forced_intent=intent), None, MagicMock(), MagicMock(), qdrant,
            MagicMock(generate_embedding=lambda *a, **k: np.ones(768)),
        )
    qdrant.search_similar.assert_awaited()


async def _search(query: str, in_the_catalogue: int):
    films = [SimpleNamespace(
        tmdb_id=i, title=f"Film {i}", overview="", poster_path="/p.jpg", year=1990, runtime=80, genres=["Drama"],
        vote_average=8.0, vectorbox_score=90, title_es=None, overview_es=None,
    ) for i in range(in_the_catalogue)]
    qdrant = MagicMock(search_similar=AsyncMock(return_value=[]))
    pick = AsyncMock(return_value=films)
    with patch("routers.search._catalogue_selection", pick), \
         patch("routers.search.load_known", AsyncMock(return_value=Known())), \
         patch("routers.search._pick_reference_movie", AsyncMock(return_value=None)), \
         patch("routers.search.load_vocabulary", AsyncMock(return_value=frozenset())):
        db = MagicMock(execute=AsyncMock(return_value=MagicMock(scalars=lambda: MagicMock(all=list))))
        response = await _run_natural_search(
            SearchRequest(query=query), None, db, MagicMock(), qdrant, MagicMock(generate_embedding=lambda *a, **k: np.ones(768)),
        )
    return response, pick, qdrant


@pytest.mark.asyncio
@pytest.mark.parametrize("query, asked", [
    ("cine francés", {"countries": ["France"]}),
    # English took the long way round, and "science fiction" opened with six films of space sagas.
    ("french cinema", {"countries": ["France"]}),
    ("science fiction", {"genres": ["Science Fiction"]}),
    ("animated short films", {"genres": ["Animation"], "max_runtime_minutes": 40}),
    # Star Trek and Dune, in both languages.
    ("anime de ciencia ficción", {"genres": ["Animation", "Science Fiction"], "countries": ["Japan"], "require_all_genres": True}),
    ("sci-fi anime", {"genres": ["Animation", "Science Fiction"], "countries": ["Japan"], "require_all_genres": True}),
    ("una peli corta", {"min_runtime_minutes": 40, "max_runtime_minutes": 90}),
    ("documentales", {"genres": ["Documentary"], "exclude_genres": []}),
])
async def test_filters_without_a_subject_pick_from_the_catalogue(query, asked):
    response, pick, qdrant = await _search(query, in_the_catalogue=12)
    assert len(response.results) == 12
    assert {k: pick.await_args.kwargs[k] for k in asked} == asked
    qdrant.search_similar.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_narrow_request_still_searches_when_the_catalogue_has_few():
    """"western coreano": two good ones in the catalogue must not be the whole answer."""
    _, _, qdrant = await _search("western coreano", in_the_catalogue=2)
    qdrant.search_similar.assert_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("in_the_catalogue, bounded", [(0, False), (12, True)])
async def test_a_tone_no_film_reaches_orders_the_list_instead_of_emptying_it(in_the_catalogue, bounded):
    """"Películas de Pixar que hagan llorar" came back empty (2026-12-24): "moving" is a bound over the whole catalogue and
    the gravest of Pixar's 134 films is at 56 of the 60 it asks for."""
    response, pick, qdrant = await _search("películas de Pixar que hagan llorar", in_the_catalogue)
    assert bool(response.intent.get("mood_bounds")) is bounded
    assert response.intent["production_companies"] and response.intent["mood"] == "moving"
    if bounded:
        qdrant.search_similar.assert_not_awaited()
    else:
        assert "production_companies" in qdrant.search_similar.await_args.kwargs["filters"]
        assert "moving" in response.intent["semantic_query"]


@pytest.mark.parametrize("asked, left_out", [({}, 40), ({"max_runtime_minutes": 90}, 40), ({"max_runtime_minutes": 40}, None)])
def test_shorts_only_when_asked_for(asked, left_out):
    """Six of the first twelve for that phrase were shorts, and the same request without a tone brought none."""
    from services.search_pipeline import build_qdrant_filters

    filters = build_qdrant_filters(MovieSearchIntent(semantic_query="x", reasoning="t", **asked), [], [])
    assert filters.get("exclude_shorts_to") == left_out


@pytest.mark.asyncio
async def test_leaving_shorts_out_keeps_the_films_of_unknown_length():
    """`runtime = 0` is "not known": 505 films (2026-08-18)."""
    from qdrant_client import AsyncQdrantClient
    from qdrant_client.models import Distance, PointStruct, VectorParams

    from services.qdrant_service import QdrantService

    service, vector = QdrantService.__new__(QdrantService), [1.0] * QdrantService.VECTOR_SIZE
    service.client = AsyncQdrantClient(location=":memory:")
    await service.client.create_collection(service.COLLECTION_NAME, vectors_config=VectorParams(size=len(vector), distance=Distance.COSINE))
    await service.client.upsert(service.COLLECTION_NAME, [
        PointStruct(id=runtime + 1, vector=vector, payload={"runtime": runtime, "has_enriched_embedding": True}) for runtime in (0, 8, 40, 41, 120)])
    hits = await service.search_similar(query_vector=vector, limit=9, score_threshold=0.0, filters={"exclude_shorts_to": 40})
    assert sorted(h["movie_id"] - 1 for h in hits) == [0, 41, 120]


@pytest.mark.parametrize("cleared, words, reasoning", [
    ({"include_genres"}, "films", FILTERS_ONLY),
    ({"countries"}, "Comedy", FILTERS_ONLY),
])
def test_a_label_taken_off_stops_being_searched(cleared, words, reasoning):
    """Taking "comedy" off "comedias de los 80 con Bill Murray" went on looking for the word "Comedy"."""
    from routers.search import _without

    left = _without(MovieSearchIntent(semantic_query="Comedy", include_genres=["Comedy"], countries=["France"], reasoning=FILTERS_ONLY), cleared)
    assert (left.semantic_query, left.reasoning) == (words, reasoning)
