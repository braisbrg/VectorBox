"""The 24 ideas of the study of 2026-12-24, in both languages, through the real search and with the model unplugged.

What `test_phrase_rules.py` cannot see: that the ten films a phrase brings are what it asked for. Each check reads the row
of the catalogue. Before the rules, with the model, "cine alemán" brought documentaries and "las mejores de Kurosawa"
none of his; without it (its quota is 100 requests a day) most were searched word by word.

    docker compose exec backend python -m pytest tests/test_magic_box_without_model_integration.py -m integration -q
"""
import re

import pytest
import pytest_asyncio
from sqlalchemy import select

import routers.search as search_router
from config import AsyncSessionLocal, engine
from models.database import Movie
from services.embedding_service import EmbeddingService
from services.phrase_lexicon import load_known
from services.phrase_words import AWARD_FILMS
from services.qdrant_service import QdrantService
from services.recommendation_engine import available_on
from services.tmdb_client import TMDBClient

pytestmark = pytest.mark.integration


def _said(m):
    return " ".join([" | ".join(m.keywords or []), m.overview or "", m.cinematic_description or ""]).lower()


def about(*words):
    return lambda m: any(w in _said(m) for w in words)


def made_in(*countries):
    return lambda m: bool(set(m.omdb_countries or []) & set(countries))


def credits(column, name):
    return lambda m: any(name in p.lower() for p in getattr(m, column) or [])


def between(first, last):
    return lambda m: first <= (m.year or 0) <= last


def genre(name):
    return lambda m: name in (m.genres or [])


def both(*checks):
    return lambda m: all(check(m) for check in checks)


PANEL = {
    "silent": ("cine mudo", "silent films", lambda m: "None" in (m.omdb_languages or []) or (m.year or 9999) <= 1929),
    "german": ("cine alemán", "German cinema", made_in("Germany", "West Germany", "East Germany")),
    "soviet": ("cine soviético", "Soviet cinema", made_in("Soviet Union")),
    "iranian": ("cine iraní", "Iranian films", made_in("Iran")),
    "hong kong": ("acción de Hong Kong", "Hong Kong action movies", made_in("Hong Kong")),
    "nordic": ("policíaco nórdico", "Nordic noir", made_in("Sweden", "Denmark", "Norway", "Finland", "Iceland")),
    "actor": ("películas con Al Pacino", "movies with Al Pacino", credits("cast", "al pacino")),
    "actress": ("thrillers con Isabelle Huppert", "thrillers starring Isabelle Huppert", credits("cast", "isabelle huppert")),
    "director": ("las mejores de Kurosawa", "best Kurosawa movies", credits("directors", "kurosawa")),
    "like, a comedy": ("como Alien pero en comedia", "like Alien but a comedy", genre("Comedy")),
    "no ghosts": ("terror en una casa aislada sin fantasmas", "horror in an isolated house without ghosts",
                  both(genre("Horror"), lambda m: not about("ghost", "haunt", "supernatural", "spirit")(m))),
    "mafia": ("mafia que no sea americana", "mafia movies that are not American",
              both(about("mafia", "gangster", "mob", "yakuza", "camorra", "triad"), lambda m: (m.omdb_countries or ["?"])[0] not in ("United States", "USA"))),
    "sisters": ("dos hermanas que pierden a su madre", "two sisters who lose their mother", about("sister")),
    "trials": ("juicios de los 90", "90s courtroom movies", both(between(1990, 1999), about("court", "trial", "lawyer", "attorney"))),
    "loop": ("la del tío que revive el mismo día", "the one where a man relives the same day", about("time loop", "same day", "relive", "repeat")),
    "black and white": ("en blanco y negro modernas", "modern black and white films", both(between(1990, 2100), about("black and white"))),
    "long": ("épica de más de tres horas", "epic longer than three hours", lambda m: (m.runtime or 0) >= 170),
    "true": ("periodistas, basada en hechos reales", "journalists, based on a true story", about("journalis", "reporter", "newspaper")),
    "recent": ("terror de los últimos cinco años", "horror from the last five years", both(between(2020, 2100), genre("Horror"))),
    "cry": ("quiero llorar", "make me cry", about("grief", "loss", "death", "mourn", "tragic", "heartbreak", "terminal", "tear")),
    "women": ("dirigidas por mujeres", "directed by women", about("woman director")),
}
NETFLIX = ("comedias en Netflix", "comedies on Netflix")


@pytest_asyncio.fixture(autouse=True)
async def _fresh_pool():
    """As in `test_search_quality_panel.py`: a pooled connection dies with the loop of the test that opened it."""
    await engine.dispose()
    yield
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("query, studio, expected", [
    ("películas de Pixar que hagan llorar", "Pixar", {"Up", "Toy Story 3", "Inside Out"}),
    ("animes tristes de Studio Ghibli", "Studio Ghibli", {"Grave of the Fireflies"}),
])
async def test_the_saddest_of_a_studio(monkeypatch, query, studio, expected):
    """Pixar's was empty and Ghibli's had two films."""
    monkeypatch.setattr(search_router, "parse_user_intent_cached", None)  # calling it would fail
    async with AsyncSessionLocal() as db:
        await load_known(db)
        response = await search_router._run_natural_search(
            search_router.SearchRequest(query=query), None, db, TMDBClient(), QdrantService(), EmbeddingService())
        ids = [int(r["movie_id"]) for r in response.results[:10]]
        films = (await db.execute(select(Movie).where(Movie.tmdb_id.in_(ids)))).scalars().all()
    assert len(films) >= 8 and expected <= {m.title for m in films}
    assert all(studio in m.production_companies and not 0 < (m.runtime or 0) <= 40 for m in films)


@pytest.mark.asyncio
@pytest.mark.parametrize("query, award, chip", [
    ("ganadoras de la Palma de Oro", "palme d'or", "Palma de Oro"), ("ganadoras del Goya a la mejor película", "goya best film", "Goya a la mejor película"),
])
async def test_only_the_winners(monkeypatch, query, award, chip):
    """Until 2026-12-25 the phrase was told that it could not be done and the best of the whole catalogue came out."""
    monkeypatch.setattr(search_router, "parse_user_intent_cached", None)
    async with AsyncSessionLocal() as db:
        await load_known(db)
        response = await search_router._run_natural_search(
            search_router.SearchRequest(query=query), None, db, TMDBClient(), QdrantService(), EmbeddingService())
    assert len(response.results) == 20 and {int(r["movie_id"]) for r in response.results} <= set(AWARD_FILMS[award])
    assert response.intent["labels"] == {award: chip}


@pytest.mark.asyncio
async def test_short_gives_way_before_the_theme_does(monkeypatch):
    """Spain's quinqui films start at 95 minutes: held to our 90, the list had none of them and began with *Muerte de un ciclista*."""
    monkeypatch.setattr(search_router, "parse_user_intent_cached", None)

    async def ask(query):
        return await search_router._run_natural_search(
            search_router.SearchRequest(query=query), None, db, TMDBClient(), QdrantService(), EmbeddingService())

    async with AsyncSessionLocal() as db:
        await load_known(db)
        quinqui = await ask("una película de cine quinqui español antiguo corto")
        zombies = await ask("cine de zombis corto")
        in_minutes = await ask("cine quinqui español antiguo de menos de 90 minutos")
    assert {"Navajeros", "Deprisa, deprisa"} <= {r["title_es"] or r["title"] for r in quinqui.results[:4]}
    assert quinqui.intent["max_runtime_minutes"] == 105
    assert zombies.intent["max_runtime_minutes"] == 90  # there are plenty
    assert in_minutes.intent["max_runtime_minutes"] == 90  # that limit is the reader's


@pytest.mark.asyncio
async def test_a_bafta_nominee_did_not_win_one(monkeypatch):
    """OMDb writes "Nominated for 2 BAFTA Awards" too, and any film whose text said BAFTA counted as a winner."""
    monkeypatch.setattr(search_router, "parse_user_intent_cached", None)
    async with AsyncSessionLocal() as db:
        await load_known(db)
        response = await search_router._run_natural_search(
            search_router.SearchRequest(query="thrillers ganadores del BAFTA"), None, db, TMDBClient(), QdrantService(), EmbeddingService())
        ids = [int(r["movie_id"]) for r in response.results]
        films = (await db.execute(select(Movie).where(Movie.tmdb_id.in_(ids)))).scalars().all()
    assert len(films) >= 8
    assert not [m.title for m in films if m.tmdb_id not in AWARD_FILMS["bafta"] and not re.match(r"Won \d+ BAFTA", m.awards_text or "")]


@pytest.mark.asyncio
async def test_the_study_panel_without_the_model(monkeypatch):
    asked_the_model = []

    async def unplugged(_redis, query, **_kw):
        asked_the_model.append(query)
        raise RuntimeError("unplugged")

    monkeypatch.setattr(search_router, "parse_user_intent_cached", unplugged)
    right = {"es": {}, "en": {}}
    async with AsyncSessionLocal() as db:
        await load_known(db)
        services = TMDBClient(), QdrantService(), EmbeddingService()

        async def first_ten(query):
            response = await search_router._run_natural_search(search_router.SearchRequest(query=query), None, db, *services)
            return [int(r["movie_id"]) for r in response.results[:10]]

        for name, (spanish, english, check) in PANEL.items():
            for language, query in (("es", spanish), ("en", english)):
                ids = await first_ten(query)
                films = (await db.execute(select(Movie).where(Movie.tmdb_id.in_(ids)))).scalars().all()
                right[language][name] = sum(check(m) for m in films)
        for language, query in zip(("es", "en"), NETFLIX):
            ids = await first_ten(query)
            right[language]["netflix"] = len((await db.execute(select(Movie.id).where(Movie.tmdb_id.in_(ids), available_on([8], "ES")))).all())

    # 209 of 220 in Spanish and 211 in English the day it was written. The catalogue grows every night: the floor leaves room.
    for language, by_idea in right.items():
        assert sum(by_idea.values()) >= 200, (language, by_idea)
    assert len(asked_the_model) <= 1, asked_the_model
