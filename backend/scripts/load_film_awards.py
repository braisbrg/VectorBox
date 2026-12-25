"""Writes `data/film_awards.json`: which films (TMDB ids) won each award the Magic Box can be asked for.

OMDb only counts prizes ("22 wins & 57 nominations") and MDBList says "a winner at Cannes" for the Palme d'Or and for a
minor prize alike. Wikidata (CC0) names each one and links to TMDB, with holes (17 of some 40 Goyas for best film), and
the categories of the English Wikipedia fill them; Wikidata reads those too, so everything comes from one server.

The file holds every winner, in the catalogue or not: a film added later needs nothing. Run it by hand after the awards
season: `docker compose run --rm --no-deps backend python scripts/load_film_awards.py`. About 40 queries, one at a time.
"""
import csv
import io
import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

import httpx

ENDPOINT = "https://query.wikidata.org/sparql"
OUT = Path(__file__).resolve().parent.parent / "data" / "film_awards.json"
MIN_KEPT = 0.9  # a list that comes back shorter than this is a query that failed, not films that lost their prize
MAX_FILMS = 2000  # and one this long is a query that matched everything
MISSING = {76013, 209415, 236735}  # No habrá paz para los malvados, Vivir es fácil con los ojos cerrados, La isla mínima: Goya for best film, in no category
ARTICLES = {"Golden Shell"}  # an article whose table links the winners, where there is no category

# award -> (name of the Wikidata awards it takes in, categories of the English Wikipedia). The great prizes come from the
# category alone: what only Wikidata said was mostly wrong (*Mask* with a Palme d'Or, two Indian nominees with a BAFTA).
AWARDS = {
    "palme d'or": (None, ["Palme d'Or winners"]),
    "cannes": (r"Palme d'Or$|Cannes (?!World|Soundtrack)|Caméra d'Or|Jury Prize \(Cannes|Un Certain Regard|Prix Un Certain", ["Palme d'Or winners", "Grand Prix (Cannes Film Festival) winners", "Jury Prize (Cannes Film Festival) winners"]),
    "golden lion": (None, ["Golden Lion winners"]),
    "venice": (r"Golden Lion$|Silver Lion|Volpi Cup|.*Venice (?:International )?Film Festival|Marcello Mastroianni Award|Golden Osella", ["Golden Lion winners", "Grand Jury Prize (Venice Film Festival) winners", "Special Jury Prize (Venice Film Festival) winners", "Films that won the Golden Osella"]),
    "golden bear": (None, ["Golden Bear winners"]),
    "berlin": (r"Golden Bear$|Silver Bear|Teddy Award|Berlinale", ["Golden Bear winners", "Silver Bear Grand Jury Prize winners", "Films that won the Outstanding Artistic Contribution Silver Bear"]),
    "golden shell": (None, ["Golden Shell"]),
    "san sebastian": (r"Golden Shell|Silver Shell|.*San Sebasti[aá]n (?!Horror)", ["Golden Shell"]),
    "goya best film": (None, ["Best Film Goya Award winners"]),
    "goya": (r"Goya Award", ["Goya Award winners", "Best Film Goya Award winners", "Best Animated Film Goya Award winners"] + [f"Films featuring a Best {p} Goya Award–winning performance" for p in ("Actor", "Actress", "Supporting Actor", "Supporting Actress")]),
    "golden globe best film": (None, ["Best Drama Picture Golden Globe winners", "Best Musical or Comedy Picture Golden Globe winners"]),
    "golden globe": (r"Golden Globe Award (?!.*[Tt]elevision)", ["Best Drama Picture Golden Globe winners", "Best Musical or Comedy Picture Golden Globe winners", "Best Foreign Language Film Golden Globe winners"]
                     + [f"Films featuring a Best {p} winning performance" for p in ("Drama Actor Golden Globe", "Musical or Comedy Actor Golden Globe", "Musical or Comedy Actress Golden Globe", "Supporting Actor Golden Globe")]
                     + [f"Films featuring a Best {p}–winning performance" for p in ("Drama Actress Golden Globe", "Supporting Actress Golden Globe")]),
    "bafta best film": (None, ["Best Film BAFTA Award winners"]),
    "bafta": (r"BAFTA Award for (?!.*[Tt]elevision)", ["Best Film BAFTA Award winners", "Best British Film BAFTA Award winners"]),
    "cesar best film": (None, ["Best Film César Award winners"]),
    "cesar": (r"César Award", ["Best Film César Award winners", "Best First Feature Film César Award winners", "Best Animated Film César Award winners"] + [f"Films featuring a Best {p} César Award–winning performance" for p in ("Actor", "Actress", "Supporting Actor", "Supporting Actress")]),
    "european film award": (r"European Film Awards? ", ["European Film Awards winners (films)"]),
    "sundance": (r"Sundance ", ["Sundance Film Festival award winners"]),
    "sitges": (r"Sitges Film Festival", []),
    "locarno": (r"Golden Leopard$|.*Locarno", ["Golden Leopard winners"]),
    "annecy": (r"Annecy Cristal|Cristal for a Feature", []),
    "oscar best film": (None, ["Best Picture Academy Award winners"]),
    "oscar best director": (r"Academy Award for Best Director$", []),
    "oscar best actor": (r"Academy Award for Best Actor$", ["Films featuring a Best Actor Academy Award–winning performance"]),
    "oscar best actress": (r"Academy Award for Best Actress$", ["Films featuring a Best Actress Academy Award–winning performance"]),
    "oscar best supporting actor": (r"Academy Award for Best Supporting Actor$", ["Films featuring a Best Supporting Actor Academy Award–winning performance"]),
    "oscar best supporting actress": (r"Academy Award for Best Supporting Actress$", ["Films featuring a Best Supporting Actress Academy Award–winning performance"]),
    "oscar best international film": (None, ["Best International Feature Film Academy Award winners"]),
    "oscar best animated film": (None, ["Best Animated Feature Academy Award winners"]),
    "oscar best documentary": (None, ["Best Documentary Feature Academy Award winners"]),
    "oscar best screenplay": (r"Academy Award for Best Writing", []),
    "oscar best cinematography": (r"Academy Award for Best Cinematography", []),
    "oscar best score": (r"Academy Award for Best Original (?:Dramatic )?Score", ["Films that won the Best Original Score Academy Award"]),
    "oscar best visual effects": (r"Academy Award for Best Visual Effects", ["Films that won the Best Visual Effects Academy Award"]),
}

_GIVEN_TO_THE_FILM = "SELECT DISTINCT ?tmdb ?award WHERE { ?film wdt:P4947 ?tmdb ; wdt:P166 ?award }"
_GIVEN_FOR_THE_FILM = "SELECT DISTINCT ?tmdb ?award WHERE { ?who p:P166 ?st . ?st ps:P166 ?award ; pq:P1686 ?film . ?film wdt:P4947 ?tmdb }"
_NAMES = 'SELECT ?award ?name WHERE { VALUES ?award { %s } ?award rdfs:label ?name FILTER(LANG(?name) = "en") }'
# A page with no Wikidata item leaves `?film` empty, and an empty one matched all 294,293 films: hence BOUND, and the
# written order, without which the server starts from those films and runs out of time.
_LISTED = """SELECT DISTINCT ?tmdb WHERE {
  hint:Query hint:optimizer "None" .
  SERVICE wikibase:mwapi { bd:serviceParam wikibase:endpoint "en.wikipedia.org" ; wikibase:api "Generator" ; %s .
    ?film wikibase:apiOutputItem mwapi:item }
  FILTER(BOUND(?film)) ?film wdt:P4947 ?tmdb }"""
_CATEGORY = 'mwapi:generator "categorymembers" ; mwapi:gcmtitle "Category:%s" ; mwapi:gcmlimit "max"'
_ARTICLE = 'mwapi:generator "links" ; mwapi:titles "%s" ; mwapi:gplnamespace "0" ; mwapi:gpllimit "max"'


def _ask(client: httpx.Client, query: str) -> list:
    time.sleep(1)
    response = client.post(ENDPOINT, data={"query": query})
    response.raise_for_status()
    rows = csv.DictReader(io.StringIO(response.text))
    return [r for r in rows if r.get("tmdb", "0").isdigit()]  # one film has a web address where its number goes


def load() -> dict:
    with httpx.Client(timeout=70, headers={"Accept": "text/csv", "User-Agent": "film-awards-loader/1.0"}) as client:
        films = defaultdict(set)
        for query in (_GIVEN_TO_THE_FILM, _GIVEN_FOR_THE_FILM):
            for row in _ask(client, query):
                films[row["award"].rsplit("/", 1)[1]].add(int(row["tmdb"]))
        qids, names = [q for q in films if q.startswith("Q")], {}
        for i in range(0, len(qids), 1000):
            rows = _ask(client, _NAMES % " ".join(f"wd:{q}" for q in qids[i:i + 1000]))
            names |= {r["award"].rsplit("/", 1)[1]: r["name"] for r in rows}
        categories = {}
        for title in dict.fromkeys(t for _, titles in AWARDS.values() for t in titles):
            categories[title] = {int(r["tmdb"]) for r in _ask(client, _LISTED % ((_ARTICLE if title in ARTICLES else _CATEGORY) % title))}
            print(f"  {len(categories[title]):4d}  {title}", flush=True)
    out = {}
    for award, (pattern, titles) in AWARDS.items():
        taken = [q for q, name in names.items() if pattern and re.match(pattern, name)]
        out[award] = sorted((MISSING if award in ("goya", "goya best film") else set()).union(*(films[q] for q in taken), *(categories[t] for t in titles)))
        print(f"{award}: {len(out[award])} films, from {sorted(names[q] for q in taken)}", flush=True)
    return out


def main() -> int:
    found = load()
    before = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    if wrong := {a: (len(before.get(a, [])), len(ids)) for a, ids in found.items() if not ids or len(ids) < MIN_KEPT * len(before.get(a, [])) or len(ids) > MAX_FILMS}:
        print(f"Not written, these came back too short or too long (before, now): {wrong}")
        return 1
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text("{\n" + ",\n".join(f"{json.dumps(a)}: {json.dumps(ids, separators=(',', ':'))}" for a, ids in found.items()) + "\n}\n", encoding="utf-8", newline="\n")
    print(f"{OUT.name}: {len(found)} awards, {len(set().union(*found.values()))} films")
    return 0


if __name__ == "__main__":
    sys.exit(main())
