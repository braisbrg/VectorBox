"""The `original_language` guard — Fase -1.2.

Born from a measurement, not a hunch: on 2026-07-26 the same query, sent ten
times, came back with `original_language="es"` six times and `None` four. The
query ("algo lento y triste sobre el duelo, sin sustos") names no language, and
the model's own `reasoning` never mentioned one — so the field was improvisation,
and the two answers were materially different products (Pain and Glory / Cría
cuervos versus Drive My Car / Ordinary People).

These tests are offline: they exercise the deterministic guard, not the LLM.
A test that called Groq would be slow, flaky and would burn the daily quota that
started this whole investigation.
"""
import pytest

from services.nlp_search import (
    MovieSearchIntent,
    _query_names_a_language,
    guard_language_filter,
    strip_era_from_semantic_query,
    normalize_language,
)


def _intent(**kw) -> MovieSearchIntent:
    kw.setdefault("semantic_query", "x")
    kw.setdefault("reasoning", "test fixture")
    return MovieSearchIntent(**kw)


# ── queries that must NOT keep a language filter ─────────────────────────────
@pytest.mark.parametrize("query", [
    "algo lento y triste sobre el duelo, sin sustos",   # the measured regression
    "something slow and sad about grief, no jump scares",
    "una peli de atracos con estilo",
    "a stylish heist movie",
    "películas para ver con mis padres",
    "terror psicológico de los 90",
])
def test_drops_language_when_query_never_asked(query):
    out = guard_language_filter(_intent(original_language="es"), query)
    assert out.original_language is None, f"guard let an unrequested filter through: {query!r}"


# ── queries that legitimately ask for one ────────────────────────────────────
@pytest.mark.parametrize("query,keep", [
    ("cine español de los 80", "es"),
    ("Korean cinema, slow burn", "ko"),
    ("algo en francés, ligero", "fr"),
    ("thrillers japoneses", "ja"),
    ("cine europeo de los 70", "fr"),          # region counts as a cue
    ("nordic noir", "sv"),
    ("películas en habla hispana", "es"),
    ("something foreign with subtitles", "ja"),
])
def test_keeps_language_when_query_asked(query, keep):
    out = guard_language_filter(_intent(original_language=keep), query)
    assert out.original_language == keep, f"guard dropped a legitimate filter: {query!r}"


def test_accents_do_not_matter():
    assert _query_names_a_language("cine japonés")
    assert _query_names_a_language("cine japones")


def test_guard_is_a_noop_when_the_model_set_nothing():
    out = guard_language_filter(_intent(original_language=None), "cine español")
    assert out.original_language is None


def test_guard_leaves_other_filters_alone():
    """The fix is surgical: the 'atracos europeos años 70' case must survive."""
    out = guard_language_filter(
        _intent(year_min=1970, year_max=1979, countries=["France", "Italy"], original_language="fr"),
        "atracos con mucho estilo, cine europeo de los 70",
    )
    assert (out.year_min, out.year_max) == (1970, 1979)
    assert out.countries == ["France", "Italy"]
    assert out.original_language == "fr"


def test_language_name_still_coerced_to_iso():
    """Pre-existing behaviour must not regress: the LLM sometimes says 'Spanish'."""
    assert normalize_language("Spanish") == "es"
    assert normalize_language("es") == "es"
    assert normalize_language("Klingon") is None
    assert _intent(original_language="Spanish").original_language == "es"


def test_client_disables_sdk_retries():
    """Fase -1.1: the SDK's own retry defeated PARSER_CHAIN's whole purpose.

    Guards the fix that took a 10-parse burst from a 16.4s median back to ~1.4s.
    """
    import inspect
    from services import nlp_search

    # Comment lines mention the flag too — count only real code.
    code = [ln for ln in inspect.getsource(nlp_search.get_llm_client).splitlines()
            if not ln.lstrip().startswith("#")]
    clients = sum("AsyncOpenAI(" in ln for ln in code)
    disabled = sum("max_retries=0" in ln for ln in code)
    assert clients == disabled == 2, (
        f"every LLM client must pass max_retries=0 (found {clients} clients, "
        f"{disabled} with the flag) — otherwise a 429 sleeps ~15s retrying the "
        "same model instead of falling through to PARSER_CHAIN[1]"
    )


# ── semantic_query nunca puede llegar vacío al embedder ──────────────────────
def test_empty_semantic_query_falls_back_to_the_raw_query():
    """Regression: an empty semantic_query 500'd the whole search.

    Found live 2026-07-28 with "algo que terminemos mis padres y yo sin
    discutir": the model returned a schema-valid intent with semantic_query="",
    which reached generate_embedding and raised "No text available for embedding
    generation". Reachable from ordinary user input, so it was a crash anyone
    could trigger by typing the wrong sentence.
    """
    from services.nlp_search import ensure_semantic_query, finalize_intent

    q = "algo que terminemos mis padres y yo sin discutir"
    for empty in ["", "   ", "\n"]:
        out = ensure_semantic_query(_intent(semantic_query=empty), q)
        assert out.semantic_query == q

    # a real expansion must survive untouched
    good = ensure_semantic_query(_intent(semantic_query="grief, mourning, loss"), q)
    assert good.semantic_query == "grief, mourning, loss"

    # and finalize_intent must apply BOTH repairs at once
    both = finalize_intent(_intent(semantic_query="", original_language="es"), q)
    assert both.semantic_query == q
    assert both.original_language is None


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", ["the first model", "the second model", "nobody", "there is no key"])
async def test_the_phrase_rules_whoever_answers(monkeypatch, answers):
    """The model, its substitute and the two ways of giving up: none may lose a filter that was said, nor add one that was
    not. With the quota spent (100 requests a day since December 2026) the last two are the everyday case."""
    from services import nlp_search

    calls = []

    async def model(*_args, **_kw):
        calls.append(1)
        if answers == "nobody" or (answers == "the second model" and len(calls) == 1):
            raise RuntimeError("429")
        return _intent(semantic_query="", original_language="es", countries=["France"], include_genres=["Drama"])

    monkeypatch.setenv("GROQ_API_KEY", "not-a-key")
    monkeypatch.setattr(nlp_search, "_invoke_intent_model", model)
    monkeypatch.setattr(nlp_search, "get_llm_client", lambda: None if answers == "there is no key" else object())

    query = "algo de terror que no sea muy largo sobre gemelos que se odian"
    out = await nlp_search.parse_user_intent(query)

    assert out.semantic_query.strip()
    assert (out.include_genres, out.min_runtime_minutes, out.max_runtime_minutes) == (["Horror"], 40, 90)
    assert (out.original_language, out.countries) == (None, None)
    assert nlp_search.parse_failed(out) is (answers in ("nobody", "there is no key"))


# ── revisión 2026-07-28: países y falsos positivos por substring ─────────────
@pytest.mark.parametrize("query", [
    "cine de Corea del Sur",
    "películas de Japón",
    "algo de Francia, años 60",
    "films from France",
    "movies from Korea",
])
def test_country_names_count_as_cues(query):
    """The first cue list had adjectives but no country names — these all
    dropped a legitimate filter."""
    out = guard_language_filter(_intent(original_language="xx"), query)
    assert out.original_language == "xx", f"country name not recognised: {query!r}"


@pytest.mark.parametrize("query", [
    "movies like Chinatown",        # 'china' was a substring hit
    "algo como Indiana Jones",      # 'india' would be, with substring matching
])
def test_titles_containing_country_substrings_are_not_cues(query):
    out = guard_language_filter(_intent(original_language="zh"), query)
    assert out.original_language is None, f"substring false positive: {query!r}"


def test_stems_still_match_inflected_forms():
    assert _query_names_a_language("películas subtituladas")
    assert _query_names_a_language("cine extranjero, dobladas mejor")


@pytest.mark.parametrize("query", [
    "thrillers japoneses",     # -es plural, the regression the review itself caused
    "dramas coreanos",         # -s plural, ES
    "korean thrillers",        # -s plural, EN
    "películas francesas",
])
def test_plural_forms_still_match(query):
    assert _query_names_a_language(query), f"plural not recognised: {query!r}"


# ── the era guard ────────────────────────────────────────────────────────────
#
# Same shape of bug as the language one: the schema forbids era in
# `semantic_query`, the model emits it anyway, and the cost is measurable —
# "…crime, cool, retro, 1970s, slick, gangster, action" answered "atracos de los
# 70" with Shaft and Sweet Sweetback, while the era-free English parse of the
# same sentence answered with The Sting and Le Cercle Rouge.
@pytest.mark.parametrize("dirty,clean", [
    ("heist, stylish, caper, crime, cool, retro, 1970s, slick",
     "heist, stylish, caper, crime, cool, retro, slick"),
    ("comedy, humour, 80s, silly", "comedy, humour, silly"),
    ("noir, detective, 1974, rain-soaked", "noir, detective, rain-soaked"),
    ("gritty crime drama of the 70's", "gritty crime drama of the"),
    ("terror, sustos, años 90", "terror, sustos"),
])
def test_era_guard_strips_decade_tokens(dirty, clean):
    out = strip_era_from_semantic_query(
        _intent(semantic_query=dirty, year_min=1970, year_max=1979)
    )
    assert out.semantic_query == clean


def test_era_guard_only_fires_when_the_era_survives_as_a_filter():
    """No year filter means the era words are the ONLY record of it — stripping
    them would lose the constraint outright."""
    out = strip_era_from_semantic_query(_intent(semantic_query="heist, 1970s"))
    assert out.semantic_query == "heist, 1970s"


def test_era_guard_keeps_aesthetic_words():
    """'retro'/'vintage' describe a look a film description can contain; only
    decade and year MARKERS are duplicated by year_min/year_max."""
    out = strip_era_from_semantic_query(
        _intent(semantic_query="retro, vintage, classic", year_min=1970)
    )
    assert out.semantic_query == "retro, vintage, classic"


def test_era_guard_never_empties_the_field():
    """`semantic_query` is required downstream; an all-era expansion must keep
    its original text rather than reach the embedder blank."""
    out = strip_era_from_semantic_query(_intent(semantic_query="1970s", year_min=1970))
    assert out.semantic_query == "1970s"
