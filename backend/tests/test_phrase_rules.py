"""What the Magic Box understands without a model.

Groq went from 1,000 to 100 requests a day in December 2026, for the whole site, and what the model read it also made up:
countries, languages and awards nobody had said. So the phrase is read with rules. These are the 24 ideas of the study of
2026-12-24 in both languages (the ten first films of each are checked against the real catalogue in
`test_magic_box_without_model_integration.py`), and one case for each fault that turned up on the way.
"""
from dataclasses import replace

import pytest

from services.nlp_search import FILTERS_ONLY, MovieSearchIntent, finalize_intent, intent_from_phrase, try_parse_simple_intent
from services.phrase_rules import Known, read_phrase
from services.phrase_words import AWARD_FILMS, AWARDS, TOP_PRIZE

KNOWN = Known(
    people={
        "al pacino": ("Al Pacino", {"actor": 40, "director": 2}), "isabelle huppert": ("Isabelle Huppert", {"actor": 50}),
        "akira kurosawa": ("Akira Kurosawa", {"director": 30, "writer": 40}), "ennio morricone": ("Ennio Morricone", {"composer": 90}),
        "charlie kaufman": ("Charlie Kaufman", {"writer": 7, "director": 3}), "philip kaufman": ("Philip Kaufman", {"director": 6, "writer": 5}),
        "truman capote": ("Truman Capote", {"writer": 4}), "lauren german": ("Lauren German", {"actor": 4}), "oscar isaac": ("Oscar Isaac", {"actor": 30}),
    },
    surnames={"pacino": "al pacino", "huppert": "isabelle huppert", "kurosawa": "akira kurosawa", "morricone": "ennio morricone", "kaufman": ""},
    common_words=frozenset("pierden madre lose mother extraños ascensor strangers elevator mismo hombre vida perro largo viaje longer ultimos".split()),
    tags={"pelo": "hair", "isolated house": "isolated house", "heist": "heist", "west germany": "west germany", "japan": "japan"},
    companies={"kyoto animation": "Kyoto Animation"},
)
GHOSTS = ["ghost", "haunt", "poltergeist", "supernatural"]
USA = ["United States", "USA"]
NORDIC = ["Sweden", "Denmark", "Norway", "Finland", "Iceland"]


@pytest.mark.parametrize("spanish, english, fields, tags", [
    ("cine mudo", "silent films", {"facts": ["silent film"]}, []),
    ("cine alemán", "German cinema", {"countries": ["Germany", "West Germany", "East Germany"]}, []),
    ("cine soviético", "Soviet cinema", {"countries": ["Soviet Union"]}, []),
    ("cine iraní", "Iranian films", {"countries": ["Iran"]}, []),
    ("acción de Hong Kong", "Hong Kong action movies", {"countries": ["Hong Kong"], "include_genres": ["Action"]}, []),
    ("policíaco nórdico", "Nordic noir", {"countries": NORDIC, "include_genres": ["Crime"]}, ["detective"]),
    ("películas con Al Pacino", "movies with Al Pacino", {"crew_role": "actor", "crew_name": "Al Pacino"}, []),
    ("thrillers con Isabelle Huppert", "thrillers starring Isabelle Huppert",
     {"crew_role": "actor", "crew_name": "Isabelle Huppert", "include_genres": ["Thriller"]}, []),
    ("las mejores de Kurosawa", "best Kurosawa movies", {"min_vectorbox_score": 75, "crew_role": "director", "crew_name": "Akira Kurosawa"}, []),
    ("terror en una casa aislada sin fantasmas", "horror in an isolated house without ghosts",
     {"include_genres": ["Horror"], "exclude_terms": GHOSTS}, ["isolated house"]),
    ("mafia que no sea americana", "mafia movies that are not American", {"exclude_countries": USA}, ["mafia"]),
    ("juicios de los 90", "90s courtroom movies", {"year_min": 1990, "year_max": 1999}, ["courtroom"]),
    ("la del tío que revive el mismo día", "the one where a man relives the same day", {}, ["time loop"]),
    ("ganadoras de la Palma de Oro", "Palme d'Or winners", {"awards": ["palme d'or"]}, []),
    ("en blanco y negro modernas", "modern black and white films", {"facts": ["black and white"], "year_min": 2000, "year_max": None}, []),
    ("épica de más de tres horas", "epic longer than three hours", {"min_runtime_minutes": 180}, ["epic"]),
    ("periodistas, basada en hechos reales", "journalists, based on a true story", {"facts": ["based on true story"]}, ["journalist"]),
    ("comedias en Netflix", "comedies on Netflix", {"include_genres": ["Comedy"], "providers": [8]}, []),
    ("dirigidas por mujeres", "directed by women", {"facts": ["woman director"]}, []),
])
def test_the_study_phrases_need_no_model(spanish, english, fields, tags):
    for query in (spanish, english):
        phrase = read_phrase(query, KNOWN)
        assert (phrase.fields, phrase.tags, phrase.rest) == (fields, tags, []), query


def test_the_last_five_years_and_a_mood():
    from datetime import date

    for query in ("terror de los últimos cinco años", "horror from the last five years"):
        assert read_phrase(query, KNOWN).fields == {"include_genres": ["Horror"], "year_min": date.today().year - 5, "year_max": None}, query
    for query in ("quiero llorar", "make me cry"):
        assert read_phrase(query, KNOWN).fields["mood"] == "moving", query


@pytest.mark.parametrize("query, like, compare, fields", [
    ("como Blade Runner pero más triste", "blade runner", {"gravedad": 1, "humanidad": 1}, {"mood": "sadder"}),
    ("like Blade Runner but sadder", "blade runner", {"gravedad": 1, "humanidad": 1}, {"mood": "sadder"}),
    ("como Alien pero en comedia", "alien", {}, {"include_genres": ["Comedy"]}),
    ("like Alien but a comedy", "alien", {}, {"include_genres": ["Comedy"]}),
    ("algo parecido a Drive, más corto", None, None, None),
    ("something like In the Mood for Love but shorter", "in the mood for love", {"runtime": -1}, {}),
])
def test_like_a_film_with_a_change(query, like, compare, fields):
    phrase = read_phrase(query, KNOWN)
    if like is None:
        assert phrase.like and "drive" in phrase.like
        return
    assert (phrase.like, phrase.compare, phrase.fields) == (like, compare, fields)


@pytest.mark.parametrize("query, fields", [
    # A list of things not wanted, whatever the first one is and however it is linked.
    ("thriller sin violencia ni fantasmas", {"include_genres": ["Thriller"], "exclude_terms": ["violence", "brutality", "gore", *GHOSTS]}),
    ("horror without gore or ghosts", {"include_genres": ["Horror"], "exclude_terms": ["gore", *GHOSTS]}),
    # "Pero sin comedia" was read as wanting comedy.
    ("romance pero sin comedia", {"include_genres": ["Romance"], "exclude_genres": ["Comedy"]}),
    # Gave family films.
    ("animation not for kids", {"include_genres": ["Animation"], "exclude_genres": ["Family"]}),
    ("animación que no sea para niños", {"include_genres": ["Animation"], "exclude_genres": ["Family"]}),
    # What no row of the catalogue can tell is said, not dropped in silence.
    ("terror sin sustos baratos", {"include_genres": ["Horror"], "not_applied": ["sin sustos baratos"]}),
    ("comedias en Criterion Channel", {"include_genres": ["Comedy"], "not_applied": ["Criterion Channel"]}),
])
def test_what_is_not_wanted_is_never_what_is_searched(query, fields):
    phrase = read_phrase(query, KNOWN)
    assert {k: v for k, v in phrase.fields.items() if k != "exclude_terms"} == {k: v for k, v in fields.items() if k != "exclude_terms"}
    assert set(fields.get("exclude_terms", [])) <= set(phrase.fields.get("exclude_terms", []))
    assert not phrase.rest


@pytest.mark.parametrize("query, years", [
    ("comedias de los años 20", (1920, 1929)),  # read as the 2020s
    ("cine de los noventa", (1990, 1999)),
    ("thrillers de finales de los 70", (1976, 1979)),
    ("clásicos de los 90", (1990, 1999)),  # "clásico" alone is before 1985
    ("clásicos", (None, 1985)),
    ("entre 1950 y 1965", (1950, 1965)),
    ("un hombre viejo y su perro", None),  # he is old, the film need not be
    # Until 2026-12-25 "una casa antigua encantada" left out every film after 1985.
    ("una casa antigua encantada", None), ("la maldición de una antigua leyenda", None), ("un pianista de música clásica", None), ("a classic car", None),
    ("un clásico de aventuras", (None, 1985)), ("una comedia romántica antigua", (None, 1985)), ("a classic heist movie", (None, 1985)), ("una de las antiguas", (None, 1985)),
])
def test_years(query, years):
    fields = read_phrase(query, KNOWN).fields
    assert (("year_min" in fields or None) and (fields["year_min"], fields["year_max"])) == years


@pytest.mark.parametrize("query, minutes", [
    ("épica de hora y media", (None, 90)), ("menos de 100 min", (None, 100)), ("under an hour and a half", (None, 90)),
    ("de 2h 30min como mucho", (None, 150)), ("un documental largo", (150, None)), ("un viaje largo", (None, None)),
    # Until 2026-12-25 the word was dropped in silence after an age or a theme.
    ("cine quinqui español antiguo corto", (40, 90)), ("cine quinqui corto", (40, 90)), ("un thriller de atracos corto", (40, 90)), ("cine de vampiros largo", (150, None)),
    ("una película de un atraco corto", (None, None)), ("una chica de pelo corto", (None, None)),
])
def test_minutes(query, minutes):
    fields = read_phrase(query, KNOWN).fields
    assert (fields.get("min_runtime_minutes"), fields.get("max_runtime_minutes")) == minutes


@pytest.mark.parametrize("query, credit", [
    ("música de Morricone", ("composer", "Ennio Morricone")), ("Ennio Morricone music", ("composer", "Ennio Morricone")),
    ("guion de Charlie Kaufman", ("writer", "Charlie Kaufman")), ("akira kurozawa", (None, None)), ("kurosava", ("director", "Akira Kurosawa")),
    ("written by kaufman", (None, None)),  # there are two, and it was given to the wrong one
    ("una película sobre Truman Capote", (None, None)),  # he is what it is about
    ("german cinema", (None, None)),  # not Lauren German's
])
def test_people(query, credit):
    fields = read_phrase(query, KNOWN).fields
    if query == "akira kurozawa":
        credit = (fields.get("crew_role"), fields.get("crew_name"))  # either mended or left for the model, never another person
        assert credit in ((None, None), ("director", "Akira Kurosawa"))
    assert (fields.get("crew_role"), fields.get("crew_name")) == credit


@pytest.mark.parametrize("query, fields", [
    # Where it happens is not where it was made, nor the years it tells the ones it was shot in.
    ("ambientada en Japón", {"facts": ["japan"]}), ("cine japonés", {"countries": ["Japan"]}),
    ("en Disney+", {"providers": [337]}), ("de Disney", None),
    # When it will be seen says nothing of the film: it found films with "Sunday" in the title.
    ("una peli de terror para el sábado por la noche", {"include_genres": ["Horror"]}),
    ("a horror movie for tonight with my girlfriend", {"include_genres": ["Horror"]}),
    # Typos of the words the rules can read.
    ("comdia romantica", {"include_genres": ["Comedy", "Romance"], "all_genres": True}),
    ("drama dirijido por mujeres", {"include_genres": ["Drama"], "facts": ["woman director"]}),
    ("del estudio Kyoto Animation", {"production_companies": ["Kyoto Animation"]}),
    ("noir con luces de neón", None),  # NEON is a distributor
    # Said of a list that is no horror, it rules the horror out.
    ("drama sin sustos", {"include_genres": ["Drama"], "exclude_genres": ["Horror"]}),
])
def test_facts(query, fields):
    phrase = read_phrase(query, KNOWN)
    if fields is None:
        assert ("production_companies" in phrase.fields) is (query == "de Disney")
        return
    assert phrase.fields == fields


@pytest.mark.parametrize("query, tags, countries", [
    ("documentales de Corea del Norte", ["north korea"], None),  # gave concerts from Seoul
    ("documentaries about North Korea", ["north korea"], None),
    ("documentales coreanos", [], ["South Korea"]),
    ("terror con muñecas", ["doll"], None),
])
def test_a_place_no_film_was_made_in_is_what_it_is_about(query, tags, countries):
    phrase = read_phrase(query, KNOWN)
    assert (phrase.tags, phrase.fields.get("countries"), phrase.rest) == (tags, countries, [])


@pytest.mark.parametrize("query", ["un drama sobre México", "a documentary about France", "soldados alemanes"])
def test_a_country_it_talks_of_is_not_where_it_was_made(query):
    assert "countries" not in read_phrase(query, KNOWN).fields


@pytest.mark.parametrize("query", ["que hagan llorar", "que me haga llorar", "movies that make you cry"])
def test_to_make_one_cry_is_a_tone_whoever_cries(query):
    phrase = read_phrase(query, KNOWN)
    assert (phrase.fields.get("mood"), phrase.rest) == ("moving", [])


@pytest.mark.parametrize("query, fields, labels", [
    ("la mejor película de Cannes", {"awards": ["palme d'or"]}, ["mejor pelicula de cannes"]),
    ("películas premiadas en Cannes", {"awards": ["cannes"]}, ["cannes"]),
    ("ganadoras del Goya a la mejor película", {"awards": ["goya best film"]}, ["goya a la mejor pelicula"]),
    ("Best Picture winners", {"awards": ["oscar best film"]}, ["best picture winners"]),
    ("Oscar a mejor vestuario", {"min_oscar_wins": 1, "not_applied": ["mejor vestuario"]}, []),
    ("Goya a mejor vestuario", {"awards": ["goya"], "not_applied": ["mejor vestuario"]}, ["goya"]),
    # Who was nominated is only known of the Oscars.
    ("nominadas al Oscar", {"facts": ["oscar nominated"]}, []), ("nominadas al Goya", {"not_applied": ["nominadas al goya"]}, []),
    ("premios Feroz", {"not_applied": ["Feroz"]}, []),
    # The same words that are no award.
    ("películas con Oscar Isaac", {"crew_role": "actor", "crew_name": "Oscar Isaac"}, []), ("una peli sobre Goya", {}, []),
    ("ambientada en Venecia", {"facts": ["venice, italy"]}, []), ("premiadas en Venecia", {"awards": ["venice"]}, ["venecia"]),
    ("sobre un festival de música", {}, []), ("una premiada actriz pierde la memoria", {}, []),
])
def test_awards(query, fields, labels):
    """Until 2026-12-25 "Oscar a mejor película" was any Oscar, and the Palme d'Or could not be asked for."""
    phrase = read_phrase(query, KNOWN)
    assert phrase.fields == fields
    assert [phrase.labels[award] for award in phrase.fields.get("awards", [])] == labels


@pytest.mark.parametrize("award, won, did_not", [
    # Viridiana, Parasite · The Mask, which the open data gives one, and Roma, which won the Golden Lion
    ("palme d'or", {4497, 496243}, {854, 426426}),
    ("golden lion", {426426}, {496243}),
    # Volver · The Skin I Live In, which won four Goyas and not that one
    ("goya best film", {219}, {63311}), ("goya", {219, 63311}, {496243}),
    # Parasite · The Favourite, nominated for ten Oscars, which won the one for the actress
    ("oscar best film", {496243}, {375262}), ("bafta", {375262}, set()),
])
def test_the_list_of_winners(award, won, did_not):
    films = set(AWARD_FILMS[award])
    assert won <= films and not did_not & films


def test_every_award_that_can_be_asked_for_has_winners():
    """The names are written by hand and the lists come from a script: one without the other finds nothing, in silence."""
    asked = set(AWARDS.values()) | set(TOP_PRIZE.values()) | {"any award"}
    assert {award for award in asked if len(AWARD_FILMS.get(award, [])) < 10} == {"oscar"}  # OMDb counts those, film by film


@pytest.mark.parametrize("query, fields, tags", [
    ("películas de payasos", {}, ["clown"]), ("terror sin payasos", {"include_genres": ["Horror"], "exclude_terms": ["clown"]}, []),
    ("muñeco de nieve", {}, ["snowman"]),  # was a doll, and snow
    ("terror en una casa aislada", {"include_genres": ["Horror"]}, ["isolated house"]),  # "en casa" is no name for a house
    ("un viaje en el tiempo", {}, ["time travel"]), ("mafia italiana", {"countries": ["Italy"]}, ["mafia"]),
    ("la muerte de un hijo", {}, ["death of a child"]), ("death of a child", {}, ["death of a child"]),
    ("dilemas éticos", {}, ["ethical dilemma"]),  # was mended into "épicos"
    ("la muerte del mejor amigo", {}, ["death of best friend"]),  # were the best films about a death
    ("abuso infantil", {}, ["child abuse"]), ("cine infantil", {"audience_request": True, "include_genres": ["Family"], "mpaa_ratings": ["G", "PG"]}, []),
])
def test_the_catalogues_words_in_spanish(query, fields, tags):
    """Most of the catalogue's 5,300 commonest tags had no Spanish name: 72 of 101 requests that another model wrote for tags
    taken at random had to go to the model, whose quota is 100 a day (2026-12-25)."""
    known = replace(KNOWN, tags={**KNOWN.tags, "clown": "clown", "payaso": "clown", "payasos": "clown", "snowman": "snowman", "muneco de nieve": "snowman",
                                 "death of child": "death of a child", "muerte de hijo": "death of a child", "abuso infantil": "child abuse", "child": "child", "dilemas eticos": "ethical dilemma", "muerte del mejor amigo": "death of best friend", "mafia italiana": "italian american"})
    phrase = read_phrase(query, known)
    assert (phrase.fields, phrase.tags, phrase.rest) == (fields, tags, [])


def test_one_plain_word_more_is_no_reason_to_ask_the_model():
    assert try_parse_simple_intent("x", read_phrase("un atraco con un perro", KNOWN))
    # Two words of plot are, and so is a name the catalogue has never seen.
    assert try_parse_simple_intent("x", read_phrase("un hombre pierde a su madre en un ascensor", KNOWN)) is None
    assert try_parse_simple_intent("x", read_phrase("un atraco de Zzyzxov", KNOWN)) is None


def test_the_readers_own_words_go_back_with_what_was_understood():
    phrase = read_phrase("atracos en una casa aislada", KNOWN)
    intent = intent_from_phrase(phrase, semantic_query="x", reasoning=FILTERS_ONLY)
    assert intent.labels == {"heist": "atracos", "isolated house": "casa aislada"}


def test_nothing_of_the_models_own_becomes_a_filter():
    """Seen in the 24 phrases of 2026-12-24: a country, a language and an award that nobody had written."""
    out = finalize_intent(MovieSearchIntent(
        semantic_query="twins", reasoning="r", countries=["United States"], original_language="en", awards=["cannes"],
        crew_role="director", crew_name="David Cronenberg", min_oscar_wins=2, year_min=1980, year_max=1989, min_metacritic=70,
    ), "dos gemelos que se odian")
    assert [getattr(out, name) for name in (
        "countries", "original_language", "awards", "crew_role", "crew_name", "min_oscar_wins", "year_min", "year_max", "min_metacritic",
    )] == [None] * 9
    assert out.semantic_query == "twins"


def test_the_model_is_not_told_of_the_fields_it_may_not_write():
    from services.nlp_search import _json_schema_format

    schema = _json_schema_format(MovieSearchIntent)["json_schema"]["schema"]
    assert not {"tags", "providers", "facts", "mood", "mood_bounds", "exclude_genres", "exclude_terms", "not_applied", "labels", "awards"} & set(schema["properties"])
