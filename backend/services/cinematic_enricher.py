"""
Cinematic Enricher — LLM-powered rich descriptions for embedding generation.
Uses Groq (AsyncOpenAI-compatible) to produce tone/theme/style descriptions
that replace the shallow title+genre concatenation for vector similarity.
"""
import asyncio
import json
import logging
import os
import re
from typing import Any, List

import httpx

from services.llm_models import ENRICH_CHAIN, GEMINI_ENRICH_MODEL, REASONING_EFFORT

logger = logging.getLogger(__name__)

# Minimum usable source text. Below this the model invents a plausible description
# from the title alone (see the guard in generate_cinematic_description), so the film
# is refused instead of enriched. `enrich_vectors.py` filters its candidate query on
# this same constant — import it, never re-type the number: when the two drift, the
# script feeds the enricher films it will always refuse and reports the resulting
# fallbacks as "chain quota exhausted".
MIN_OVERVIEW_CHARS = 20


# Re-exported for clustering_service (cluster-naming shares this chain). Model
# IDs + reasoning-effort live in services/llm_models.py — the single source of
# truth. See _get_model_chain below.
_REASONING_EFFORT = REASONING_EFFORT

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def _strip_think(text: str) -> str:
    """Remove any leaked <think>…</think> chain-of-thought (closed or dangling)
    so it never contaminates a cinematic_description fed to the embedder."""
    text = _THINK_RE.sub("", text)
    low = text.lower()
    if "<think>" in low:
        text = text[: low.rfind("<think>")]
    return text.strip()


def _get_model_chain() -> list[str]:
    """Return the enrichment model chain based on available API keys.

    Chain (IDs + rationale) lives in services/llm_models.ENRICH_CHAIN — the
    single source of truth, verified live against /v1/models. Falls back to
    Gemini when there's no Groq key.
    """
    if os.getenv("GROQ_API_KEY"):
        return list(ENRICH_CHAIN)
    if os.getenv("GEMINI_API_KEY"):
        return [GEMINI_ENRICH_MODEL]
    return []


class DailyLimitExhausted(Exception):
    """Raised when the forced model's daily token/request limit is exhausted."""
    pass


def _build_legacy_text(
    title: str,
    overview: str,
    genres: list[str],
    keywords: list[str],
) -> str:
    """Legacy fallback: same concatenation used before LLM enrichment."""
    parts: list[str] = []
    if title:
        parts.append(title)
    if overview:
        parts.append(overview)
    if genres:
        parts.append(f"Genres: {', '.join(genres)}")
    if keywords:
        parts.append(f"Themes: {', '.join(keywords[:15])}")
    return ". ".join(parts) if parts else title or "Unknown"


def _parse_retry_after(error_message: str) -> float | None:
    """
    Extract wait time from Groq 429 error message.
    Returns seconds to wait, or None if not parsable.
    Example: 'Please try again in 1m26.4s' → 86.4
    """
    match = re.search(r"try again in (\d+(?:\.\d+)?)m(\d+(?:\.\d+)?)s", error_message)
    if match:
        return float(match.group(1)) * 60 + float(match.group(2))
    match = re.search(r"try again in (\d+(?:\.\d+)?)s", error_message)
    if match:
        return float(match.group(1))
    match = re.search(r"try again in (\d+(?:\.\d+)?)m", error_message)
    if match:
        return float(match.group(1)) * 60
    return None


def _is_daily_limit(error_message: str) -> bool:
    """Check if 429 error is a per-day limit (RPD/TPD) vs per-minute (RPM/TPM)."""
    return "per day" in error_message.lower() or "(rpd)" in error_message.lower() or "(tpd)" in error_message.lower()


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
    """Build the canonical (system_content, user_prompt) pair (Prompt v3.2) for cinematic enrichment."""
    genres_str = ", ".join(genres) if genres else "Unknown"
    keywords_str = ", ".join(keywords[:10]) if keywords else "None"
    directors_str = ", ".join(directors) if directors else "Unknown"
    cast_str = ", ".join(cast[:3]) if cast else "Unknown"
    decade = f"{(year // 10) * 10}s" if year else "unspecified era"

    origin_parts: list[str] = []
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
        f"Genres: {genres_str}",
        f"Themes/Keywords: {keywords_str}",
        f"Director(s) (context only - DO NOT name): {directors_str}",
        f"Lead cast (context only - DO NOT name): {cast_str}",
    ])
    if tagline and str(tagline).strip():
        meta_lines.append(f"Tagline (tonal context only - DO NOT quote or copy names): {str(tagline).strip()}")
    meta_lines.append(
        f"Plot synopsis (for understanding - do NOT copy names from it): {overview or 'No plot available.'}"
    )
    en_clean = (overview or "").strip()
    alt_clean = (overview_alt or "").strip()
    if alt_clean and len(en_clean) < 150 and len(alt_clean) > len(en_clean) + 40:
        meta_lines.append(
            "Additional synopsis context (Spanish - translate concepts only, output strictly in English, do NOT copy names): "
            + alt_clean
        )

    system_content = (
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
    prompt = (
        "\n".join(meta_lines)
        + "\n\n"
        "Style examples (plain ASCII, no names or eponyms, no 'Mood:' prefix):\n\n"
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
    return system_content, prompt


_GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"


def _gemini_thinking_config(model: str) -> dict[str, Any]:
    """Return minimal supported thinkingConfig per Gemini model family."""
    m = (model or "").lower()
    if "gemini-2.5" in m:
        return {"thinkingBudget": 0}
    if "gemini-3.8" in m or "gemini-3.7" in m or m.startswith("gemini-4"):
        return {"thinkingLevel": "low"}
    return {"thinkingLevel": "minimal"}


async def generate_cinematic_description_gemini(
    *,
    title: str,
    overview: str,
    genres: list[str],
    keywords: list[str],
    directors: list[str],
    cast: list[str],
    year: int,
    model: str = GEMINI_ENRICH_MODEL,
    original_language: str | None = None,
    countries: list[str] | None = None,
    runtime: int | None = None,
    mpaa_rating: str | None = None,
    tagline: str | None = None,
    overview_alt: str | None = None,
    temperature: float = 0.20,
) -> tuple[str | None, str | None]:
    """Generate a single Prompt v3.2 description via Gemini REST `:generateContent`."""
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None, None

    system_content, prompt = build_cinematic_messages(
        title=title,
        overview=overview,
        genres=genres,
        keywords=keywords,
        directors=directors,
        cast=cast,
        year=year,
        original_language=original_language,
        countries=countries,
        runtime=runtime,
        mpaa_rating=mpaa_rating,
        tagline=tagline,
        overview_alt=overview_alt,
    )
    thinking_cfg = _gemini_thinking_config(model)
    gen_cfg: dict[str, Any] = {
        "temperature": temperature,
        "maxOutputTokens": 4096 if thinking_cfg.get("thinkingLevel") == "low" else 250,
        "thinkingConfig": thinking_cfg,
    }
    payload = {
        "system_instruction": {"parts": [{"text": system_content}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": gen_cfg,
    }
    try:
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{_GEMINI_BASE_URL}/v1beta/models/{model}:generateContent",
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=payload,
            )
            if resp.status_code == 429:
                logger.warning("Gemini (%s) rate limited for '%s': %s", model, title, resp.text[:200])
                return None, None
            if resp.status_code != 200:
                logger.warning("Gemini (%s) HTTP %s for '%s': %s", model, resp.status_code, title, resp.text[:200])
                return None, None
            data = resp.json()
    except Exception as exc:
        logger.warning("Gemini (%s) request failed for '%s': %s", model, title, exc)
        return None, None

    candidates = data.get("candidates") or []
    if not candidates:
        return None, None
    cand0 = candidates[0] or {}
    if cand0.get("finishReason") == "MAX_TOKENS":
        logger.warning("Gemini (%s) truncated MAX_TOKENS for '%s'", model, title)
        return None, None
    parts = (cand0.get("content") or {}).get("parts") or []
    chunks = [p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought") and p.get("text")]
    desc = _strip_think("".join(chunks))
    return (desc, model) if len(desc) > 20 else (None, None)


async def generate_cinematic_description(
    title: str,
    overview: str,
    genres: list[str],
    keywords: list[str],
    directors: list[str],
    cast: list[str],
    year: int,
    groq_client,  # AsyncOpenAI pointing to Groq — receive as parameter, never instantiate here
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
    """
    Use Gemini (Prompt v3.2, when prefer_gemini=True) or Groq to generate a rich
    cinematic description for embedding. Falls back cleanly across providers and
    finally to legacy concatenation.
    """
    fallback = _build_legacy_text(title, overview, genres, keywords)

    # No real source text → refuse before any LLM API call (prevents hallucination).
    if len((overview or "").strip()) < MIN_OVERVIEW_CHARS:
        return fallback, None

    gemini_model = force_model if (force_model and force_model.startswith("gemini-")) else GEMINI_ENRICH_MODEL
    wants_gemini = bool(os.getenv("GEMINI_API_KEY", "").strip()) and (
        (force_model and force_model.startswith("gemini-"))
        or (
            prefer_gemini
            and force_model is None
            and (model_chain_override is None or any(m.startswith("gemini-") for m in model_chain_override))
        )
    )
    if wants_gemini:
        g_desc, g_model = await generate_cinematic_description_gemini(
            title=title,
            overview=overview,
            genres=genres,
            keywords=keywords,
            directors=directors,
            cast=cast,
            year=year,
            model=gemini_model,
            original_language=original_language,
            countries=countries,
            runtime=runtime,
            mpaa_rating=mpaa_rating,
            tagline=tagline,
            overview_alt=overview_alt,
        )
        if g_desc and g_model:
            return g_desc, g_model
        if force_model and force_model.startswith("gemini-"):
            if groq_client is None:
                return fallback, None
        elif groq_client is None:
            return fallback, None

    if groq_client is None:
        return fallback, None

    system_content, prompt = build_cinematic_messages(
        title=title,
        overview=overview,
        genres=genres,
        keywords=keywords,
        directors=directors,
        cast=cast,
        year=year,
        original_language=original_language,
        countries=countries,
        runtime=runtime,
        mpaa_rating=mpaa_rating,
        tagline=tagline,
        overview_alt=overview_alt,
    )

    if force_model:
        models = [force_model]
    elif model_chain_override is not None:
        models = model_chain_override
    else:
        models = _get_model_chain()
    messages = [
        {"role": "system", "content": system_content},
        {"role": "user", "content": prompt},
    ]

    for model_id in models:
        effort = _REASONING_EFFORT.get(model_id)
        extra_body = {"reasoning_effort": effort} if effort else None
        try:
            response = await groq_client.chat.completions.create(
                model=model_id,
                messages=messages,
                temperature=0.4,
                max_tokens=1000,
                extra_body=extra_body,
            )
            description = _strip_think(response.choices[0].message.content or "")
            if description and len(description) > 20:
                return description, model_id
            logger.warning(f"Groq ({model_id}) returned empty/short description for '{title}', trying next model")
        except Exception as e:
            error_str = str(e)

            # 429 rate limit — distinguish per-minute vs per-day
            if "429" in error_str:
                if _is_daily_limit(error_str):
                    if force_model:
                        raise DailyLimitExhausted(f"Daily limit reached for forced model: {force_model}")
                    # Daily limit exhausted → fall back to next model
                    logger.info(f"Groq ({model_id}) daily limit reached, falling back to next model")
                    continue
                else:
                    # Per-minute limit → wait and retry SAME model
                    wait_secs = _parse_retry_after(error_str)
                    if wait_secs and wait_secs < 120:
                        logger.info(f"Groq ({model_id}) minute rate limit hit, waiting {wait_secs:.0f}s...")
                        await asyncio.sleep(wait_secs + 1)  # +1s safety margin
                        # Retry same model
                        try:
                            response = await groq_client.chat.completions.create(
                                model=model_id,
                                messages=messages,
                                temperature=0.4,
                                max_tokens=1000,
                                extra_body=extra_body,
                            )
                            description = _strip_think(response.choices[0].message.content or "")
                            if description and len(description) > 20:
                                return description, model_id
                        except Exception as retry_err:
                            logger.warning(f"Groq ({model_id}) retry after wait also failed: {retry_err}")
                    else:
                        logger.warning(f"Groq ({model_id}) rate limited, could not parse wait time, trying next model")
            else:
                logger.warning(f"Groq ({model_id}) failed for '{title}': {e}")

    logger.warning(f"All Groq models exhausted for '{title}', using legacy fallback")
    return fallback, None


_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.MULTILINE)


async def generate_cinematic_descriptions_batch(
    movies_meta: list[dict],
    groq_client,
    *,
    force_model: str = None,
    model_chain_override: list[str] | None = None,
) -> dict[int, tuple[str, str | None]]:
    """Generate cinematic descriptions for 5-10 films in a single LLM call.

    Shares the v2 style/name-ban prompt once across the batch to slash TPM usage,
    validates each JSON entry (> 20 chars), and falls back per-film via
    `generate_cinematic_description` for any missing or short entries.
    """
    results: dict[int, tuple[str, str | None]] = {}
    eligible: list[dict] = []
    for item in movies_meta:
        tid = int(item["tmdb_id"])
        overview = item.get("overview") or ""
        fallback = _build_legacy_text(
            item.get("title") or "",
            overview,
            item.get("genres") or [],
            item.get("keywords") or [],
        )
        if groq_client is None or len(overview.strip()) < MIN_OVERVIEW_CHARS:
            results[tid] = (fallback, None)
        else:
            eligible.append(item)

    if not eligible:
        return results

    if len(eligible) == 1:
        m = eligible[0]
        results[int(m["tmdb_id"])] = await generate_cinematic_description(
            title=m.get("title") or "",
            overview=m.get("overview") or "",
            genres=m.get("genres") or [],
            keywords=m.get("keywords") or [],
            directors=m.get("directors") or [],
            cast=m.get("cast") or [],
            year=m.get("year") or 0,
            groq_client=groq_client,
            force_model=force_model,
            model_chain_override=model_chain_override,
            original_language=m.get("original_language"),
            countries=m.get("countries") or m.get("omdb_countries"),
            runtime=m.get("runtime"),
            mpaa_rating=m.get("mpaa_rating"),
            tagline=m.get("tagline"),
            overview_alt=m.get("overview_es"),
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
        extras = []
        if m.get("runtime"):
            extras.append(f"Runtime: {m['runtime']} min")
        if m.get("mpaa_rating"):
            extras.append(f"Rating: {m['mpaa_rating']}")
        if m.get("original_language"):
            extras.append(f"Language: {m['original_language']}")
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

    models = (
        [force_model]
        if force_model
        else (model_chain_override if model_chain_override is not None else _get_model_chain())
    )
    messages = [
        {"role": "system", "content": system_content},
        {"role": "user", "content": prompt},
    ]
    max_tokens = min(2800, 320 * len(eligible))

    parsed_map: dict[str, str] = {}
    used_model: str | None = None
    for model_id in models:
        effort = _REASONING_EFFORT.get(model_id)
        extra_body = {"reasoning_effort": effort} if effort else None

        async def _call():
            return await groq_client.chat.completions.create(
                model=model_id,
                messages=messages,
                temperature=0.4,
                max_tokens=max_tokens,
                extra_body=extra_body,
            )

        for attempt in range(2):
            try:
                resp = await _call()
                raw = _JSON_FENCE_RE.sub("", _strip_think(resp.choices[0].message.content or "")).strip()
                data = json.loads(raw)
                if isinstance(data, dict):
                    parsed_map = data
                    used_model = model_id
                    break
            except Exception as e:
                err = str(e)
                if "429" in err:
                    if _is_daily_limit(err):
                        if force_model:
                            raise DailyLimitExhausted(f"Daily limit reached for forced model: {force_model}")
                        break
                    wait_secs = _parse_retry_after(err)
                    if attempt == 0 and wait_secs and wait_secs < 120:
                        await asyncio.sleep(wait_secs + 1)
                        continue
                    break
                logger.warning("Batch enrich failed on %s: %s", model_id, e)
                break
        if used_model:
            break

    missing_or_short: list[dict] = []
    for m in eligible:
        tid = int(m["tmdb_id"])
        candidate = parsed_map.get(str(tid)) or parsed_map.get(tid)  # type: ignore[arg-type]
        cleaned = _strip_think(candidate) if isinstance(candidate, str) else ""
        if used_model and len(cleaned) > 20:
            results[tid] = (cleaned, used_model)
        else:
            missing_or_short.append(m)

    for m in missing_or_short:
        tid = int(m["tmdb_id"])
        results[tid] = await generate_cinematic_description(
            title=m.get("title") or "",
            overview=m.get("overview") or "",
            genres=m.get("genres") or [],
            keywords=m.get("keywords") or [],
            directors=m.get("directors") or [],
            cast=m.get("cast") or [],
            year=m.get("year") or 0,
            groq_client=groq_client,
            force_model=force_model,
            model_chain_override=model_chain_override,
            original_language=m.get("original_language"),
            countries=m.get("countries") or m.get("omdb_countries"),
            runtime=m.get("runtime"),
            mpaa_rating=m.get("mpaa_rating"),
            tagline=m.get("tagline"),
            overview_alt=m.get("overview_es"),
        )
    return results
