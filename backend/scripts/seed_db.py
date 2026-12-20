"""Seed the VectorBox database with TMDB movies across multiple discovery strategies."""
import argparse
import asyncio
import logging
import os
import re
import sys
import unicodedata
from datetime import date, timedelta
from typing import Dict, List, Optional

from sqlalchemy import select
from tqdm import tqdm

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import AsyncSessionLocal
from models.database import Movie
from services.embedding_service import EmbeddingService
from services.movie_factory import MovieFactory
from services.omdb_client import OMDbClient
from services.qdrant_service import QdrantService
from services.tmdb_client import TMDBClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[logging.FileHandler("seed_db.log"), logging.StreamHandler()],
)
logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("sentence_transformers").setLevel(logging.WARNING)

RECENT_REGION = "ES"
_LIST_ARTICLES = (
    "The", "A", "An", "La", "Le", "Les", "L'", "El", "Los", "Las",
    "Il", "Lo", "I", "Gli", "Un", "Une", "Una", "Der", "Die", "Das",
    "De", "Het", "Os", "As", "O",
)
_ARTICLE_RE = re.compile(r"^(.+), (%s)$" % "|".join(re.escape(a) for a in _LIST_ARTICLES))


def fix_mojibake(s: str) -> str:
    """Repair UTF-8 text decoded as cp1252; valid text passes through unchanged."""
    try:
        return s.encode("cp1252").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return s


def deinvert_article(title: str) -> str:
    """'Rules of the Game, The' -> 'The Rules of the Game'; 'Atalante, L'' -> 'L'Atalante'."""
    if not (m := _ARTICLE_RE.match(title)):
        return title
    rest, art = m.group(1), m.group(2)
    return art + rest if art.endswith("'") else f"{art} {rest}"


def ascii_fold(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def wanted_director_keys(director_field: str) -> set:
    """Alpha-squashed match keys supporting co-directors and 'Surname, Name' inversions."""
    keys = set()
    for name in re.split(r"[&/]", director_field):
        surname = ascii_fold(name.split(",")[0].strip())
        if not surname or "various" in surname:
            continue
        for candidate in (surname, surname.split()[-1]):
            if len(squashed := re.sub(r"[^a-z]", "", candidate)) >= 3:
                keys.add(squashed)
    return keys


def pick_from_filmography(directed: List[Dict], title: str, year: int) -> Optional[int]:
    """Pick a unique match inside a director's filmography; return None if ambiguous."""
    squash = lambda s: re.sub(r"[^a-z0-9]", "", ascii_fold(s or ""))
    want = squash(title)
    candidates = []
    for c in directed:
        rd = (c.get("release_date") or "")[:4]
        year_diff = abs(int(rd) - year) if rd.isdigit() else 99
        title_sq, orig_sq = squash(c.get("title")), squash(c.get("original_title"))
        exact = bool(want) and want in (title_sq, orig_sq)
        contains = len(want) >= 5 and (want in title_sq or want in orig_sq)
        t_score = 0 if exact else (1 if contains else 2)
        if (t_score == 2 and year_diff > 2) or (t_score < 2 and year_diff > 25):
            continue
        candidates.append((t_score, year_diff, c.get("id")))
    candidates.sort()
    if not candidates or (len(candidates) > 1 and candidates[0][:2] == candidates[1][:2]):
        return None
    return candidates[0][2]


def parse_film_list(path: str) -> List[Dict]:
    """Parse a TSPDT-style TSV into film dicts (non-numeric headers/blanks skipped)."""
    rows = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) < 5 or not parts[0].strip().isdigit():
                continue
            raw_title = parts[2].strip()
            year_match = re.search(r"\d{4}", parts[4])
            if not raw_title or not year_match:
                continue
            imdb_match = re.search(r"tt\d+", parts[7]) if len(parts) > 7 else None
            rows.append({
                "pos": int(parts[0]),
                "title": deinvert_article(fix_mojibake(raw_title).replace("[TV]", "").strip()),
                "director": fix_mojibake(parts[3].strip()),
                "year": int(year_match.group()),
                "is_tv": "[TV]" in raw_title,
                "imdb_id": imdb_match.group() if imdb_match else None,
            })
    return rows


_STATIC_DISCOVER = {
    "popular": ({"sort_by": "vote_count.desc", "vote_count_min": 50}, "Finding NEW movies"),
    "top_rated": ({"sort_by": "vote_average.desc", "vote_count_min": 1000}, "Finding NEW top-rated movies"),
    "classic": ({"sort_by": "vote_count.desc", "vote_count_min": 100, "primary_release_date_lte": "1990-12-31"}, "Finding NEW classic movies"),
}


class DatabaseSeeder:
    def __init__(
        self,
        limit: int = 15000,
        strategy: str = "popular",
        language: Optional[str] = None,
        company_id: Optional[int] = None,
        collection_id: Optional[int] = None,
        file: Optional[str] = None,
        dry_run: bool = False,
    ):
        self.limit, self.strategy, self.language = limit, strategy, language
        self.company_id, self.collection_id, self.file, self.dry_run = company_id, collection_id, file, dry_run
        self.tmdb = TMDBClient()
        self.qdrant = QdrantService()
        self.embedding_service = EmbeddingService()
        self.omdb = OMDbClient()
        self.factory = MovieFactory(self.tmdb, self.omdb, self.embedding_service)
        self.processed_count = self.error_count = 0

    async def get_existing_tmdb_ids(self, db) -> set:
        return set((await db.execute(select(Movie.tmdb_id))).scalars().all())

    async def _paginate_candidates(self, fetch_page, existing_ids: set, desc: str, max_pages: int = 500, item_filter=None) -> List[Dict]:
        candidates: List[Dict] = []
        pbar = tqdm(total=self.limit, desc=desc)
        for page in range(1, max_pages + 1):
            if len(candidates) >= self.limit:
                break
            try:
                results = await fetch_page(page)
                if not results:
                    break
                for movie in results:
                    if movie["id"] not in existing_ids and (item_filter is None or item_filter(movie)):
                        candidates.append(movie)
                        existing_ids.add(movie["id"])
                        pbar.update(1)
                        if len(candidates) >= self.limit:
                            break
            except Exception as e:
                logger.error(f"Error fetching {desc} page {page}: {e}")
                break
        pbar.close()
        return candidates

    async def _discover_loop(self, existing_ids: set, discover_kwargs: Dict, desc: str, max_pages: int = 500, item_filter=None) -> List[Dict]:
        return await self._paginate_candidates(
            lambda p: self.tmdb.discover_movies(page=p, **discover_kwargs), existing_ids, desc, max_pages=max_pages, item_filter=item_filter
        )

    async def fetch_by_language_movies(self, existing_ids: set) -> List[Dict]:
        if not self.language:
            logger.error("by_language strategy requires --language <iso-639-1>")
            return []
        return await self._discover_loop(
            existing_ids, {"sort_by": "vote_count.desc", "vote_count_min": 30, "with_original_language": self.language},
            f"Finding NEW {self.language}-language movies",
        )

    async def fetch_by_company_movies(self, existing_ids: set) -> List[Dict]:
        if not self.company_id:
            logger.error("by_company strategy requires --company-id <N>")
            return []
        return await self._discover_loop(
            existing_ids, {"sort_by": "vote_count.desc", "vote_count_min": 0, "with_companies": str(self.company_id)},
            f"Finding NEW films by company {self.company_id}",
        )

    async def fetch_trending_movies(self, existing_ids: set) -> List[Dict]:
        async def _page(p: int):
            return ((await self.tmdb._make_request("/trending/movie/week", {"page": p})) or {}).get("results", [])
        return await self._paginate_candidates(_page, existing_ids, "Finding NEW trending movies", max_pages=50)

    async def fetch_by_collection_movies(self, existing_ids: set) -> List[Dict]:
        if not self.collection_id:
            logger.error("by_collection strategy requires --collection-id <N>")
            return []
        if not (data := await self.tmdb.get_collection(self.collection_id)):
            logger.error(f"Collection {self.collection_id} not found in TMDB")
            return []
        candidates = []
        for part in data.get("parts") or []:
            if (tid := part.get("id")) and tid not in existing_ids:
                candidates.append({"id": tid, "release_date": part.get("release_date")})
                existing_ids.add(tid)
        return candidates

    async def _resolve_list_row(self, row: Dict) -> Optional[int]:
        if row.get("imdb_id"):
            data = await self.tmdb._make_request(f"/find/{row['imdb_id']}", {"external_source": "imdb_id"})
            if movies := (data or {}).get("movie_results") or []:
                return movies[0]["id"]
        if (tmdb_id := await self._resolve_by_title(row)) is not None:
            return tmdb_id
        return await self._resolve_via_director(row)

    async def _resolve_via_director(self, row: Dict) -> Optional[int]:
        name = row["director"].split("&")[0].split("/")[0].strip()
        if "," in name:
            last, _, first = name.partition(",")
            name = f"{first.strip()} {last.strip()}"
        if not name or "various" in name.lower():
            return None
        data = await self.tmdb._make_request("/search/person", {"query": name})
        for person in ((data or {}).get("results") or [])[:3]:
            credits = await self.tmdb._make_request(f"/person/{person['id']}/movie_credits", {})
            directed = [c for c in (credits or {}).get("crew") or [] if c.get("job") == "Director"]
            if (found := pick_from_filmography(directed, row["title"], row["year"])) is not None:
                return found
        return None

    async def _resolve_by_title(self, row: Dict) -> Optional[int]:
        title, year, hit = row["title"], row["year"], None
        for yr in (year, year + 1, year - 1, None):
            if hit := await self.tmdb.search_movie(title, year=yr):
                break
        if not hit:
            clean = re.sub(r"\s+", " ", re.sub(r"[^\x20-\x7E]", " ", title)).strip(" .")
            if clean and clean != title:
                hit = await self.tmdb.search_movie(clean, year=year)
        if not hit:
            return None
        rd = (hit.get("release_date") or "")[:4]
        if rd.isdigit() and abs(int(rd) - year) > 2:
            return None
        if wanted := wanted_director_keys(row["director"]):
            details = await self.tmdb.get_movie_details(hit["id"])
            directors = [
                re.sub(r"[^a-z]", "", ascii_fold(c.get("name", "")))
                for c in ((details or {}).get("credits") or {}).get("crew") or [] if c.get("job") == "Director"
            ]
            if directors and not any(w in d for w in wanted for d in directors):
                return None
        return hit["id"]

    async def fetch_from_file(self, existing_ids: set) -> List[Dict]:
        if not self.file or not (rows := parse_film_list(self.file)):
            logger.error(f"from_file strategy missing or empty file: {self.file}")
            return []
        stats = {"tv": 0, "already": 0, "unresolved": 0}
        candidates, unresolved = [], []
        target = len(rows) if self.dry_run else self.limit
        pbar = tqdm(total=len(rows), desc="Resolving list rows")
        for row in rows:
            if row["is_tv"]:
                stats["tv"] += 1
            elif len(candidates) >= target:
                break
            elif (tid := await self._resolve_list_row(row)) is None:
                stats["unresolved"] += 1
                unresolved.append(row)
            elif tid in existing_ids:
                stats["already"] += 1
            else:
                candidates.append({"id": tid})
                existing_ids.add(tid)
            pbar.update(1)
        pbar.close()

        out = self.file + ".unresolved.csv"
        if unresolved:
            with open(out, "w", encoding="utf-8") as f:
                f.write("pos\ttitle\tdirector\tyear\n")
                f.writelines(f"{r['pos']}\t{r['title']}\t{r['director']}\t{r['year']}\n" for r in unresolved)
        elif os.path.exists(out):
            os.remove(out)
        logger.info(f"List report: {len(rows)} rows | {stats['tv']} TV | {stats['already']} existing | {len(candidates)} NEW | {stats['unresolved']} unresolved")
        return candidates

    async def fetch_upcoming_movies(self, existing_ids: set) -> list:
        today, future = date.today().isoformat(), (date.today() + timedelta(days=180)).isoformat()
        return (await self._discover_loop(
            existing_ids, {"sort_by": "popularity.desc", "primary_release_date_gte": today, "primary_release_date_lte": future, "vote_count_min": None},
            "Finding NEW upcoming movies", max_pages=50, item_filter=lambda m: m.get("popularity", 0) >= 5.0,
        ))[: self.limit]

    async def fetch_recent_movies(self, existing_ids: set) -> list:
        today, past_90 = date.today().isoformat(), (date.today() - timedelta(days=90)).isoformat()
        candidates: list = []
        for kwargs in (
            dict(sort_by="primary_release_date.desc", primary_release_date_gte=past_90, primary_release_date_lte=today, vote_count_min=20),
            dict(sort_by="primary_release_date.desc", region=RECENT_REGION, with_release_type="3", release_date_gte=past_90, release_date_lte=today, vote_count_min=0),
        ):
            if len(candidates) >= self.limit:
                break
            candidates.extend((await self._discover_loop(existing_ids, kwargs, "Finding NEW recent movies", max_pages=50))[: self.limit - len(candidates)])
        return candidates[: self.limit]

    async def fetch_for_current_strategy(self, existing_ids: set) -> List[Dict]:
        if self.strategy in _STATIC_DISCOVER:
            kwargs, desc = _STATIC_DISCOVER[self.strategy]
            return await self._discover_loop(existing_ids, kwargs, desc)
        handlers = {
            "upcoming": self.fetch_upcoming_movies,
            "recent": self.fetch_recent_movies,
            "by_language": self.fetch_by_language_movies,
            "trending": self.fetch_trending_movies,
            "by_company": self.fetch_by_company_movies,
            "by_collection": self.fetch_by_collection_movies,
            "from_file": self.fetch_from_file,
        }
        handler = handlers.get(self.strategy)
        return await (handler(existing_ids) if handler else self._discover_loop(existing_ids, *_STATIC_DISCOVER["popular"]))

    async def seed_batch(self, db, existing_ids: set):
        new_movies = await self.fetch_for_current_strategy(existing_ids)
        logger.info(f"Fetched {len(new_movies)} NEW movies (strategy={self.strategy})")
        if self.dry_run or not new_movies:
            return
        pbar = tqdm(total=len(new_movies), desc="Seeding Movies")
        for i in range(0, len(new_movies), 50):
            movies_batch, points_batch = [], []
            for movie_data in new_movies[i : i + 50]:
                try:
                    if result := await self.prepare_movie_batch_item(movie_data, db):
                        movies_batch.append(result[0])
                        points_batch.append(result[1])
                except Exception as e:
                    logger.error(f"Error preparing movie {movie_data.get('id')}: {e}")
                    self.error_count += 1
                finally:
                    pbar.update(1)
            if movies_batch:
                try:
                    # Upsert Qdrant before PG commit so failures never create unsearchable rows.
                    if points_batch:
                        await self.qdrant.upsert_batch(points_batch)
                    db.add_all(movies_batch)
                    await db.commit()
                    self.processed_count += len(movies_batch)
                except Exception as e:
                    logger.error(f"Batch commit failed: {e}")
                    await db.rollback()
                    self.error_count += len(movies_batch)
        pbar.close()

    async def aclose(self):
        await self.tmdb.aclose()
        await self.omdb.close()
        await self.qdrant.aclose()

    async def run(self):
        await self.qdrant.init_collection()
        try:
            async with AsyncSessionLocal() as db:
                await self.seed_batch(db, await self.get_existing_tmdb_ids(db))
            logger.info(f"Seeding complete. Processed={self.processed_count}, Errors={self.error_count}")
        finally:
            await self.aclose()

    async def prepare_movie_batch_item(self, movie_data: Dict, db):
        tmdb_id = movie_data["id"]
        movie, point, _ = await self.factory.build_movie(tmdb_id)
        if not movie:
            return None
        if self.strategy == "upcoming":
            release_dates = await self.tmdb.get_release_dates(tmdb_id)
            for col, raw in (("release_date_us", release_dates.get("us")), ("release_date_es", release_dates.get("es")), ("release_date_ww", movie_data.get("release_date"))):
                setattr(movie, col, date.fromisoformat(raw) if raw else None)
            movie.is_upcoming = True
        return movie, point


async def main():
    parser = argparse.ArgumentParser(description="Seed database with TMDB movies")
    parser.add_argument("--limit", type=int, default=15000)
    parser.add_argument("--strategy", choices=[*_STATIC_DISCOVER, "recent", "upcoming", "by_language", "trending", "by_company", "by_collection", "from_file"], default="popular")
    parser.add_argument("--language", type=str, default=None)
    parser.add_argument("--company-id", type=int, default=None)
    parser.add_argument("--collection-id", type=int, default=None)
    parser.add_argument("--file", type=str, default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    await DatabaseSeeder(
        limit=args.limit, strategy=args.strategy, language=args.language,
        company_id=args.company_id, collection_id=args.collection_id, file=args.file, dry_run=args.dry_run,
    ).run()


if __name__ == "__main__":
    asyncio.run(main())
