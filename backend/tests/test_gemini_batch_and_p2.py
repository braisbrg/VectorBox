"""Hermetic tests for P2 text normalization and Gemini Batch API enrichment helpers."""
from types import SimpleNamespace

from scripts.gemini_batch_enrich import (
    _default_thinking_config,
    audit_descriptions,
    build_batch_jsonl_line,
    extract_usage_from_batch_line,
    parse_batch_response_line,
)
from services.cinematic_enricher import build_cinematic_messages
from services.embedding_service import embedding_text, normalize_embedding_text


def test_normalize_embedding_text_unifies_hyphens_quotes_and_mood_prefix():
    raw = "A slow\u2011burn \u201cnoir\u201d study\u2014taut and bleak.   Mood: tense, moody, noir."
    norm = normalize_embedding_text(raw)
    assert norm == 'A slow-burn "noir" study-taut and bleak. tense, moody, noir.'
    assert "Mood:" not in norm
    assert "\u2011" not in norm

    out = embedding_text({"text_override": raw, "overview": "ignored"})
    assert out == norm


def test_build_cinematic_messages_keeps_factual_guardrail_and_name_ban():
    sys_msg, user_msg = build_cinematic_messages(
        title="Shadows and Fog",
        overview="A mist-filled monochrome town faces a phantom killer.",
        genres=["Comedy", "Mystery"],
        keywords=["noir", "circus"],
        directors=["Woody Allen"],
        cast=["Mia Farrow"],
        year=1991,
        original_language="en",
        countries=["United States"],
        runtime=85,
        mpaa_rating="PG-13",
        tagline="One night in the mist.",
    )
    assert "STRICT NAME-BAN" in sys_msg
    assert "FACTUAL GROUNDING" in sys_msg
    assert "black-and-white" in sys_msg
    assert "Kafkaesque" in sys_msg
    assert "Studio Ghibli" in sys_msg
    assert "masterclass" in sys_msg
    assert "numeric runtimes" in sys_msg
    assert "MPAA ratings" in sys_msg
    assert "NEVER use broad continental" in sys_msg
    assert "Additional synopsis context" not in user_msg  # no overview_alt passed
    assert "Decade: 1990s" in user_msg
    assert "Runtime: 85 min" in user_msg
    assert "Rating: PG-13" in user_msg
    assert "Origin/Language: United States | language: en" in user_msg
    assert "Comedy, Mystery" in user_msg
    assert "Tagline (tonal context only - DO NOT quote or copy names): One night in the mist." in user_msg
    # Test overview_alt inclusion threshold (<150 EN + >len(EN)+40 ES) vs omission (>=150 EN)
    _, user_short = build_cinematic_messages(
        title="Backrooms",
        overview="A strange doorway appears in the basement of a furniture showroom.",
        genres=["Horror"],
        keywords=[],
        directors=[],
        cast=[],
        year=2026,
        overview_alt="Una extrana puerta aparece en el sotano de una exposicion de muebles y abre un laberinto interminable de pasillos amarillos.",
    )
    assert "Additional synopsis context (Spanish" in user_short

    _, user_long = build_cinematic_messages(
        title="Her",
        overview="A lonely writer develops an unlikely relationship with an operating system designed to meet his every need and reflect every subtle emotion he experiences in modern urban isolation.",
        genres=["Drama"],
        keywords=[],
        directors=[],
        cast=[],
        year=2013,
        overview_alt="Un escritor solitario entabla una relacion con un sistema operativo avanzado en un futuro cercano repleto de melancolia y soledad digital urbana.",
    )
    assert "Additional synopsis context" not in user_long

    # Example bodies in v3 must not contain a Mood: label
    examples_body = user_msg.split("Example A", 1)[1].split("Now write", 1)[0]
    assert "Mood:" not in examples_body


def test_thinking_config_per_gemini_family():
    assert _default_thinking_config("gemini-3.5-flash-lite") == {"thinkingLevel": "minimal"}
    assert _default_thinking_config("gemini-3.6-flash") == {"thinkingLevel": "minimal"}
    assert _default_thinking_config("gemini-3.8-flash") == {"thinkingLevel": "low"}
    assert _default_thinking_config("gemini-4-hydrogen") == {"thinkingLevel": "low"}
    assert _default_thinking_config("gemini-2.5-flash-lite") == {"thinkingBudget": 0}


def test_build_batch_jsonl_line_schema_and_response_parser():
    movie = SimpleNamespace(
        tmdb_id=19200,
        title="Shadows and Fog",
        overview="In a shadowy foggy town, a timid clerk is drawn into a nocturnal hunt for a strangler.",
        genres=["Comedy", "Mystery", "Crime"],
        keywords=["black and white", "noir"],
        directors=["Woody Allen"],
        cast=["Woody Allen", "Mia Farrow"],
        year=1991,
    )
    line_lite = build_batch_jsonl_line(movie, model="gemini-3.5-flash-lite")
    assert line_lite["key"] == "19200"
    req_lite = line_lite["request"]
    assert "parts" in req_lite["system_instruction"]
    assert req_lite["contents"][0]["role"] == "user"
    assert req_lite["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}
    assert req_lite["generationConfig"]["maxOutputTokens"] == 250

    movie_full = SimpleNamespace(
        tmdb_id=129,
        title="Spirited Away",
        overview="A girl wanders into a spirit bathhouse.",
        genres=["Animation", "Family", "Fantasy"],
        keywords=["spirit world"],
        directors=["Hayao Miyazaki"],
        cast=["Rumi Hiiragi"],
        year=2001,
        original_language="ja",
        omdb_countries=["Japan"],
        runtime=125,
        mpaa_rating="PG",
        tagline="The tunnel led her to another world.",
    )
    line_38 = build_batch_jsonl_line(movie_full, model="gemini-3.8-flash")
    assert line_38["request"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "low"}
    assert line_38["request"]["generationConfig"]["maxOutputTokens"] == 4096
    assert line_38["request"]["generationConfig"]["temperature"] == 0.2
    assert "Rating: PG" in line_38["request"]["contents"][0]["parts"][0]["text"]
    assert "Runtime: 125 min" in line_38["request"]["contents"][0]["parts"][0]["text"]

    line_g4 = build_batch_jsonl_line(movie, model="gemini-4-hydrogen")
    assert line_g4["request"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "low"}
    assert line_g4["request"]["generationConfig"]["maxOutputTokens"] == 4096

    ok_line = {
        "key": "19200",
        "response": {
            "usageMetadata": {"promptTokenCount": 700, "candidatesTokenCount": 95, "thoughtsTokenCount": 0},
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "hidden reasoning", "thought": True},
                            {"text": "A shadowy monochrome farce unfolding in fog-drenched alleys. moody, sardonic, surreal."},
                        ]
                    }
                }
            ],
        },
    }
    tid, text, err = parse_batch_response_line(ok_line)
    assert tid == 19200
    assert err is None
    assert text == "A shadowy monochrome farce unfolding in fog-drenched alleys. moody, sardonic, surreal."
    assert extract_usage_from_batch_line(ok_line) == {"prompt": 700, "candidates": 95, "thoughts": 0}

    err_line = {"key": "19200", "error": {"message": "quota exceeded"}}
    tid2, text2, err2 = parse_batch_response_line(err_line)
    assert tid2 == 19200
    assert text2 is None
    assert err2 == "quota exceeded"

    trunc_line = {
        "key": "429",
        "response": {
            "candidates": [
                {
                    "finishReason": "MAX_TOKENS",
                    "content": {"parts": [{"text": "A cynical Italian western epic framing wartime carnage through"}]},
                }
            ]
        },
    }
    tid3, text3, err3 = parse_batch_response_line(trunc_line)
    assert tid3 == 429
    assert text3 is None
    assert err3 == "truncated_max_tokens"


def test_audit_descriptions_flags_cliches_eponyms_punct_and_leaks():
    movies_by_tid = {
        1: SimpleNamespace(tmdb_id=1, title="Shadows and Fog", directors=["Woody Allen"]),
        2: SimpleNamespace(tmdb_id=2, title="Spirited Away", directors=["Hayao Miyazaki"]),
        3: SimpleNamespace(tmdb_id=3, title="Metropolis", directors=["Fritz Lang"]),
    }
    parsed = {
        # Bad: title leak, director surname leak (Miyazaki not in stoplist), cliche, eponym, non-ASCII, Mood:, raw metadata leak, macro-region
        1: "A Kafkaesque Shadows and Fog farce\u2014whimsical like Studio Ghibli under Allen, rated PG-13 over 125 minutes. Mood: bleak.",
        2: "Animated fantasy directed in the spirit of Miyazaki with a masterclass European social realism touch without ending",
        # Clean v3 sample (~60 words, ASCII, no Mood: prefix, no proper nouns; hyphenated Italian-American stays allowed)
        3: (
            "A monumental silent-era science-fiction allegory contrasting towering modernist "
            "architecture with subterranean industrial labor through stark monochrome expressionism "
            "and choreographed Italian-American theater geometry. Pacing builds from hypnotic dread to "
            "operatic upheaval as class resentment ignites across an authoritarian cityscape. "
            "For viewers drawn to visionary early speculative cinema and stylized architectural "
            "spectacle. monumental, expressionist, dystopian, prophetic, operatic."
        ),
    }
    report = audit_descriptions(movies_by_tid, parsed)
    assert report["count"] == 3
    assert report["mood_label_hits"] == [1]
    assert report["non_ascii_punct_hits"] == [1]
    assert any(h["tmdb_id"] == 1 and h["term"] == "whimsical" for h in report["cliche_hits"])
    assert any(h["tmdb_id"] == 2 and h["term"] == "masterclass" for h in report["cliche_hits"])
    assert any(h["tmdb_id"] == 1 and h["term"] == "kafkaesque" for h in report["eponym_hits"])
    assert any(h["tmdb_id"] == 1 and h["term"] == "ghibli" for h in report["eponym_hits"])
    assert any(h["tmdb_id"] == 1 and h["kind"] == "title" for h in report["entity_leak_hits"])
    assert any(h["tmdb_id"] == 2 and h["kind"] == "director_surname" and h["match"] == "Miyazaki" for h in report["entity_leak_hits"])
    assert any(h["tmdb_id"] == 1 and h["kind"] == "mpaa_rating" for h in report["raw_metadata_leak_hits"])
    assert any(h["tmdb_id"] == 1 and h["kind"] == "runtime_minutes" for h in report["raw_metadata_leak_hits"])
    assert any(h["tmdb_id"] == 2 and h["match"].lower() == "european" for h in report["macro_region_hits"])
    assert report["truncated_hits"] == [2]
    # Clean ID 3 should have zero hits anywhere
    assert 3 not in report["mood_label_hits"]
    assert 3 not in report["non_ascii_punct_hits"]
    assert not any(h["tmdb_id"] == 3 for h in report["cliche_hits"])
    assert not any(h["tmdb_id"] == 3 for h in report["eponym_hits"])
    assert not any(h["tmdb_id"] == 3 for h in report["entity_leak_hits"])
    assert not any(h["tmdb_id"] == 3 for h in report["raw_metadata_leak_hits"])
    assert not any(h["tmdb_id"] == 3 for h in report["macro_region_hits"])
    assert 3 not in report["truncated_hits"]
