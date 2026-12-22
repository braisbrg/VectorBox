"""A backup has to come back, and a bad one must not touch what is live (found 2026-12-22).

`restore_manager` had never been run against a database with data in it. It replayed a plain dump
over the existing tables with no ON_ERROR_STOP, so every statement failed, psql still ended with 0
and the summary said `postgres=True` with nothing restored. The command that closed the other
connections was a syntax error, and the Qdrant collection was deleted before its replacement was
loaded. The only test looked at the text of that command.

`integration`: needs the live Postgres and Qdrant servers. It works on a database and collections
of its own, named `it_restore*`, and drops them at the end.
"""
import os
import subprocess

import httpx
import pytest

from scripts import restore_manager as rm

DB = "it_restore"


def _psql(db, sql):
    env = {**os.environ, "PGPASSWORD": os.environ.get("PGPASSWORD") or rm._PG_PASSWORD}
    out = subprocess.run(
        ["psql", "-X", "-At", "-h", rm.PG_HOST, "-U", rm.PG_USER, "-d", db, "-v", "ON_ERROR_STOP=1", "-c", sql],
        env=env, check=True, capture_output=True, text=True,
    )
    return out.stdout.split()


def _drop_databases():
    for name in _psql("postgres", f"SELECT datname FROM pg_database WHERE datname LIKE '{DB}%'"):
        _psql("postgres", f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture
def database(monkeypatch, tmp_path):
    _drop_databases()
    _psql("postgres", f"CREATE DATABASE {DB}")
    _psql(DB, "CREATE EXTENSION pg_trgm; CREATE TABLE films (id int PRIMARY KEY, title text);"
              "INSERT INTO films VALUES (1, 'Heat'), (2, 'Solaris'), (3, 'Alien')")
    monkeypatch.setattr(rm, "PG_DB", DB)
    dump = tmp_path / "postgres_dump_it.sql"
    env = {**os.environ, "PGPASSWORD": os.environ.get("PGPASSWORD") or rm._PG_PASSWORD}
    subprocess.run(["pg_dump", "-h", rm.PG_HOST, "-U", rm.PG_USER, "-d", DB, "-f", str(dump)], env=env, check=True)
    _psql(DB, "DELETE FROM films WHERE id = 1; UPDATE films SET title = 'changed' WHERE id = 2")
    yield dump
    _drop_databases()


@pytest.mark.integration
def test_the_dump_replaces_the_live_data_with_a_connection_open(database):
    env = {**os.environ, "PGPASSWORD": os.environ.get("PGPASSWORD") or rm._PG_PASSWORD}
    backend = subprocess.Popen(  # what the backend's pool looks like from the server
        ["psql", "-X", "-h", rm.PG_HOST, "-U", rm.PG_USER, "-d", DB, "-c", "SELECT pg_sleep(60)"],
        env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        assert rm.restore_postgres(database) is True
        assert _psql(DB, "SELECT title FROM films ORDER BY id") == ["Heat", "Solaris", "Alien"]
        assert _psql(f"{DB}_before_{rm.STAMP}", "SELECT count(*) FROM films") == ["2"]
    finally:
        backend.kill()
        backend.wait()


@pytest.mark.integration
def test_a_broken_dump_leaves_the_live_data_alone(database):
    broken = database.read_text(encoding="utf-8").replace("2\tSolaris", "not-a-number\tSolaris")
    database.write_text(broken, encoding="utf-8")
    assert rm.restore_postgres(database) is False
    assert _psql(DB, "SELECT title FROM films ORDER BY id") == ["changed", "Alien"]


@pytest.mark.integration
def test_the_snapshot_is_loaded_before_the_alias_moves(monkeypatch, tmp_path):
    url, alias, first = rm.QDRANT_URL, "it_restore_movies", "it_restore_v1"
    monkeypatch.setattr(rm, "COLLECTION_NAME", alias)

    def points():
        return httpx.get(f"{url}/collections/{alias}", timeout=30).json()["result"]["points_count"]

    try:
        httpx.put(f"{url}/collections/{first}", json={"vectors": {"size": 2, "distance": "Cosine"}}, timeout=60).raise_for_status()
        httpx.put(f"{url}/collections/{first}/points?wait=true", timeout=60, json={
            "points": [{"id": i, "vector": [1, i]} for i in (1, 2, 3)]}).raise_for_status()
        httpx.post(f"{url}/collections/aliases", timeout=60, json={
            "actions": [{"create_alias": {"collection_name": first, "alias_name": alias}}]}).raise_for_status()
        name = httpx.post(f"{url}/collections/{first}/snapshots", timeout=60).json()["result"]["name"]
        snapshot = tmp_path / "qdrant_snapshot_it.snapshot"
        snapshot.write_bytes(httpx.get(f"{url}/collections/{first}/snapshots/{name}", timeout=60).content)
        httpx.post(f"{url}/collections/{first}/points/delete?wait=true", json={"points": [1, 2]}, timeout=60).raise_for_status()

        garbage = tmp_path / "bad.snapshot"
        garbage.write_bytes(b"not a snapshot")
        assert rm.upload_qdrant(garbage) is None
        assert points() == 1

        restored = rm.upload_qdrant(snapshot)
        assert points() == 1
        assert rm.switch_qdrant(restored) is True
        assert points() == 3
    finally:
        httpx.post(f"{url}/collections/aliases", json={"actions": [{"delete_alias": {"alias_name": alias}}]}, timeout=60)
        for name in (first, f"{alias}_restored_{rm.STAMP}"):
            httpx.delete(f"{url}/collections/{name}", timeout=60)
