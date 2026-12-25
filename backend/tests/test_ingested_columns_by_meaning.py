"""Lo que escribe la ingesta se lee por lo que significa (auditoría del 2026-11-21).

Tres lecturas que tomaban una columna por otra cosa, sin un error:

- `created_at` es el momento del import, no una recencia: los 1.737 puntuados de un
  usuario compartían 83 segundos distintos. "Why this film" se quedaba con los 300
  más nuevos por esa columna, y entre ellos había 26 de sus 275 películas de 4,5★
  o más; el mapa de gusto cortaba igual a 450.
- La exportación a Letterboxd de lo marcado en la web escribía `created_at` como
  `WatchedDate`: 47 entradas de diario el mismo 2026-08-10 para un usuario, que el
  siguiente ZIP habría traído de vuelta como fechas de visionado reales.
- La fila «Available on Your Services» ordenaba lo que no tiene Q con una fórmula
  sobre `vote_average`: una película con un solo voto de 10 salía con 85.

Las consultas se ejecutan de verdad (SQLite en memoria); el resto, con la base de datos
como único stub.
"""
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import create_engine, text

from models.database import Movie, UserRating
from models.schemas import TokenResponse
from routers.recommendations import _space_queries, _why_library_query, export_web_watches_csv
from services import recommendation_engine
from services.recommendation_engine import RecommendationEngine

T0 = datetime(2026, 5, 1)


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE user_ratings (id INTEGER, user_id INTEGER, movie_id INTEGER, rating REAL,"
            " watched_date TIMESTAMP, created_at TIMESTAMP, is_rejected BOOLEAN, is_watchlist BOOLEAN,"
            " watchlist_rank INTEGER, is_liked BOOLEAN DEFAULT 0)"))
        conn.execute(text("CREATE TABLE movies (id INTEGER, tmdb_id INTEGER)"))
    return engine


def _add(engine, movie_id, *, created, rating=None, watched=None, wl_rank=None):
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO movies VALUES (:m, :m)"), {"m": movie_id})
        conn.execute(text(
            "INSERT INTO user_ratings VALUES (:m, 1, :m, :r, :w, :c, 0, :wl, :rank, 0)"),
            {"m": movie_id, "r": rating, "w": watched, "c": created,
             "wl": wl_rank is not None, "rank": wl_rank})


def _movie_ids(engine, stmt):
    with engine.connect() as conn:
        return set(conn.execute(stmt.with_only_columns(UserRating.movie_id)).scalars().all())


def test_why_keeps_the_loved_films_whatever_their_import_order(db):
    # 300 so-so ratings imported last, one 5★ imported first.
    _add(db, 1, created=T0, rating=5.0)
    for i in range(2, 302):
        _add(db, i, created=T0 + timedelta(seconds=i), rating=2.5)
    assert 1 in _movie_ids(db, _why_library_query(user_id=1, tmdb_id=999))


def test_why_looks_at_the_whole_library(db):
    """2026-12-25: only the 400 best rated were compared. With 1,126 liked films, the closest one was outside them for
    44% of the recommended films, and another took its place."""
    for i in range(1, 452):
        _add(db, i, created=T0, rating=5.0)
    _add(db, 900, created=T0, rating=3.5)
    assert 900 in _movie_ids(db, _why_library_query(user_id=1, tmdb_id=999))


def test_the_taste_map_keeps_what_was_watched_and_added_last(db):
    # Library: the film watched last was imported first.
    _add(db, 1, created=T0, rating=3.0, watched=datetime(2026, 11, 1))
    for i in range(2, 452):
        _add(db, i, created=T0 + timedelta(seconds=i), rating=3.0, watched=datetime(2020, 1, 1))
    # Watchlist: rank 1 (added last on Letterboxd) was imported first.
    _add(db, 1000, created=T0, wl_rank=1)
    for i in range(1001, 1151):
        _add(db, i, created=T0 + timedelta(seconds=i), wl_rank=i)

    rated_q, watch_q = _space_queries(user_id=1)
    assert 1 in _movie_ids(db, rated_q)
    assert 1000 in _movie_ids(db, watch_q)


@pytest.mark.asyncio
async def test_the_letterboxd_export_carries_no_made_up_watch_date():
    rows = [SimpleNamespace(letterboxd_uri="https://letterboxd.com/film/x/", title="X", year=2001,
                            created_at=datetime(2026, 8, 10, 12, 0), rating=4.5)]
    db = Mock()
    db.execute = AsyncMock(return_value=SimpleNamespace(all=lambda: rows))
    resp = await export_web_watches_csv(
        current_user=TokenResponse(token="t", user_id=1, username="u"), db=db)
    body = "".join([chunk async for chunk in resp.body_iterator])

    assert "2026-08-10" not in body
    assert "X" in body  # the film itself is still exported
    # 2026-12-25: 32 films rated here reached Letterboxd as seen and without their rating.
    assert [line.split(",")[-1] for line in body.splitlines()] == ["Rating", "4.5"]


@pytest.mark.asyncio
async def test_available_now_puts_films_without_q_last(monkeypatch):
    def movie(mid, vbs, va, votes):
        m = Movie(tmdb_id=mid, title=f"m{mid}", vectorbox_score=vbs, vote_average=va, vote_count=votes)
        m.id = mid
        return m

    movies = [movie(1, 80.0, 7.5, 5000), movie(2, None, 10.0, 1), movie(3, 70.0, 7.0, 900)]
    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        conn.exec_driver_sql("CREATE TABLE movies (id INTEGER, tmdb_id INTEGER, vectorbox_score REAL, vote_average REAL)")
        conn.exec_driver_sql("CREATE TABLE user_ratings (movie_id INTEGER, user_id INTEGER, is_watchlist BOOLEAN, is_watched BOOLEAN)")
        for m in movies:
            conn.exec_driver_sql("INSERT INTO movies VALUES (?, ?, ?, ?)", (m.id, m.tmdb_id, m.vectorbox_score, m.vote_average))
            conn.exec_driver_sql("INSERT INTO user_ratings VALUES (?, 1, 1, 0)", (m.id,))
        conn.commit()

    async def execute(stmt):
        if len(stmt.selected_columns) == 2:  # the ordered ids: really sorted by a database
            with engine.connect() as conn:
                return Mock(all=Mock(return_value=conn.execute(stmt).all()))
        return Mock(scalars=lambda: SimpleNamespace(all=lambda: movies))

    class _Providers:
        def __init__(self, *_a):
            pass

        async def get_providers_batch(self, ids, _country):
            return {i: [{"provider_id": 8, "provider_name": "Netflix"}] for i in ids}

    monkeypatch.setattr(recommendation_engine, "ProviderService", _Providers)
    db = Mock()
    db.execute = execute

    section = await RecommendationEngine().get_available_now_section(
        user_id=1, db=db, tmdb=None, seen_ids=set(), country="ES", streaming_providers=[8])

    assert [it.id for it in section.items] == [1, 3, 2]
