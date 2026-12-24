"""What a card says about a film is true and the same behind every door (review of 2026-12-23)."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from models.database import Movie
from services.provider_service import provider_names
from services.recommendation_engine import RecommendationEngine
from services.rss_service import RSSService
from utils.scoring import normalize_film_similarity_score


@pytest.mark.asyncio
async def test_a_card_keeps_the_order_of_the_platforms_and_who_directed():
    """The platforms went through `list(set(...))`: a different order on every start, so the card named another one."""
    engine = RecommendationEngine.__new__(RecommendationEngine)
    film = Movie(tmdb_id=1, title="Volver", year=2006, genres=["Drama"], directors=["Pedro Almodóvar"], letterboxd_rating=4.0)
    names = ["Netflix", "Filmin", "MUBI", "FlixOlé", "Disney Plus", "SkyShowtime"]
    item = await engine.create_feed_item(film, None, "ES", None, streaming_providers=names)
    assert item.streaming_providers == names
    assert (item.genres, item.directors, item.letterboxd_rating) == (["Drama"], ["Pedro Almodóvar"], 4.0)


def test_a_platform_is_named_once():
    """2,057 films in Spain listed "Movistar Plus+ Ficción Total", most of them next to "Movistar Plus+"."""
    rows = lambda *names: [{"provider_id": i, "provider_name": n} for i, n in enumerate(names)]
    assert provider_names(rows("Movistar Plus+ Ficción Total", "Netflix", "Filmin", "Movistar Plus+")) == ["Netflix", "Filmin", "Movistar Plus+"]
    # On its own it is another subscription, so it keeps its name.
    assert provider_names(rows("Movistar Plus+ Ficción Total")) == ["Movistar Plus+ Ficción Total"]
    assert provider_names(rows("Netflix", "Netflix Standard with Ads", "Netflix")) == ["Netflix"]
    assert provider_names(None) == []


@pytest.mark.asyncio
async def test_a_group_match_is_the_closest_film_each_one_loved():
    """The group showed the cosine to each member's average as a percentage: "71%" for a random film, "73%" for
    a recommended one. Now it is the figure "more like this" gives between two films."""
    vectors = {1: [1.0, 0.0], 2: [0.0, 1.0], 3: [0.6, 0.8], 50: [0.8, 0.6]}
    svc = RSSService.__new__(RSSService)
    svc.qdrant = SimpleNamespace(get_vectors_batch=AsyncMock(side_effect=lambda ids: {i: vectors[i] for i in ids}))
    out = await svc._with_member_match([50], [
        {"username": "ana", "loved": [1, 2]}, {"username": "leo", "loved": [2]}, {"username": "sin_datos", "loved": []},
    ])
    assert out[0]["contributors"] == [
        {"username": "ana", "score": round(normalize_film_similarity_score(0.8))},
        {"username": "leo", "score": round(normalize_film_similarity_score(0.6))},
    ]
    assert out[0]["score"] == round(sum(c["score"] for c in out[0]["contributors"]) / 2)
