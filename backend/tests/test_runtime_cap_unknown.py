"""Un tope de duración no deja pasar las películas de duración desconocida.

`runtime = 0` es el centinela de «no se sabe» en este catálogo (502 películas, 0 con
NULL; medido 2026-11-21). El gate de cortos ya lo sabía, pero los cinco sitios que
aplican «como mucho N minutos» comparaban `runtime <= N` a secas, y 0 <= 90: las 20
películas de duración desconocida que pasan el gate de calidad entraban en todo feed,
búsqueda o watchlist filtrado por duración. Uno de ellos hasta filtraba
`runtime IS NOT NULL`, la forma de «no se sabe» que aquí no existe. La sesión de grupo
y el filtro del RSS sí las dejaban fuera («tenemos 90 minutos»).

Cada prueba ejecuta el filtro de verdad sobre las tres clases de fila (desconocida,
cabe, no cabe) y cuenta lo que sale; ninguna lee el SQL como texto.
"""
from types import SimpleNamespace

import pytest
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams
from sqlalchemy import create_engine, select, text

from models.database import Movie
from models.schemas import FeedItem, FeedSection
from services import feed_service
from services.qdrant_service import QdrantService
from services.recommendation_engine import (
    _movie_filter_clauses,
    apply_rail_filters,
    runtime_at_most,
)

# tmdb_id -> runtime: desconocida, cabe en 90, no cabe en 90.
RUNTIMES = {1: 0, 2: 85, 3: 120}


@pytest.fixture
def sqlite_movies():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE movies (id INTEGER, tmdb_id INTEGER, runtime INTEGER)"))
        for tmdb_id, runtime in RUNTIMES.items():
            conn.execute(text("INSERT INTO movies VALUES (:i, :i, :r)"), {"i": tmdb_id, "r": runtime})
    return engine


def _run(engine, stmt):
    with engine.connect() as conn:
        return set(conn.execute(stmt).scalars().all())


def test_las_tres_vias_sql_dejan_fuera_la_duracion_desconocida(sqlite_movies):
    base = select(Movie.tmdb_id)
    via_rail = _run(sqlite_movies, apply_rail_filters(base, {"max_runtime": 90}))
    via_clauses = _run(sqlite_movies, base.where(*_movie_filter_clauses({"max_runtime": 90})))
    via_watchlist = _run(sqlite_movies, base.where(runtime_at_most(90)))
    assert via_rail == via_clauses == via_watchlist == {2}


@pytest.mark.asyncio
async def test_el_postfiltro_del_feed_deja_fuera_la_duracion_desconocida(monkeypatch):
    rows = [SimpleNamespace(tmdb_id=t, id=t, runtime=r, year=2000, vectorbox_score=80.0,
                            genres=[], mood_gravedad=0.0, mood_humanidad=0.0, vote_count=1000)
            for t, r in RUNTIMES.items()]
    # Tres de cada clase para que la fila no caiga por MIN_FILTERED_SECTION_ITEMS.
    rows += [SimpleNamespace(**{**vars(r), "tmdb_id": r.tmdb_id + 10 * k, "id": r.id + 10 * k})
             for k in (1, 2) for r in rows[:3]]

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, _stmt):
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))

    monkeypatch.setattr(feed_service, "AsyncSessionLocal", _Session)
    section = FeedSection(id="random", title="t", items=[FeedItem(id=r.tmdb_id, title="t") for r in rows])
    out = await feed_service._post_filter_sections([section], {"max_runtime": 90}, None, "ES", tmdb=None)

    kept = {RUNTIMES[it.id % 10] for s in out for it in s.items}
    assert kept == {85}


@pytest.mark.asyncio
async def test_qdrant_deja_fuera_la_duracion_desconocida():
    svc = QdrantService.__new__(QdrantService)
    svc.client = AsyncQdrantClient(location=":memory:")
    await svc.client.create_collection(
        QdrantService.COLLECTION_NAME,
        vectors_config=VectorParams(size=QdrantService.VECTOR_SIZE, distance=Distance.COSINE),
    )
    vec = [1.0] + [0.0] * (QdrantService.VECTOR_SIZE - 1)
    await svc.client.upsert(QdrantService.COLLECTION_NAME, points=[
        PointStruct(id=t, vector=vec, payload={"tmdb_id": t, "runtime": r, "has_enriched_embedding": True})
        for t, r in RUNTIMES.items()
    ])

    hits = await svc.search_similar(vec, limit=10, score_threshold=0.0, filters={"max_runtime": 90})
    # Control positivo: si la búsqueda fallara devolvería [] y lo de abajo pasaría solo.
    assert {h["movie_id"] for h in hits} == {2}
    await svc.client.close()
