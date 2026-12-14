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
from typing import List

from services.llm_models import ENRICH_CHAIN, REASONING_EFFORT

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
        return ["gemini-2.5-flash"]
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
) -> tuple[str, str | None]:
    """
    Use Groq to generate a rich cinematic description for embedding.
    Falls back to the legacy concatenation if Groq fails.

    Returns: (description, model_id) — model_id is None when fallback is used.

    Rate limit strategy:
    - Per-minute 429 (RPM/TPM): wait the indicated time, retry SAME model
    - Per-day 429 (RPD/TPD): fall back to NEXT model in chain
    """
    fallback = _build_legacy_text(title, overview, genres, keywords)

    if groq_client is None:
        return fallback, None

    # No real source text → the model hallucinates a plausible description from
    # the title/genre alone. Observed live: an overview-less TMDB stub ("Wolf
    # Totem", tmdb 417613) got a fabricated "nature-infused animation"
    # description that scored 0.81 to Nausicaä. Refuse: return the legacy
    # fallback with model_id=None so the caller never stamps
    # has_enriched_embedding — the film stays out of gated recommendations.
    # ponytail: <20 chars = effectively empty; raise the floor if real
    # terse-overview films start getting skipped.
    if len((overview or "").strip()) < MIN_OVERVIEW_CHARS:
        return fallback, None

    genres_str = ", ".join(genres) if genres else "Unknown"
    keywords_str = ", ".join(keywords[:10]) if keywords else "None"
    directors_str = ", ".join(directors) if directors else "Unknown"
    cast_str = ", ".join(cast[:3]) if cast else "Unknown"
    decade = f"{(year // 10) * 10}s" if year else "unspecified era"

    # Prompt recipe "v2" (2026-06). This text is the embedding recipe — every
    # caller (new ingest, RSS, re-enrich, maintenance) MUST use this exact
    # prompt so the catalogue stays in one vector space. Design rules, learned
    # the hard way from the title-token-leakage incident:
    #   - NO proper nouns of ANY kind in the output. Not the film's title /
    #     director / actor / character, and crucially not OTHER films, directors,
    #     studios, or franchises (the old prompt literally said "fans of Kubrick,
    #     A24 films" — those identity tokens create false similarity between
    #     unrelated films, exactly like the title leak did).
    #   - Comparables expressed ONLY as movements / subgenres / descriptive
    #     categories ("magic realism", "Korean revenge thriller").
    #   - No awards / "critically acclaimed" language: quality lives in VBS, not
    #     in the thematic embedding, and "award-winning" glues unrelated films.
    #   - Plain decade, not editorialised era tags ("Reagan-era", "post-9/11"),
    #     which inject shared political tokens across unrelated genres.
    system_content = (
        "You are a cinematic analyst writing concise, evocative descriptions for "
        "film-recommendation embeddings. Output plain prose only — no markdown, "
        "lists, or headers. Avoid clichés ('masterpiece', 'unforgettable', "
        "'must-see', 'tour de force'). Always respond in English regardless of "
        "the film's original language.\n\n"
        "STRICT NAME-BAN (critical for embedding quality): write NO proper noun "
        "that identifies a specific entity — not this film's title, not any "
        "director, actor, or character name, and NOT the names of OTHER films, "
        "directors, studios, or franchises (never write things like 'A24', "
        "'Kubrick', 'Studio Ghibli', 'Tarantino-esque', 'like The Matrix'). "
        "Describe authorial style and comparable cinema ONLY as movements, "
        "subgenres, or descriptive categories (e.g. 'magic realism', 'Korean "
        "revenge thriller', 'slow-burn folk horror'). Do not copy character or "
        "place names out of the plot synopsis. Identity tokens leak between "
        "unrelated films and corrupt similarity search.\n\n"
        "FACTUAL GROUNDING: Stick strictly to factual tone and visual style supported "
        "by the synopsis, decade, genres, and reliable film knowledge — never invent "
        "visual attributes (such as bright saturated colors for a black-and-white film) "
        "or inflate weak films with promotional hype."
    )
    prompt = (
        f"Film (title for your reference only — DO NOT write it): {title}\n"
        f"Decade: {decade}\n"
        f"Genres: {genres_str}\n"
        f"Themes/Keywords: {keywords_str}\n"
        f"Director(s) (context only — DO NOT name): {directors_str}\n"
        f"Lead cast (context only — DO NOT name): {cast_str}\n"
        f"Plot synopsis (for understanding — do NOT copy names from it): "
        f"{overview or 'No plot available.'}\n\n"
        "Style examples (these illustrate tone; note they contain NO names):\n\n"
        "Example A — a 1940s dark-fantasy war fable:\n"
        "A dreamlike anti-fascist fable that weaves brutal wartime violence with "
        "baroque dark fantasy through painterly amber-and-blue cinematography. "
        "Pacing alternates between tense military encounters and contemplative "
        "supernatural reverie. For viewers drawn to magic realism, gothic "
        "fairy-tale horror, and historical allegory. Mood: haunting, melancholic, "
        "mythic, brutal, transcendent.\n\n"
        "Example B — a 1990s mob epic:\n"
        "A propulsive epic tracking three decades of organized-crime life through "
        "an amoral first-person voiceover. Frenetic editing, needle-drop "
        "soundtrack, and restless camerawork give it a documentary-meets-rock-"
        "opera energy. Pacing escalates from nostalgic to paranoid as excess and "
        "betrayal unravel a brotherhood. For viewers drawn to non-romanticised "
        "ensemble crime cinema and kinetic realism. Mood: kinetic, decadent, "
        "paranoid, cynical, propulsive.\n\n"
        "Now write the description for the film above. Maximum 80 words. Cover "
        "tone, themes, visual/aural style, pacing, and the kind of viewer it "
        "appeals to (as categories, never named fans), in flowing prose. End "
        "with 3-5 single-word mood keywords. Absolutely no proper nouns."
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
        )
        return results

    system_content = (
        "You are a cinematic analyst writing concise English descriptions for "
        "film-recommendation embeddings. Return ONLY a valid JSON object mapping "
        'each film\'s numeric id string (e.g. "123") to a plain-prose description '
        "(<=80 words, no markdown, no clichés, ending with 'Mood: w1, w2, w3, w4, w5.').\n\n"
        "STRICT NAME-BAN: write NO proper noun of any kind — no title, director, actor, "
        "character, place, studio, franchise, or other film. Describe style ONLY via "
        "movements, subgenres, or categories (e.g. 'magic realism', 'slow-burn folk horror')."
    )

    blocks = []
    for m in eligible:
        yr = m.get("year") or 0
        decade = f"{(yr // 10) * 10}s" if yr else "unspecified era"
        blocks.append(
            f"ID: {m['tmdb_id']}\n"
            f"Title (DO NOT write): {m.get('title') or ''}\n"
            f"Decade: {decade} | Genres: {', '.join(m.get('genres') or []) or 'Unknown'}\n"
            f"Keywords: {', '.join((m.get('keywords') or [])[:10]) or 'None'}\n"
            f"Director (DO NOT write): {', '.join(m.get('directors') or []) or 'Unknown'} | "
            f"Cast (DO NOT write): {', '.join((m.get('cast') or [])[:3]) or 'Unknown'}\n"
            f"Synopsis (do NOT copy names): {m.get('overview') or ''}"
        )

    prompt = (
        "Style reference (no proper nouns):\n"
        "A dreamlike anti-fascist fable that weaves brutal wartime violence with baroque "
        "dark fantasy through painterly amber-and-blue cinematography. Pacing alternates "
        "between tense encounters and contemplative reverie. For viewers drawn to magic "
        "realism and historical allegory. Mood: haunting, melancholic, mythic, brutal, transcendent.\n\n"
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
        )
    return results
