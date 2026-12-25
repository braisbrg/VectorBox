"""What the catalogue itself knows, for `phrase_rules`: its people, its tags, its titles, and the facts it can filter by."""
import asyncio
import logging
import math
import re
import time
import unicodedata
from collections import Counter, defaultdict
from typing import List, Optional, Tuple

from sqlalchemy import Integer, and_, any_, func, literal, or_, select, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from models.database import Movie
from services.phrase_rules import INNER_ARTICLE_RE, Known, Phrase, fold, read_phrase
from services.phrase_words import AWARD_FILMS, COUNTRIES, FACT_WORDS, FACTS, GENRES, PLACES, STUDIOS, TAGS_ES, THEMES
from services.qdrant_service import QdrantService
from services.recommendation_engine import available_on, movie_quality_gate

logger = logging.getLogger(__name__)

KNOWN_TTL_SECONDS = 24 * 3600  # the catalogue grows at night
MIN_TAG_FILMS = 3
MIN_COMPANY_FILMS = 3
SURNAME_SHARE = 0.6  # of the votes of everyone who has it: "Kurosawa" is Akira, "Lee" is nobody
SURNAME_MIN_FILMS = 3
COMMON_WORD_TIMES = 10
THEME_TERMS = 5
# Tags about how a film was made or how it feels to TMDB's readers, that say nothing of what it is about.
_META_TAGS = ("based on", "sequel", "director", "stinger", "remake", "duringcredits", "spin off", "prequel", "reboot")

_PEOPLE_SQL = text("""
    SELECT p, role, count(*) AS films, sum(coalesce(vote_count, 0)) AS votes FROM (
        SELECT unnest(directors) p, 'director' AS role, vote_count FROM movies WHERE is_excluded IS FALSE
        UNION ALL SELECT unnest("cast"), 'actor', vote_count FROM movies WHERE is_excluded IS FALSE
        UNION ALL SELECT unnest(writers), 'writer', vote_count FROM movies WHERE is_excluded IS FALSE
        UNION ALL SELECT unnest(composers), 'composer', vote_count FROM movies WHERE is_excluded IS FALSE
        UNION ALL SELECT unnest(cinematographers), 'cinematographer', vote_count FROM movies WHERE is_excluded IS FALSE
    ) x WHERE p IS NOT NULL GROUP BY 1, 2
""")

_known: Optional[Known] = None
_known_at = 0.0
_tag_films: Counter = Counter()
_catalogue_size = 0


def _build(people_rows, tag_rows, overviews, companies) -> Tuple[Known, Counter]:
    roles, votes, shown = defaultdict(Counter), defaultdict(Counter), {}
    for name, role, films, n_votes in people_rows:
        if key := fold(name).replace(",", "").replace("  ", " ").strip():
            roles[key][role] += films
            votes[key]["" if role in ("director", "actor") else f"{role}:"] += n_votes
            shown.setdefault(key, name)
    people = {k: (shown[k], dict(r)) for k, r in roles.items() if " " in k and sum(r.values()) >= 2}

    heard = Counter()
    for row in overviews:
        for overview in row:
            heard.update(re.findall(r"\b[a-záéíóúñü]{4,}\b", overview or ""))
    common = Counter()
    for word, times in heard.items():
        common[fold(word)] += times

    taken = {*COUNTRIES, *GENRES, *THEMES, *FACT_WORDS, *STUDIOS, *PLACES}  # "german cinema" is not Lauren German's
    bearers = defaultdict(list)
    for key in people:
        first, *others = key.split()
        # The family name goes first in "Bong Joon Ho" and "Wong Kar-wai".
        for alias in {others[-1], " ".join(others), *([first] if len(others) == 2 else [])}:
            if len(alias) >= 4 and alias not in taken:
                bearers[alias].append(key)
    surnames = {}
    for alias, keys in bearers.items():
        surnames[alias] = ""  # somebody's, but nobody's in particular: not a typo of another
        for job, of in (("", ("director", "actor")), ("writer:", ("writer",)), ("composer:", ("composer",)), ("cinematographer:", ("cinematographer",))):
            best = max(keys, key=lambda k: votes[k][job])
            if max(people[best][1].get(r, 0) for r in of) >= SURNAME_MIN_FILMS and votes[best][job] >= SURNAME_SHARE * sum(votes[k][job] for k in keys):
                surnames[job + alias] = best

    films_with = Counter({k.lower(): n for k, n in tag_rows})
    tags = {}
    for tag, n in films_with.most_common():
        if n >= MIN_TAG_FILMS and not any(m in tag for m in _META_TAGS):
            tags.setdefault(INNER_ARTICLE_RE.sub("", re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", fold(tag))).strip()), tag)
    here = set(tags.values())
    for form, tag in TAGS_ES.items():
        if tag in here:
            tags.setdefault(form, tag)
    return Known(people=people, surnames=surnames, common_words=frozenset(w for w, n in common.items() if n >= COMMON_WORD_TIMES), tags=tags,
                 companies={fold(name): name for name, in reversed(companies)}), films_with


async def load_known(db: AsyncSession) -> Known:
    """People, tags and everyday words, read once a day per process (about two seconds, off the event loop)."""
    global _known, _known_at, _tag_films, _catalogue_size
    if _known is not None and time.monotonic() - _known_at < KNOWN_TTL_SECONDS:
        return _known
    people = (await db.execute(_PEOPLE_SQL)).all()
    tags = (await db.execute(text("SELECT k, count(*) FROM movies, unnest(keywords) k WHERE is_excluded IS FALSE GROUP BY 1"))).all()
    overviews = (await db.execute(text("SELECT overview, overview_es FROM movies WHERE is_excluded IS FALSE"))).all()
    companies = (await db.execute(text(
        "SELECT c FROM movies, unnest(production_companies) c WHERE is_excluded IS FALSE GROUP BY 1 HAVING count(*) >= :films ORDER BY count(*) DESC"), {"films": MIN_COMPANY_FILMS})).all()
    _known, _tag_films = await asyncio.get_running_loop().run_in_executor(None, _build, people, tags, overviews, companies)
    _catalogue_size, _known_at = len(overviews), time.monotonic()
    logger.info("Phrase lexicon loaded: %d people, %d surnames, %d tags", len(_known.people), len(_known.surnames), len(_known.tags))
    return _known


async def theme_text(db: AsyncSession, tags: List[str], subject: str) -> str:
    """The tags, the ones that go with them more than chance, and the words as typed: "giallo" alone finds Italian dramas,
    "giallo, whodunit, american abroad" finds giallo. Without the model, nDCG@10 of ten themes of the golden set went
    from 0.68 with the tags to 0.75 with their neighbours and 0.80 with the phrase too (2026-12-24)."""
    wanted = THEME_TERMS - len(tags)
    if wanted <= 0 or not _tag_films:
        return ", ".join([*tags, subject])
    rows = (await db.execute(
        text("""WITH has AS (SELECT keywords FROM movies WHERE is_excluded IS FALSE AND keywords && CAST(:tags AS varchar[]))
                SELECT lower(k), count(*), (SELECT count(*) FROM has) FROM has, unnest(keywords) k GROUP BY 1"""),
        {"tags": tags},
    )).all()
    score = {
        k: n / total * math.log(max(n * _catalogue_size / (total * _tag_films[k]), 1.0)) ** 2
        for k, n, total in rows
        if n >= max(2, 0.04 * total) and k not in tags and _tag_films[k] and not any(m in k for m in _META_TAGS)
    }
    return ", ".join([*tags, *sorted(score, key=lambda k: score[k], reverse=True)[:wanted], subject])


def normalize_needle(s: str) -> str:
    """Fold accents and punctuation to match `match_expression`."""
    return re.sub(r"[^a-z0-9]+", " ", fold(s)).strip()


def match_expression(column):
    return func.trim(func.regexp_replace(func.unaccent(func.lower(column)), r"[^a-z0-9]+", " ", "g"))


async def _film_at_the_start(db: AsyncSession, words: List[str]) -> Tuple[Optional[Movie], int]:
    """The film whose exact title is the longest beginning of `words`, and how many words it takes."""
    heads = {" ".join(words[:n]): n for n in range(1, min(len(words), 10) + 1)}
    titles = [match_expression(c) for c in (Movie.title, Movie.title_es, Movie.original_title)]
    rows = (await db.execute(
        select(Movie, *titles).where(Movie.is_excluded.is_(False), Movie.is_upcoming.is_(False), or_(*[t.in_(list(heads)) for t in titles]))
    )).all()
    best = max(rows, key=lambda r: (max(heads.get(t or "", 0) for t in r[1:]), r[0].vote_count or 0), default=None)
    return (best[0], max(heads.get(t or "", 0) for t in best[1:])) if best else (None, 0)


async def understand(db: AsyncSession, query: str, known: Known) -> Tuple[Phrase, Optional[Movie]]:
    """The phrase read with rules and, when it is "like X", the film X is. X unknown: `like` stays, for the model."""
    phrase, film = await _understand(db, query, known)
    typed = {fold(w): w.lower() for w in re.findall(r"\w+", query)}  # the rules read without accents, the reader does not
    flat = "".join(unicodedata.normalize("NFD", c.lower())[0] for c in query)  # letter by letter, so a place in one is the same place in the other

    def as_typed(words: str) -> str:
        whole = re.search(r"\b" + r"\W+".join(re.escape(w) for w in words.split()) + r"\b", flat)
        return query[whole.start():whole.end()] if whole else " ".join(typed.get(w, w) for w in words.split())

    phrase.labels = {tag: as_typed(said) for tag, said in phrase.labels.items()}
    if "not_applied" in phrase.fields:
        phrase.fields["not_applied"] = [as_typed(said) for said in phrase.fields["not_applied"]]
    return phrase, film


async def _understand(db: AsyncSession, query: str, known: Known) -> Tuple[Phrase, Optional[Movie]]:
    phrase = read_phrase(query, known)
    if phrase.like is None:
        return phrase, None
    words = normalize_needle(phrase.like).split()
    film, used = await _film_at_the_start(db, words)
    if film is None or used < len(words):
        # "Como las de Lanthimos": his best known film stands for them.
        name = re.sub(r"^(?:las?|los?|el|una?|algo|the|pelis?|peliculas?|movies?|films?|cine| )+ (?:de|by|from|of) ", "", " ".join(words))
        person = name if name in known.people else known.surnames.get(name)
        if person and "director" in known.people[person][1]:
            film = (await db.execute(
                select(Movie).where(*movie_quality_gate(), Movie.directors.contains([known.people[person][0]])).order_by(Movie.vote_count.desc().nulls_last()).limit(1)
            )).scalars().first()
            used = len(words)
    if film is None:
        # "Como una peli de espías": like no film, just the kind.
        kind = read_phrase(" , ".join(p for p in (phrase.asked, phrase.like, phrase.change) if p), known)
        return (kind if kind.understood else phrase), None
    # What follows the title has to make sense: "como una peli de espías" does not name the film "Una".
    leftover = " ".join(words[used:])
    asked = read_phrase(" , ".join(p for p in (phrase.asked, leftover, phrase.change) if p), known, against=True)
    if leftover and asked.rest:
        return phrase, None
    asked.like = film.title
    if phrase.change and not re.search(r"\b(?:mas|more)\b", phrase.change):
        # "Como Whiplash pero de cocina" has to be about cooking; "pero más filosófica" is only a push that way.
        must = [t for t in read_phrase(phrase.change, known, against=True).tags if t in asked.tags]
        if must:
            asked.tags = [t for t in asked.tags if t not in must]
            asked.fields["facts"] = [*asked.fields.get("facts", []), *must]
    return asked, film


def fact_clauses(intent, country: str) -> list:
    """What the intent asks for that only Postgres can answer. Empty when it asks for nothing of the kind."""
    out = []
    if intent.providers:
        out.append(available_on(intent.providers, country))
    for award in intent.awards or []:
        won = Movie.tmdb_id == any_(literal(AWARD_FILMS.get(award, []), ARRAY(Integer)))
        # OMDb counts BAFTAs in a text of its own, and knows some that nobody lists. It names the nominees too: "Won" goes first.
        out.append(or_(won, Movie.awards_text.op("~")(r"^Won \d+ BAFTA")) if award == "bafta" else won)
    for fact in intent.facts or []:
        if fact == "oscar nominated":
            out.append(Movie.awards_text.icontains("oscar"))
        elif fact == "silent film":
            out.append(or_(Movie.keywords.overlap(FACTS[fact]), and_(Movie.year <= 1936, any_(Movie.omdb_languages) == "None")))
        else:
            out.append(Movie.keywords.overlap(FACTS.get(fact, [fact])))
    for key, value in (intent.mood_bounds or {}).items():
        column = {"mood_gravedad": Movie.mood_gravedad, "mood_humanidad": Movie.mood_humanidad, "mood_votes": Movie.vote_count, "mood_vbs": Movie.vectorbox_score}[
            re.sub(r"_(?:min|max)", "", key)]
        out.append(column >= value if "_min" in key else column <= value)
    if intent.crew_role and intent.crew_name:
        column = {"director": Movie.directors, "writer": Movie.writers, "composer": Movie.composers, "cinematographer": Movie.cinematographers, "actor": Movie.cast}[intent.crew_role]
        out.append(func.array_to_string(column, "|").icontains(intent.crew_name.strip(), autoescape=True))
    if intent.all_genres and intent.include_genres:
        out.append(Movie.genres.contains(intent.include_genres))
    if intent.exclude_genres:
        out.append(~Movie.genres.overlap(intent.exclude_genres))
    if intent.exclude_countries:
        out.append(or_(Movie.omdb_countries.is_(None), Movie.omdb_countries[1].notin_(intent.exclude_countries)))
    if intent.popularity_vibe == "hidden_gem":
        out += [Movie.vote_count < QdrantService.HIDDEN_GEM_MAX_VOTES, Movie.vote_average >= QdrantService.HIDDEN_GEM_MIN_RATING]
    elif intent.popularity_vibe == "blockbuster":
        out.append(Movie.vote_count >= QdrantService.BLOCKBUSTER_MIN_VOTES)
    if intent.exclude_terms:
        # One expression for them all: a LIKE for each took 2.3 s over the catalogue, this 0.7, and 0.08 after a genre.
        said = func.concat_ws(" ", func.array_to_string(Movie.keywords, "|"), Movie.overview, Movie.cinematic_description)
        out.append(~said.regexp_match("|".join(re.escape(term) for term in intent.exclude_terms), flags="i"))
    return out
