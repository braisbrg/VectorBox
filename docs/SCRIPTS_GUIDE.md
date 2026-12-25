# VectorBox Scripts Guide

A comprehensive inventory of maintenance, security, and utility scripts for the internal DevOps / Architecture team.

## 🐍 Backend Maintenance Scripts
All Python scripts located in `backend/scripts/`. Run these via Docker execution.

| Script | Description | Command (Safe to Run) |
| :--- | :--- | :--- |
| **`maintenance_orchestrator.py`** | **Master Orchestrator.** Runs the full DB maintenance pipeline in 14 phases respecting OMDb daily budget (`api_budget` table) and Groq daily limits. Phases: (1) refresh_metadata for missing `imdb_vote_count` or stale, (2) embedding_audit for NULL `embedding_quality_score`, (3) embedding_repair via Groq for low-quality / not-yet-enriched, (4) backfill cinematic descriptions, (5) reset user clusters, (6) recalc VBS from DB columns (no API — catches films Phase 1 didn't refresh and propagates formula changes) **y sincroniza el payload `vectorbox_score` de Qdrant, que es el que lee el slider de Q y el feed filtrado — diffea contra Qdrant, así que repara la deriva vieja además de no crear nueva**, (7) vector_presence_check — diffs DB vs Qdrant point IDs and re-upserts the missing ones from stored text, (8) popular_refresh — scrapes Letterboxd "Popular This Week" (sin fallback: Trakt murió 2026-08-06) y escribe la caché Redis de la sección "Popular on Letterboxd", (9) neighbor_table, (10) seed_new, (11) streaming_changes, (12) integrity — payload, vectors and Letterboxd URIs against their source (`check_integrity.py`). Stops gracefully on budget exhaustion. Resumable across runs. | `docker-compose exec backend python scripts/maintenance_orchestrator.py [--phases 1,2,3,6,7,8] [--omdb-budget 1000] [--embed-limit 500] [--dry-run]` |
| **`warm_showcase.py`** | **Landing Showcase Warmer.** Fills the `showcase:{version}:{slug}:{lang}` Redis cache that `GET /api/search/showcase` serves — that endpoint is a pure cache reader (503 on a miss, never computes) so the landing's input set stays closed. Drives the real `/api/search/try` pipeline over HTTP — the same public door a visitor gets, so the cache can never be warmer than the product — sleeping 13s between calls to respect its 5/min limit. Refuses answers below `MIN_RESULTS=6` and never lets a degraded (parser-fallback) run overwrite a healthy cached entry. (`MIN_MEAN_SCORE=55` also lived here and was deleted 2026-08-11: it read a scale whose minimum is 60, so it could never fire. The only magnitude guard left is `tests/test_similarity_scale.py`.) **Ya NO hace falta en cada deploy**: el job `warm_showcase_if_cold` de `backend/scheduler.py` calienta lo que falte a los 3 min del arranque y cada 6 h. Se ejecuta a mano para forzar un recalentado, y conviene mirar su salida tras cambiar `SHOWCASE_QUERIES`, los embeddings o el ranking. | `docker-compose exec backend python scripts/warm_showcase.py [--dry-run] [--slug grief] [--lang es]` |
| **`seed_db.py`** | **The Main Engine.** Uses `MovieFactory` to fetch movies from TMDB with **Spanish Metadata**, **Keywords**, and strict Pydantic **OMDb Ratings**. Upserts to Postgres + Qdrant. 11 discovery strategies covering TMDB Discover sorts, language slicing, production companies, and saga collections. See `--strategy` details below. | `docker-compose exec backend python scripts/seed_db.py --limit 100 --strategy popular` |
| **`refresh_metadata.py`** | **Metadata Refresher.** Fetches fresh `vote_count`, `vote_average`, `popularity`, `poster_path`, `genres`, `runtime` from TMDB and recalculates `vectorbox_score` for movies already in DB. Selects movies by age cohort. Use `--dry-run` to preview. | `docker-compose exec backend python scripts/refresh_metadata.py --strategy recent --limit 200` |
| **`enrich_vectors.py`** | **Data Fixer & LLM Embeddings.** Fetches missing keywords/credits from TMDB. Uses Groq to generate ~80-word cinematic descriptions and upserts 768d semantic vectors (`google/embeddinggemma-300m`). Run with `--enrich-embeddings` to process LLM upgrades. Model control: `--model-only <alias>` (single model, no fallback; aliases `gemini\|oss-120\|oss-20\|qwen3.6-27b` — **`qwen3-32b` y los Llama 70B/8B/Scout están decomisionados**, la cadena viva está en `services/llm_models.py`), `--chain a,b`, `--parallel`, `--smart`, `--reset-enrichment`. **Ritmo (2026-08-06):** el techo de Groq es de TOKENS, no de peticiones — `x-ratelimit-limit-tokens=8000`/min y ~510 por película, o sea **~15 películas/min**. `batch_delay` pasó de 2s a 30s para no depender del manejo de 429. **Salta las películas sin sinopsis usable** (`MIN_OVERVIEW_CHARS`): antes volvían en cada ejecución, fallaban siempre y disparaban el corte de 8-fallbacks reportándolo como «chain quota exhausted» con la cuota intacta. | `docker-compose exec backend python scripts/enrich_vectors.py --enrich-embeddings --chain qwen3.6-27b,oss-120 [--parallel]` |
| **`reset_profiles.py`** | **"The Refresh Button".** Forces a complete rebuild of User Clusters. Truncates `user_clusters` table and wipes Redis cache. | `docker-compose exec backend python scripts/reset_profiles.py` |
| **`eval_search.py`** | **Golden set de la Magic Box — el banco que aprueba o rechaza un cambio de ranking.** 12 consultas descriptivas con relevancia graduada (nDCG@10, Recall@20) + 10 de entidad (MRR@5). Determinista vía `forced_intent`: no gasta Groq y repite el mismo número. ⚠ Lee su docstring antes de comparar dos pasadas: mide ORDEN y no MAGNITUD, y **deriva cuando el backlog de enriquecimiento hace visibles películas nuevas** — usa `--json` y compara POR CONSULTA, nunca medias. | `docker compose exec backend python scripts/eval_search.py [--json] [--lexical on\|off] [--verbose]` |
| **`security_audit.py`** | **Security Audit.** Runs `pip-audit --require-hashes --disable-pip` against `requirements.lock`: the lock already pins everything with hashes, so pip does not re-resolve it (148 s → 11 s, same findings, measured 2026-11-03). torch gets its own pass by base version. Falls back to `pip freeze` + `--no-deps` if no lockfile is present. Advisories accepted on purpose are suppressed by ID, each with its reason. Runs in CI, not in a pre-commit hook. | `docker compose run --rm --no-deps backend python scripts/security_audit.py` |
| **`backup_manager.py`** | **Disaster Recovery.** Dumps Postgres (`pg_dump`), Qdrant (a snapshot of the `movies` collection) and Redis (as JSON, for reference), zips the three and keeps the last 5. The archive only gets its `.zip` name once complete, and the snapshot is deleted from the Qdrant server after the download. | `docker compose exec backend python scripts/backup_manager.py` |
| **`restore_manager.py`** | **Disaster Recovery.** Loads the archive's Postgres dump into a new database and its Qdrant snapshot into a new collection, and swaps them in only when both are whole: a bad archive changes nothing. The previous database (`vectorbox_before_<date>`) and collection stay until you drop them, so leave room for both. Redis is not restored: flush it, run `alembic upgrade head` and restart the backend afterwards. Exits 1 if anything failed; `--dry-run` only checks the archive. | `docker compose exec backend python scripts/restore_manager.py /app/backups/[file].zip` |
| **`check_integrity.py`** | **Integrity check.** Offline. Compares every Qdrant payload with `qdrant_payload(row)` (a missing key whose row value is empty does not count: absent and null filter alike), every library film's dense vector plus a random sample of the rest with the text production embeds today (`embedding_text`), and every `letterboxd_uri` with its row. Exits 1 while anything is off. `--repair` regenerates payloads and dense vectors from their source (`update_vectors`, the sparse vector is untouched); URIs are left to `reconcile_letterboxd_movies.py --fix`. After repairing vectors: re-cluster, mood and neighbour table. Born from the 2026-11-03 audit: 1,451 vectors of the raw recipe under the enriched flag and a payload stale in seven filters, none of which raised an error. | `docker compose run --rm --no-deps backend python scripts/check_integrity.py [--repair] [--sample 500] [--no-vectors]` |
| **`reconcile_letterboxd_movies.py`** | **Data Reconciliation.** Checks every film against its own `letterboxd_uri`, offline: a `letterboxd.com/tmdb/N` URI on a row whose `tmdb_id` is not N is a wrong match (certain); a URI shared by two rows, or a `/film/<slug>/` that does not resemble the title, is reported. `--fix` acts only on the certain case: it moves the `UserRating` rows to the film N and gives the wrong row its own URI. Exits 1 while a certain mismatch remains. It no longer searches TMDB by the row's own title, which could not see a wrong match and whose fix moved ratings onto the more popular homonym. | `docker compose run --rm --no-deps backend python scripts/reconcile_letterboxd_movies.py [--fix]` |
| **`recalc_vbs_from_db.py`** | **VBS Backfill (no API).** Recomputes `vectorbox_score` for every movie using existing DB columns (`imdb_rating`, `metacritic_rating`, `vote_average`, `imdb_vote_count`, `vote_count`) — **does NOT hit OMDb**. Run this after any change to the VBS formula in `omdb_client.py` to consolidate the catalogue in seconds. Reports updated/cleared/unchanged counts and average delta. | `docker compose exec backend python scripts/recalc_vbs_from_db.py` |
| **`reembed_catalog.py`** | **Bulk Re-embedding.** Regenerates Qdrant vectors for the entire catalogue using `cinematic_description` (preferred, ~99% coverage) or `overview + genres + keywords` (fallback). NEVER includes title — title-token leakage causes off-theme BYW/Magic Box neighbours. Model is `google/embeddinggemma-300m` (768-dim, gated HF — needs `HF_TOKEN`) and Qdrant collection `movies` is recreated at 768-dim if dimension mismatch is detected. After running, re-cluster with `reset_profiles.py --force` and flush Redis. ~10-20 min for 7500 films. No API hits. | `docker compose exec backend python scripts/reembed_catalog.py` |
| **`cleanup_anonymous_users.py`** | **Nightly Cron.** Deletes anonymous users inactive for ≥N days (default 90). CASCADE on `user_ratings` FK handles related cleanup. `--dry-run` previews, `--days N` overrides the threshold. | `docker compose exec backend python scripts/cleanup_anonymous_users.py [--dry-run] [--days 90]` |
| **`check_embeddings.py`** | **Embedding Sanity Check.** Compares stored Qdrant vectors against an embeddinggemma reference embedding built from the shared name-free recipe (`overview + genres + keywords` — see `backend/utils/embedding_reference.py`). Flags movies below cosine threshold as likely-corrupt. Flags: `--update-db` persist score, `--fix` re-enrich flagged, `--user-id` scope to one user, `--tmdb-id` check a single movie, `--recheck` re-run on movies that already have a score (default skips them), `--verbose` print reference text + first 5 dims of stored/reference vectors, `--threshold` let's you change the threshold value to flag movies | `docker-compose exec backend python scripts/check_embeddings.py --tmdb-id 129 --verbose --recheck --threshold 0.5` |
| **`compute_mood_axes.py`** | **Proyecta y estampa los ejes de mood.** Calcula el percentil 0-100 de `gravedad` y `humanidad` sobre todo el catálogo y lo escribe en Postgres **y** en el payload de Qdrant. Obligatorio tras tocar las anclas de `services/mood_axes.py`. Antes de ejecutarlo conviene medir la deriva: el 2026-08-19 el eje salió idéntico (Spearman 0,993/0,995, sesgo 0) y sólo el 4,17% de las películas cambiaron de banda. | `docker compose exec backend python scripts/compute_mood_axes.py [--dry-run]` |
| **`build_neighbor_table.py`** | **Tabla de vecinos precalculada.** Guarda los vecinos más cercanos de cada película una vez, para que la sincronización de grupo no consulte Qdrant por película en tiempo de petición. Re-ejecutar tras cualquier re-embed. Vive sólo en Redis: si un vaciado se la lleva, el job `neighbor_table` de `scheduler.py` la rehace (a los 5 min del arranque y cada 6 h). | `docker compose exec backend python scripts/build_neighbor_table.py` |
| **`load_film_awards.py`** | **Who won each award.** Writes `backend/data/film_awards.json` (award → TMDB ids), which is all the Magic Box knows of awards besides OMDb's count of Oscars. Wikidata (CC0) and the winners' categories of the English Wikipedia, read through Wikidata: about 40 queries, 1.5 min, no key. A list that comes back 10 % shorter than the one on disk, or with over 2,000 films, stops the run and writes nothing. Run it after the awards season and look at the diff. Its neighbour `tags_es.json` (the catalogue's tags in Spanish) comes from no script: it was translated once and is corrected by hand. | `docker compose run --rm --no-deps backend python scripts/load_film_awards.py` |
| **`sync_mdblist_ratings.py`** | **Letterboxd ratings.** Reads the Letterboxd average and vote count of each film from MDBList (`MDBLIST_API_KEY`), in batches of 100. Asks for films never synced first, and again after 30 days for those that came back without a rating or are from the last two years. It is phase 14 of the orchestrator. | `docker compose exec backend python scripts/sync_mdblist_ratings.py --limit 900 [--dry-run]` |
| **`sync_qdrant_payload.py`** | **Payload backfill (no API).** Rewrites the filter fields of the Qdrant payload from Postgres without touching the vectors. `--fill-missing` only looks at points that lack a key. | `docker compose exec backend python scripts/sync_qdrant_payload.py [--fill-missing] [--dry-run]` |
| **`gemini_batch_enrich.py`** | **Bulk descriptions through the Gemini Batch API** (paid, half price). `test` tries a few films, `submit` sends the job, `status --job` follows it and `apply --job` writes the results; run `reembed_catalog.py` afterwards. | `docker compose exec backend python scripts/gemini_batch_enrich.py test --limit 5` |

### seed_db.py — `--strategy` details

Every strategy dedupes against existing `Movie.tmdb_id` before processing, so re-runs cost only TMDB pagination + 1 detail call per genuinely-new film.

| Strategy | Source | Sort / Filter | Use case |
| :--- | :--- | :--- | :--- |
| `popular` *(default)* | TMDB Discover | `vote_count.desc`, `vote_count≥50` | Bulk seed with well-known films |
| `recent` | TMDB Discover, last 90 days | `primary_release_date.desc`, `vote_count≥20` | Keep DB current with new releases |
| `upcoming` | TMDB Discover, next 180 days | `popularity.desc`, no vote floor | Seed upcoming films, sets `is_upcoming=True` + fetches per-country release dates |
| `top_rated` | TMDB Discover | `vote_average.desc`, `vote_count≥1000` | Critics' favorites — high-bar vote count filters out obscure 10/10s (floor 1500→1000 on 2026-07-03: the ≥1500 tier was fully absorbed) |
| `by_language` | TMDB Discover | `with_original_language=<iso>` + `vote_count.desc`, `vote_count≥30` | Combat anglo bias. Requires `--language es\|ja\|ko\|fr\|de\|it\|...` |
| `classic` | TMDB Discover, pre-1990 | `vote_count.desc`, `vote_count≥100` | Old cinema that vote_count.desc on the global pool drowns out |
| `trending` | TMDB `/trending/movie/week` | TMDB internal trending score | What's hot this week (small pool, ~60 films) |
| `by_company` | TMDB Discover, `with_companies` | `vote_count.desc`, no vote floor | All films of a production company. Requires `--company-id <N>`. |
| `by_collection` | TMDB `/collection/{id}` | Single call, returns all parts | Enumerate every film of a saga. Requires `--collection-id <N>`. `--limit` ignored. |
| `from_file` | Curated-list TSV (`Pos / Rank / Title / Director / Year / Country / Mins`, e.g. TSPDT 1000 export) | Resolves each row via TMDB search (`title+year`, then ±1yr, then no-year with ±2yr sanity) + director-surname gate against credits | Canon lists whose axis is orthogonal to popularity. NO vote floor — the list IS the curation. Requires `--file <path>`. `[TV]` rows skipped; unresolved rows → `<file>.unresolved.csv` for manual review, never a silent guess. Supports `--dry-run`. |

**Requirements:**
- `by_language` errors out without `--language`.
- `by_company` errors out without `--company-id`.
- `by_collection` errors out without `--collection-id`.
- `from_file` errors out without `--file`. Handles TSPDT quirks: inverted articles ("Rules of the Game, The"), cp1252 mojibake repair, year ranges ("1988-98" → 1988). Resolution order: **IMDb tt-id when the file has an 8th column** (TMDB `/find` — exact, no heuristics) → title search with a director veto (alpha-squashed surnames, "Joon-ho" == "Joon Ho") → **director-filmography fallback** (`/search/person` top-3 → `/movie_credits`, year ±2 or exact-squashed title ±25yr for shelved releases) which rescues divergent English titles ("Oh, Sun" → "Soleil Ô"), homonym ranking traps ("Blue" 1993 = Jarman, not Kieslowski) and transliterations (Norshteyn → Norstein). Ambiguity always → CSV, never a guess. Resolution + details calls are Redis-cached 7d, so dry-run → real run costs no duplicate TMDB traffic.

**Canonical IDs reference** (use with `by_company` / `by_collection`):

| Production company | TMDB ID | | Saga / Collection | TMDB ID |
| :--- | :---: | :--- | :--- | :---: |
| Marvel Studios | 420 | | Star Wars | 10 |
| Lucasfilm | 1 | | James Bond | 645 |
| Pixar | 3 | | Harry Potter | 1241 |
| Walt Disney Pictures | 2 | | Lord of the Rings | 119 |
| Walt Disney Animation | 6125 | | The Hobbit | 121938 |
| Studio Ghibli | 10342 | | Pirates of the Caribbean | 295 |
| DreamWorks Animation | 521 | | Jurassic Park | 328 |
| A24 | 41077 | | Indiana Jones | 84 |
| Laika | 6194 | | Mission: Impossible | 87359 |
| New Line Cinema | 12 | | John Wick | 404609 |
| Warner Bros. | 174 | | Fast & Furious | 9485 |
| Universal Pictures | 33 | | The Matrix | 2344 |
| 20th Century Studios | 25 | | Terminator | 528 |
| MGM | 21 | | Alien | 8091 |
| | | | Predator | 399 |
| | | | Mad Max | 8945 |
| | | | Back to the Future | 264 |
| | | | The Avengers (MCU) | 86311 |
| | | | Toy Story | 10194 |
| | | | Inside Out | 86029 |
| | | | Shrek | 2150 |
| | | | The Godfather | 230 |
| | | | Avatar | 87096 |

Browse more at https://www.themoviedb.org/collection or `/company`.

```bash
# TMDB strategies
docker-compose exec backend python scripts/seed_db.py --strategy popular --limit 500
docker-compose exec backend python scripts/seed_db.py --strategy recent --limit 200
docker-compose exec backend python scripts/seed_db.py --strategy upcoming --limit 100
docker-compose exec backend python scripts/seed_db.py --strategy top_rated --limit 500
docker-compose exec backend python scripts/seed_db.py --strategy by_language --language ja --limit 300
docker-compose exec backend python scripts/seed_db.py --strategy classic --limit 500
docker-compose exec backend python scripts/seed_db.py --strategy trending --limit 60

# Companies and collections
docker-compose exec backend python scripts/seed_db.py --strategy by_company --company-id 420 --limit 100      # Marvel Studios
docker-compose exec backend python scripts/seed_db.py --strategy by_company --company-id 10342 --limit 50    # Studio Ghibli
docker-compose exec backend python scripts/seed_db.py --strategy by_collection --collection-id 10            # Star Wars
docker-compose exec backend python scripts/seed_db.py --strategy by_collection --collection-id 1241          # Harry Potter

# Curated lists (TSPDT etc.) — always dry-run first. Seeding is TMDB-bound (NO Groq at seed time:
# the seeder's MovieFactory gets no groq_client, films land with legacy vectors +
# has_enriched_embedding=False). AFTER seeding, drain the enrichment backlog with:
#   python scripts/enrich_vectors.py --enrich-embeddings
# (qwen3-32b ya NO existe: la cadena vive en services/llm_models.py, no la escribas a mano).
# El sweep automático es la Fase 3 del orquestador, no la 4 — la 4 solo rellena texto de
# películas YA enriquecidas. Después, flush de section:*.
docker-compose exec backend python scripts/seed_db.py --strategy from_file --file scripts/data/tspdt_top1000.tsv --dry-run
docker-compose exec backend python scripts/seed_db.py --strategy from_file --file scripts/data/tspdt_top1000.tsv --limit 300

# 21st-century starting list, top-N by acclaim (the file is rank-sorted)
docker-compose exec backend python scripts/seed_db.py --strategy from_file --file scripts/data/tspdt_21st.tsv --limit 500
```

### maintenance_orchestrator.py (master)

Single entry point for routine DB maintenance. Replaces ad-hoc sequencing of `refresh_metadata`, `check_embeddings`, `enrich_vectors`, and `reset_profiles`.

**Phases (run in order; filter with `--phases`):**

| # | Name | API used | Stop condition |
|---|---|---|---|
| 1 | `refresh_metadata` | OMDb + TMDB | OMDb daily budget reached |
| 2 | `embedding_audit` | none (local embeddinggemma) | `--embed-limit` |
| 3 | `embedding_repair` | Groq | `DailyLimitExhausted` or `--embed-limit`. **Excluye los overviews < `MIN_OVERVIEW_CHARS`**: la guarda anti-alucinación del enricher los rechaza SIN llamar a la API, así que en la cola sólo podían contar como `failed` y volvían cada noche (medido 2026-08-18: 26 de 31 candidatos, el 84%) |
| 4 | `backfill_descriptions` | Groq | `DailyLimitExhausted` or `--embed-limit` |
| 5 | `reset_profiles` | none | runs once over every user with at least one rating |
| 6 | `recalc_vbs` | none | runs once over the whole `movies` table + un scroll de Qdrant para sincronizar `vectorbox_score` |
| 7 | `vector_presence_check` | none | runs once; re-encodes & upserts films missing from Qdrant |
| 8 | `popular_refresh` | Letterboxd HTML | one scrape (3 attempts, 120s apart); writes `cache:popular_letterboxd:ids` with 7d TTL |
| 9 | `neighbor_table` | none | one pass; ~16s for 20k films. MUST run after anything that changes vectors (3, 4, 7) |
| **10** | **`seed_new`** | TMDB Discover | `--seed-limit` per strategy. **Runs FIRST** in the default order |
| 11 | `streaming_changes` | MovieOfTheNight | 1,000 requests a month |
| **12** | **`integrity`** | none (local embeddinggemma) | one pass of `check_integrity.py --repair`: every library film + 500 sampled, ~8 min of CPU. **Runs after 3 and 4** (4 wrote descriptions without re-embedding) **and before 5**, so the re-cluster sees sound vectors. URI mismatches are only reported |
| **13** | **`mood_axes`** | none (local) | one pass of `compute_mood_axes.py`: derives the axes from their anchors and stamps `mood_*` on every film, in Postgres and in the Qdrant payload. **Runs after the phases that change vectors** (3, 4, 12, 7). Added 2026-11-10: until then no phase ran it, so every new film was invisible to the five mood quadrants |
| **14** | **`mdblist_sync`** | MDBList | `--mdblist-limit` (default 2000). Letterboxd average and vote count; see `sync_mdblist_ratings.py` |

**Phase 10 (`seed_new`, added 2026-08-06)** — ingests new films with `upcoming` + `recent`. Until
it existed, **no phase brought a single new film in**: the orchestrator only maintained what was
already there, so a daily run never grew the catalogue. It is **first** in the default order on
purpose — put last, the new films would sit unenriched (Phase 3), unscored (6) and out of the
neighbour table (9) until the next day's run. Only those two strategies: both ask TMDB for a
moving window and return ~15 films/day each (measured). The wide ones (`popular`, `classic`,
`trending`, `by_language`) return their cap on **every** call — those are catalogue expansion, a
deliberate decision, never a cron job.

**Arguments:**
- `--phases 10,1,14,6,2,3,4,7,12,13,5,8,9,11` — comma-separated phases, **run in the order given** (default: this one: new films first, scores before vectors, 12 and 13 once the vectors are final, clusters after them and the neighbour table at the end)
- `--omdb-budget N` — max OMDb calls for this run, capped by remaining daily quota in `api_budget` table (default: 100000 — Patron tier)
- `--embed-limit N` — max movies per **Groq-bound** embedding phase (3 repair, 4 backfill). Default: 500. These cost Groq quota so the cap is conservative.
- `--audit-limit N` — max movies per Phase 2 audit (no API — only local embeddinggemma inference, ~15ms/film). Default: 20000 ≈ 2× current catalog. Raise if seeds push the catalog past ~18k. A partial sweep is now flagged with a `STILL UNAUDITED: N` WARNING so it's visible.
- `--seed-limit N` — max NEW films per strategy in Phase 10. Default: 200. Both strategies yield ~15/day, so this is a runaway guard, not a target.
- `--dry-run` — preview targets without writing

A phase that fails does not stop the others; the run then **exits 1** and names the failed ones on its last line, so a cron job can tell.

**Phase 1 selector:** films never refreshed, or not since `REFRESH_STALE_DAYS`; daily for upcoming and just-released ones. A film without an IMDb id is included, since TMDB may have it by now, and costs no OMDb call. Ordered by `popularity DESC`. With Patron tier + ~10k catalog a full weekly sweep ≈ 10k calls (10% of daily cap), so the constant is dimensioned for weekly freshness, not the old monthly cadence.

**Phase 8 source-of-truth:** Letterboxd's `/csi/films/films-browser-list/popular/this/week/` fragment, scraped via `curl_cffi` Chrome TLS impersonation after a warm-up GET to `letterboxd.com/` that seeds the CSRF cookie the endpoint demands. Slug→tmdb_id resolution uses the Redis cache `letterboxd:slug2tmdb:{slug}` (30d positive / 7d negative).

**No fallback (desde 2026-08-18).** Trakt fue el respaldo, pero su API responde 403 a cualquier clave desde 2026-08-06 y crear una app nueva exige VIP de pago: la rama sólo servía para escribir `source=trakt` en las stats y hacer creer que había red debajo. Ahora Letterboxd es la única fuente. ⚠ **Cloudflare limita por RUTA, no por IP** — medido 2026-08-18: las páginas de película seguían devolviendo 200 mientras `/films/popular/` y el warm-up a `letterboxd.com/` daban 403 durante minutos. El enfriamiento **no es fijo y cada intento lo re-arma** (una sonda se despejó a los 90s y otra a los 270s), así que los **3 intentos separados 120s son una segunda oportunidad barata, no una garantía**; alargarlos no compra nada, porque una corrida diaria que no venga precedida de una ráfaga acierta al primer intento. Lo que de verdad protege la sección es el **TTL de 7 días**: la fase corre a diario, así que con 24h una sola corrida bloqueada la vaciaba; con 7d hacen falta siete seguidas, y una corrida fallida deja la caché anterior intacta — nunca la borra.

**Recommended cadence:**
```bash
# Daily — ingest new releases FIRST, then refresh stale metadata, drain Groq quota for
#         repair, recalc VBS, heal any film missing from Qdrant, refresh popular cache,
#         rebuild the neighbour table last (phases 3 and 7 moved the vectors).
#         Con la Fase 10 delante, esta línea sola YA mantiene el catálogo: no hace falta
#         un cron aparte de seed_db.
0 3 * * *  docker compose exec -T backend python scripts/maintenance_orchestrator.py --phases 10,1,14,6,2,3,7,12,13,8,9 --omdb-budget 5000 --embed-limit 200

# Weekly — backfill descriptions, re-embed what that left behind, re-cluster, neighbours
0 4 * * 0  docker compose exec -T backend python scripts/maintenance_orchestrator.py --phases 4,12,13,5,9
```

**One-off catch-up (after big formula changes / mass ingest):**
```bash
# Day 1: drain OMDb quota + recalc VBS + heal missing vectors + refresh popular
docker compose exec backend python scripts/maintenance_orchestrator.py --phases 1,6,7,8 --omdb-budget 100000

# Day 2-N: full sweep if anything is still pending
docker compose exec backend python scripts/maintenance_orchestrator.py --phases 2,3,4,7,12,13,5,8,9 --embed-limit 1000
```

### refresh_metadata.py (legacy single-phase)

Refreshes movie metadata and recalculates `vectorbox_score` for existing DB movies.

**Arguments:**
- `--strategy [recent|mid|classic|all]`
  - `recent` — movies < 1 year old, refresh if not updated in 7 days
  - `mid` — movies 1-5 years old, refresh if not updated in 30 days
  - `classic` — movies > 5 years old, refresh if not updated in 90 days
  - `all` — all three strategies combined
- `--limit N` — max movies to process per run (default: 100)
- `--dry-run` — show what would be refreshed without updating

**Recommended cron schedule:**
```
# Daily: refresh recent movies
0 3 * * * docker-compose exec -T backend python scripts/refresh_metadata.py --strategy recent --limit 200

# Weekly: refresh mid-range movies
0 4 * * 0 docker-compose exec -T backend python scripts/refresh_metadata.py --strategy mid --limit 500

# Monthly: refresh classics
0 5 1 * * docker-compose exec -T backend python scripts/refresh_metadata.py --strategy classic --limit 1000
```

## 📦 Frontend Utility Scripts
Commands defined in `frontend/package.json`. Run these from the host machine inside the `frontend/` directory.

| Network | Command | Description |
| :--- | :--- | :--- |
| **Security** | `pnpm run audit:backend` | Runs `security_audit.py` (pip-audit over `requirements.lock`) in a one-off backend container; the stack does not need to be up. |
| **Security** | `pnpm run audit:container` | Runs `docker scout quickview` to analyze image vulnerabilities. |
| **Security** | `pnpm run security-check` | Runs `pnpm audit` with high severity level. |
| **Dev** | `pnpm dev` | Starts Next.js dev server (Host only). |

## 🛠️ Host Utility Scripts
Run these from the root directory of the project on your host machine.

| Script | Description |
| :--- | :--- |
| **`setup.ps1`** | **Windows.** Master setup script. Automatically uses `docker-compose.prod.yml` if `ENVIRONMENT=production` is in `.env`. `./setup.ps1 -clean` **deletes the database and the vectors** and asks you to type `DELETE` first. |
| **`setup.sh`** | **Linux/Mac.** Master setup script. Automatically uses `docker-compose.prod.yml` if `ENVIRONMENT=production` is in `.env`. `./setup.sh --clean` **deletes the database and the vectors** and asks you to type `DELETE` first. |
| **`backup.ps1`** | **Windows.** Wrapper to execute the backup manager. |
| **`backup.sh`** | **Linux/Mac.** Wrapper to execute the backup manager. |
| **`cd frontend && npx playwright test`** | **QA Suite.** Runs Playwright automation to verify core flows (Auth, Mobile, etc). |

## 🕵️ Security & Audit
Standard auditing protocols for this project.

1.  **Python Vulnerabilities (Hash-Verified):**
    ```bash
    docker-compose exec backend python scripts/security_audit.py
    ```
    *Runs `pip-audit --require-hashes` against `backend/requirements.lock`. Strict cryptographic verification. No warnings.*

2.  **Regenerate Lockfile** (after `requirements.txt` changes):
    ```bash
    docker-compose exec backend pip-compile requirements.txt --generate-hashes -o requirements.lock
    ```
    *Must be committed alongside any `requirements.txt` change.*

3.  **Frontend Vulnerabilities:**
    ```bash
    cd frontend && pnpm audit
    ```
    *Scans npm dependency tree. Fix high-severity issues promptly.*

4.  **Container Vulnerabilities:**
    ```bash
    docker scout quickview vectorbox-backend
    ```

---
**Last Updated:** 2026-12-22

## VBS scoring & embedding refresh — 2026-05 cookbook

After the VBS v2 formula and embedding overhaul (`include_title=False`, `cinematic_description` text override), the canonical refresh sequence is:

```bash
# 1. (optional) Drain OMDb daily quota for fresh ratings on stale rows
docker compose exec backend python scripts/maintenance_orchestrator.py --phases 1 --omdb-budget 1000

# 2. Recompute VBS for the whole catalogue with the new formula (no API hits)
#    Standalone script — same logic now also runs as Phase 6 of the orchestrator.
docker compose exec backend python scripts/recalc_vbs_from_db.py

# 3. Re-embed the catalogue (no API hits — uses cinematic_description from DB)
docker compose exec backend python scripts/reembed_catalog.py

# 4. Re-cluster every user — clusters depend on the new vector space
docker compose exec backend python scripts/reset_profiles.py --force

# 5. Flush Redis so feeds pick up the new vectors immediately
docker compose exec backend python -c "
import asyncio, os
import redis.asyncio as aioredis
async def f():
    r = aioredis.from_url(os.getenv('REDIS_URL', 'redis://redis:6379'), decode_responses=True)
    try:
        cursor = 0
        while True:
            cursor, keys = await r.scan(cursor, count=100)
            if keys: await r.delete(*keys)
            if cursor == 0: break
    finally:
        await r.close()
asyncio.run(f())
"

# 6. (optional) Run Phases 3+4 to re-enrich films flagged with low embedding_quality_score
docker compose exec backend python scripts/maintenance_orchestrator.py --phases 3,4 --embed-limit 500
# Then loop back to step 3 to consolidate the new descriptions into vectors.
```

Step 1 is the only one that hits external APIs (OMDb). Steps 2-5 are local and take a few minutes total.
