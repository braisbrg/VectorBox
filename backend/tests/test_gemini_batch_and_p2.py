"""Hermetic tests for P2 text normalization and Gemini Batch API enrichment helpers."""
from types import SimpleNamespace

from scripts.gemini_batch_enrich import (
    build_batch_jsonl_line,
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
    )
    assert "STRICT NAME-BAN" in sys_msg
    assert "FACTUAL GROUNDING" in sys_msg
    assert "black-and-white" in sys_msg
    assert "Decade: 1990s" in user_msg
    assert "Comedy, Mystery" in user_msg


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
    line = build_batch_jsonl_line(movie)
    assert line["key"] == "19200"
    req = line["request"]
    assert "parts" in req["system_instruction"]
    assert req["contents"][0]["role"] == "user"
    assert req["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}

    ok_line = {
        "key": "19200",
        "response": {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "hidden reasoning", "thought": True},
                            {"text": "A shadowy monochrome farce unfolding in fog-drenched alleys. moody, sardonic, surreal."},
                        ]
                    }
                }
            ]
        },
    }
    tid, text, err = parse_batch_response_line(ok_line)
    assert tid == 19200
    assert err is None
    assert text == "A shadowy monochrome farce unfolding in fog-drenched alleys. moody, sardonic, surreal."

    err_line = {"key": "19200", "error": {"message": "quota exceeded"}}
    tid2, text2, err2 = parse_batch_response_line(err_line)
    assert tid2 == 19200
    assert text2 is None
    assert err2 == "quota exceeded"
