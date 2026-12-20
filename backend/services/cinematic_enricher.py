"""Cinematic Enricher — LLM-powered tone/theme/style descriptions for embeddings."""
import asyncio
import json
import logging
import os
import re
from typing import Any

import httpx

from services.llm_models import ENRICH_CHAIN, GEMINI_ENRICH_MODEL, REASONING_EFFORT

logger = logging.getLogger(__name__)

# Shared floor with enrich_vectors.py & gemini_batch_enrich.py (refuses stubs before LLM call).
MIN_OVERVIEW_CHARS = 20
_REASONING_EFFORT = REASONING_EFFORT
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.MULTILINE)
_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"


def _strip_think(text: str) -> str:
    """Remove any closed or dangling <think>...</think> block."""
    text = _THINK_RE.sub("", text)
    low = text.lower()
    if "<think>" in low:
        text = text[: low.rfind("<think>")]
    return text.strip()


def _get_model_chain() -> list[str]:
    if os.getenv("GROQ_API_KEY"):
        return list(ENRICH_CHAIN)
    if os.getenv("GEMINI_API_KEY"):
        return [GEMINI_ENRICH_MODEL]
    return []


class DailyLimitExhausted(Exception):
    """Raised when a forced model's daily token/request limit is exhausted."""


def _build_legacy_text(title: str, overview: str, genres: list[str], keywords: list[str]) -> str:
    parts = [p for p in (title, overview) if p]
    if genres:
        parts.append(f"Genres: {', '.join(genres)}")
    if keywords:
        parts.append(f"Themes: {', '.join(keywords[:15])}")
    return ". ".join(parts) if parts else title or "Unknown"


def _parse_retry_after(error_message: str) -> float | None:
    """Extract wait seconds from Groq 429 text ('Please try again in 1m26.4s')."""
    if m := re.search(r"try again in (\d+(?:\.\d+)?)m(\d+(?:\.\d+)?)s", error_message):
        return float(m.group(1)) * 60 + float(m.group(2))
    if m := re.search(r"try again in (\d+(?:\.\d+)?)s", error_message):
        return float(m.group(1))
    if m := re.search(r"try again in (\d+(?:\.\d+)?)m", error_message):
        return float(m.group(1)) * 60
    return None


def _is_daily_limit(error_message: str) -> bool:
    low = error_message.lower()
    return "per day" in low or "(rpd)" in low or "(tpd)" in low


def _movie_enrich_kwargs(movie: Any) -> dict[str, Any]:
    """Extract standard enrichment kwargs from a Movie ORM row or dict."""
    if isinstance(movie, dict):
        get = movie.get
    else:
        get = lambda k, d=None: getattr(movie, k, d)
    return {
        "title": get("title") or "",
        "overview": get("overview") or "",
        "genres": get("genres") or [],
        "keywords": get("keywords") or [],
        "directors": get("directors") or [],
        "cast": get("cast") or [],
        "year": get("year") or 0,
        "original_language": get("original_language"),
        "countries": get("countries") or get("omdb_countries"),
        "runtime": get("runtime"),
        "mpaa_rating": get("mpaa_rating"),
        "tagline": get("tagline"),
        "overview_alt": get("overview_alt") or get("overview_es"),
    }


def _select_models(force_model: str | None, model_chain_override: list[str] | None) -> list[str]:
    if force_model:
        return [force_model]
    if model_chain_override is not None:
        return model_chain_override
    return _get_model_chain()


_SYSTEM_CONTENT = (
    "You are a cinematic analyst writing concise, evocative descriptions for "
    "film-recommendation embeddings. Always respond in English regardless of "
    "the film's original language.\n\n"
    "FORMAT & ASCII: Output plain prose only - no markdown, lists, headers, or "
    "'Mood:' label. Use strict ASCII punctuation only ('-', '''', '\"' - never "
    "curly quotes, em-dashes, ellipses characters, or non-breaking hyphens). "
    "Write 65-85 words of flowing prose ending with 3-5 lowercase single-word "
    "mood descriptors, comma-separated, ending with a period (no 'Mood:' prefix). "
    "Never write numeric runtimes, release years, or MPAA ratings (such as "
    "'PG-13', 'R', 'G') in the output.\n\n"
    "STRICT NAME-BAN (critical for embedding quality): Write NO proper noun "
    "identifying a specific entity - not this film's title, not any director, "
    "actor, writer, character, studio, distributor, or franchise name (never "
    "write 'A24', 'Studio Ghibli', 'Pixar', 'Disney'), NOT the names of OTHER "
    "films, and NO eponymous creator adjectives ('Kafkaesque', 'Hitchcockian', "
    "'Lynchian', 'Felliniesque', 'Kubrickian', 'Tarantino-esque', 'Spielbergian', "
    "'Orwellian', 'Dickensian', 'Lovecraftian', 'Tarkovskian', 'Bergmanesque'). "
    "Describe style strictly via movements, techniques, and subgenres (e.g. "
    "'German expressionist chiaroscuro', 'bureaucratic absurdity', 'slow-burn "
    "folk horror'). Mention a specific national cinema movement or tradition (e.g. "
    "'German expressionism', 'Japanese hand-drawn animation', 'Italian western', 'Korean "
    "social thriller', 'French New Wave', 'Nordic noir') ONLY when it genuinely "
    "defines aesthetic style - NEVER use broad continental or generic national "
    "buckets (such as 'European', 'Asian', 'American', 'British', 'Latin American', "
    "'international'), and never copy plot place names.\n\n"
    "ANTI-CLICHE & HONEST REGISTER: Avoid empty hype and lazy cliches "
    "('masterpiece', 'masterclass', 'unforgettable', 'must-see', 'tour de force', "
    "'groundbreaking', 'seamlessly', 'whimsical' unless truly fairy-tale/surreal, "
    "'quirky', 'rollercoaster', 'compelling journey', 'clever dialogue', lazy "
    "'vibrant'). Use rating, runtime, genres, and synopsis to calibrate audience "
    "and craft honestly - describe lightweight kids' animation, broad teen "
    "comedy, or campy genre fare plainly without inflating into arthouse hype.\n\n"
    "FACTUAL GROUNDING: Stick strictly to tone, pacing, themes, and visual/aural "
    "craft supported by the metadata and reliable film knowledge. Explicitly "
    "mention black-and-white / monochrome or silent-era craft ONLY when certain; "
    "never invent color palettes (such as bright saturated colors for a "
    "black-and-white film) or visual details for obscure/recent releases. For "
    "documentaries, clearly identify non-fiction documentary form and its "
    "filmmaking approach."
)

_STYLE_EXAMPLES = (
    "\n\nStyle examples (plain ASCII, no names or eponyms, no 'Mood:' prefix):\n\n"
    "Example A - a 1940s dark-fantasy war fable:\n"
    "A dreamlike anti-fascist fable weaving brutal wartime violence with baroque "
    "dark fantasy through painterly amber-and-blue cinematography and eerie "
    "practical creature craft. Pacing alternates between tense military encounters "
    "and contemplative supernatural reverie as innocence confronts authoritarian "
    "cruelty. For viewers drawn to magic realism, gothic fairy-tale horror, and "
    "historical allegory. haunting, melancholic, mythic, brutal, transcendent.\n\n"
    "Example B - a 1990s mob epic:\n"
    "A propulsive crime epic tracking three decades of underworld ascent and "
    "collapse through an amoral first-person voiceover. Frenetic editing, "
    "wall-to-wall needle-drop music, and restless tracking shots create a jagged, "
    "high-adrenaline momentum. Pacing shifts from seductive camaraderie to cold "
    "paranoia as excess and betrayal erode loyalty. For viewers drawn to "
    "unromanticized ensemble crime cinema and kinetic realism. kinetic, decadent, "
    "paranoid, cynical, propulsive.\n\n"
    "Example C - a 2010s family animated comedy:\n"
    "A breezy CGI family comedy-mystery built around slapstick pratfalls, rapid "
    "pun-heavy banter, and bright toy-scale action set pieces. Pacing stays brisk "
    "and accessible for younger viewers, keeping stakes playful and resolving in "
    "tidy comedic teamwork without heavy emotional weight. For families seeking "
    "lighthearted animated detective capers and cheerful weekend diversion. "
    "playful, frantic, cheerful, lighthearted, accessible.\n\n"
    "Now write the description for the film above in 65-85 words of flowing "
    "plain-ASCII English prose. Cover tone, themes, visual/aural craft, pacing, "
    "and viewer appeal as categories, ending with 3-5 lowercase single-word mood "
    "keywords (no 'Mood:' label). Zero proper nouns or eponymous adjectives."
)


def build_cinematic_messages(
    title: str,
    overview: str,
    genres: list[str],
    keywords: list[str],
    directors: list[str],
    cast: list[str],
    year: int,
    *,
    original_language: str | None = None,
    countries: list[str] | None = None,
    runtime: int | None = None,
    mpaa_rating: str | None = None,
    tagline: str | None = None,
    overview_alt: str | None = None,
) -> tuple[str, str]:
    """Build the canonical (system_content, user_prompt) pair (Prompt v3.2)."""
    decade = f"{(year // 10) * 10}s" if year else "unspecified era"
    origin_parts = []
    if countries:
        origin_parts.append(", ".join(c for c in countries[:3] if c))
    if original_language:
        origin_parts.append(f"language: {original_language}")
    origin_str = " | ".join(p for p in origin_parts if p)

    meta_lines = [
        f"Film (title for your reference only - DO NOT write it): {title}",
        f"Decade: {decade}",
    ]
    if runtime and runtime > 0:
        meta_lines.append(f"Runtime: {runtime} min")
    if mpaa_rating and str(mpaa_rating).strip():
        meta_lines.append(f"Rating: {str(mpaa_rating).strip()}")
    if origin_str:
        meta_lines.append(f"Origin/Language: {origin_str}")
    meta_lines.extend([
        f"Genres: {', '.join(genres) if genres else 'Unknown'}",
        f"Themes/Keywords: {', '.join(keywords[:10]) if keywords else 'None'}",
        f"Director(s) (context only - DO NOT name): {', '.join(directors) if directors else 'Unknown'}",
        f"Lead cast (context only - DO NOT name): {', '.join(cast[:3]) if cast else 'Unknown'}",
    ])
    if tagline and str(tagline).strip():
        meta_lines.append(f"Tagline (tonal context only - DO NOT quote or copy names): {str(tagline).strip()}")
    meta_lines.append(
        f"Plot synopsis (for understanding - do NOT copy names from it): {overview or 'No plot available.'}"
    )
    en_clean, alt_clean = (overview or "").strip(), (overview_alt or "").strip()
    if alt_clean and len(en_clean) < 150 and len(alt_clean) > len(en_clean) + 40:
        meta_lines.append(
            "Additional synopsis context (Spanish - translate concepts only, output strictly in English, do NOT copy names): "
            + alt_clean
        )
    return _SYSTEM_CONTENT, "\n".join(meta_lines) + _STYLE_EXAMPLES


def gemini_thinking_config(model: str) -> dict[str, Any]:
    """Return minimal supported thinkingConfig per Gemini model family."""
    m = (model or "").lower()
    if "gemini-2.5" in m:
        return {"thinkingBudget": 0}
    if "gemini-3.8" in m or "gemini-3.7" in m or m.startswith("gemini-4"):
        return {"thinkingLevel": "low"}
    return {"thinkingLevel": "minimal"}


def build_gemini_payload(
    *,
    model: str,
    disable_thinking: bool = True,
    temperature: float = 0.20,
    **meta: Any,
) -> dict[str, Any]:
    """Build a Gemini GenerateContentRequest body sharing Prompt v3.2."""
    system_content, prompt = build_cinematic_messages(**meta)
    thinking_cfg = gemini_thinking_config(model) if disable_thinking else None
    gen_cfg: dict[str, Any] = {
        "temperature": temperature,
        "maxOutputTokens": 4096 if (thinking_cfg or {}).get("thinkingLevel") == "low" else 250,
    }
    if thinking_cfg is not None:
        gen_cfg["thinkingConfig"] = thinking_cfg
    return {
        "system_instruction": {"parts": [{"text": system_content}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": gen_cfg,
    }


def extract_gemini_text(data: dict[str, Any]) -> tuple[str | None, str | None]:
    """Return `(cleaned_text, finish_reason)` from a Gemini response dict."""
    candidates = data.get("candidates") or []
    if not candidates:
        return None, None
    cand0 = candidates[0] or {}
    finish = cand0.get("finishReason")
    parts = (cand0.get("content") or {}).get("parts") or []
    chunks = [p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought") and p.get("text")]
    desc = _strip_think("".join(chunks))
    return (desc if len(desc) > 20 else None), finish


async def generate_cinematic_description_gemini(
    *,
    model: str = GEMINI_ENRICH_MODEL,
    temperature: float = 0.20,
    **meta: Any,
) -> tuple[str | None, str | None]:
    """Generate a single Prompt v3.2 description via Gemini REST `:generateContent`."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None, None
    payload = build_gemini_payload(model=model, temperature=temperature, **meta)
    title = meta.get("title", "")
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{_GEMINI_BASE_URL}/v1beta/models/{model}:generateContent",
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=payload,
            )
            if resp.status_code != 200:
                logger.warning("Gemini (%s) HTTP %s for '%s': %s", model, resp.status_code, title, resp.text[:200])
                return None, None
            data = resp.json()
    except Exception as exc:
        logger.warning("Gemini (%s) request failed for '%s': %s", model, title, exc)
        return None, None

    desc, finish = extract_gemini_text(data)
    if finish == "MAX_TOKENS":
        logger.warning("Gemini (%s) truncated MAX_TOKENS for '%s'", model, title)
        return None, None
    return (desc, model) if desc else (None, None)


async def _call_groq_with_retry(
    groq_client,
    model_id: str,
    messages: list[dict[str, str]],
    *,
    max_tokens: int,
    force_model: str | None,
    label: str,
) -> str | None:
    """Invoke a Groq model with single minute-rate-limit retry; raises DailyLimitExhausted if forced."""
    effort = _REASONING_EFFORT.get(model_id)
    extra_body = {"reasoning_effort": effort} if effort else None
    for attempt in range(2):
        try:
            resp = await groq_client.chat.completions.create(
                model=model_id,
                messages=messages,
                temperature=0.4,
                max_tokens=max_tokens,
                extra_body=extra_body,
            )
            return _strip_think(resp.choices[0].message.content or "")
        except Exception as e:
            err = str(e)
            if "429" not in err:
                logger.warning("Groq (%s) failed for %s: %s", model_id, label, e)
                return None
            if _is_daily_limit(err):
                if force_model:
                    raise DailyLimitExhausted(f"Daily limit reached for forced model: {force_model}")
                logger.info("Groq (%s) daily limit reached, trying next model", model_id)
                return None
            wait_secs = _parse_retry_after(err)
            if attempt == 0 and wait_secs and wait_secs < 120:
                logger.info("Groq (%s) minute limit hit, waiting %.0fs...", model_id, wait_secs)
                await asyncio.sleep(wait_secs + 1)
                continue
            logger.warning("Groq (%s) rate limited for %s, trying next model", model_id, label)
            return None
    return None


async def generate_cinematic_description(
    title: str,
    overview: str,
    genres: list[str],
    keywords: list[str],
    directors: list[str],
    cast: list[str],
    year: int,
    groq_client,
    force_model: str = None,
    model_chain_override: list[str] | None = None,
    *,
    original_language: str | None = None,
    countries: list[str] | None = None,
    runtime: int | None = None,
    mpaa_rating: str | None = None,
    tagline: str | None = None,
    overview_alt: str | None = None,
    prefer_gemini: bool = False,
) -> tuple[str, str | None]:
    """Generate a cinematic description (Gemini preferred when enabled, Groq chain fallback, else legacy)."""
    fallback = _build_legacy_text(title, overview, genres, keywords)
    if len((overview or "").strip()) < MIN_OVERVIEW_CHARS:
        return fallback, None

    meta = dict(
        title=title, overview=overview, genres=genres, keywords=keywords,
        directors=directors, cast=cast, year=year, original_language=original_language,
        countries=countries, runtime=runtime, mpaa_rating=mpaa_rating,
        tagline=tagline, overview_alt=overview_alt,
    )
    force_is_gemini = bool(force_model and force_model.startswith("gemini-"))
    wants_gemini = bool(os.getenv("GEMINI_API_KEY", "").strip()) and (
        force_is_gemini
        or (
            prefer_gemini
            and force_model is None
            and (model_chain_override is None or any(m.startswith("gemini-") for m in model_chain_override))
        )
    )
    if wants_gemini:
        gemini_model = force_model if force_is_gemini else GEMINI_ENRICH_MODEL
        g_desc, g_model = await generate_cinematic_description_gemini(model=gemini_model, **meta)
        if g_desc and g_model:
            return g_desc, g_model

    if groq_client is None:
        return fallback, None

    system_content, prompt = build_cinematic_messages(**meta)
    messages = [{"role": "system", "content": system_content}, {"role": "user", "content": prompt}]
    for model_id in _select_models(force_model, model_chain_override):
        description = await _call_groq_with_retry(
            groq_client, model_id, messages, max_tokens=1000, force_model=force_model, label=repr(title)
        )
        if description and len(description) > 20:
            return description, model_id

    logger.warning("All Groq models exhausted for '%s', using legacy fallback", title)
    return fallback, None


async def generate_cinematic_description_for_movie(
    movie: Any,
    groq_client,
    *,
    force_model: str = None,
    model_chain_override: list[str] | None = None,
    prefer_gemini: bool = False,
) -> tuple[str, str | None]:
    """Convenience wrapper extracting metadata fields from a Movie ORM object or dict."""
    return await generate_cinematic_description(
        **_movie_enrich_kwargs(movie),
        groq_client=groq_client,
        force_model=force_model,
        model_chain_override=model_chain_override,
        prefer_gemini=prefer_gemini,
    )


async def generate_cinematic_descriptions_batch(
    movies_meta: list[dict],
    groq_client,
    *,
    force_model: str = None,
    model_chain_override: list[str] | None = None,
) -> dict[int, tuple[str, str | None]]:
    """Generate cinematic descriptions for 5-10 films in one LLM call, falling back per film."""
    results: dict[int, tuple[str, str | None]] = {}
    eligible: list[dict] = []
    for item in movies_meta:
        tid = int(item["tmdb_id"])
        overview = item.get("overview") or ""
        if groq_client is None or len(overview.strip()) < MIN_OVERVIEW_CHARS:
            results[tid] = (_build_legacy_text(item.get("title") or "", overview, item.get("genres") or [], item.get("keywords") or []), None)
        else:
            eligible.append(item)

    if not eligible:
        return results
    if len(eligible) == 1:
        m = eligible[0]
        results[int(m["tmdb_id"])] = await generate_cinematic_description_for_movie(
            m, groq_client, force_model=force_model, model_chain_override=model_chain_override
        )
        return results

    system_content = (
        "You are a cinematic analyst writing concise plain-ASCII English descriptions for "
        "film-recommendation embeddings. Return ONLY a valid JSON object mapping "
        'each film\'s numeric id string (e.g. "123") to plain prose '
        "(65-85 words, no markdown, no cliches like 'masterpiece'/'masterclass'/'whimsical', "
        "no numeric runtimes/years/MPAA ratings, ending with 3-5 lowercase single-word mood "
        "keywords and NO 'Mood:' label).\n\n"
        "STRICT NAME-BAN: write NO proper noun of any kind - no title, director, actor, "
        "character, place, studio, franchise, or other film, NO eponymous adjectives "
        "('Kafkaesque', 'Hitchcockian', 'Lynchian'), and NO macro-region labels "
        "('European', 'Asian', 'American', 'British', 'Latin American'). Describe style ONLY "
        "via movements, techniques, and subgenres."
    )
    blocks = []
    for m in eligible:
        yr = m.get("year") or 0
        decade = f"{(yr // 10) * 10}s" if yr else "unspecified era"
        extras = [f"{lbl}: {m[k]}{suf}" for lbl, k, suf in (
            ("Runtime", "runtime", " min"), ("Rating", "mpaa_rating", ""), ("Language", "original_language", "")
        ) if m.get(k)]
        blocks.append(
            f"ID: {m['tmdb_id']}\n"
            f"Title (DO NOT write): {m.get('title') or ''}\n"
            f"Decade: {decade}" + (f" | {' | '.join(extras)}" if extras else "") + "\n"
            f"Genres: {', '.join(m.get('genres') or []) or 'Unknown'}\n"
            f"Keywords: {', '.join((m.get('keywords') or [])[:10]) or 'None'}\n"
            f"Director (DO NOT write): {', '.join(m.get('directors') or []) or 'Unknown'} | "
            f"Cast (DO NOT write): {', '.join((m.get('cast') or [])[:3]) or 'Unknown'}\n"
            f"Synopsis (do NOT copy names): {m.get('overview') or ''}"
        )
    prompt = (
        "Style reference (plain ASCII, no proper nouns or 'Mood:' prefix):\n"
        "A dreamlike anti-fascist fable weaving brutal wartime violence with baroque "
        "dark fantasy through painterly amber-and-blue cinematography. Pacing alternates "
        "between tense encounters and contemplative reverie. For viewers drawn to magic "
        "realism and historical allegory. haunting, melancholic, mythic, brutal, transcendent.\n\n"
        f"Write descriptions for these {len(eligible)} films and return ONLY JSON "
        '{"<id>": "<description>"}:\n\n' + "\n---\n".join(blocks)
    )
    messages = [{"role": "system", "content": system_content}, {"role": "user", "content": prompt}]
    max_tokens = min(2800, 320 * len(eligible))

    parsed_map: dict[str, str] = {}
    used_model: str | None = None
    for model_id in _select_models(force_model, model_chain_override):
        raw_out = await _call_groq_with_retry(
            groq_client, model_id, messages, max_tokens=max_tokens, force_model=force_model, label="batch"
        )
        if not raw_out:
            continue
        try:
            data = json.loads(_JSON_FENCE_RE.sub("", raw_out).strip())
            if isinstance(data, dict):
                parsed_map, used_model = data, model_id
                break
        except Exception as e:
            logger.warning("Batch enrich JSON parse failed on %s: %s", model_id, e)

    for m in eligible:
        tid = int(m["tmdb_id"])
        candidate = parsed_map.get(str(tid)) or parsed_map.get(tid)  # type: ignore[arg-type]
        cleaned = _strip_think(candidate) if isinstance(candidate, str) else ""
        if used_model and len(cleaned) > 20:
            results[tid] = (cleaned, used_model)
        else:
            results[tid] = await generate_cinematic_description_for_movie(
                m, groq_client, force_model=force_model, model_chain_override=model_chain_override
            )
    return results
