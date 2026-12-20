"""Gemini Batch API enrichment CLI (pure httpx + SQLAlchemy; 50% Batch discount on generateContent)."""
import argparse
import asyncio
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy import func, or_, select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import AsyncSessionLocal
from models.database import Movie
from services.cinematic_enricher import (
    MIN_OVERVIEW_CHARS,
    _movie_enrich_kwargs,
    build_gemini_payload,
    extract_gemini_text,
    gemini_thinking_config as _default_thinking_config,
)

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
DEFAULT_TEST_TMDB_IDS = [19200, 1195027, 856, 370567]
BATCH_RATES_PER_1M: Dict[str, Tuple[float, float]] = {
    "gemini-2.5-flash-lite": (0.05, 0.20),
    "gemini-3.1-flash-lite": (0.125, 0.75),
    "gemini-3.5-flash-lite": (0.15, 1.25),
    "gemini-3.6-flash": (0.375, 1.875),
    "gemini-3.8-flash": (0.375, 1.875),
    "gemini-4-hydrogen": (0.75, 3.75),
}

_NON_ASCII_PUNCT_CHARS = set("\u2010\u2011\u2012\u2013\u2014\u2015\u2018\u2019\u201c\u201d\u2026")
_MOOD_LABEL_RE = re.compile(r"\bmood\s*:", re.IGNORECASE)
_MACRO_REGION_RE = re.compile(r"(?<!-)\b(?:European|Asian|American|British|international)\b|\bLatin American\b", re.IGNORECASE)
_BANNED_CLICHE_PATTERNS = [
    (t, re.compile(rf"\b{re.escape(t)}\b", re.IGNORECASE))
    for t in (
        "masterpiece", "masterclass", "unforgettable", "must-see", "tour de force",
        "groundbreaking", "seamlessly", "whimsical", "quirky", "rollercoaster",
        "compelling journey", "clever dialogue",
    )
]
_BANNED_EPONYM_PATTERNS = [
    (t, re.compile(rf"\b{re.escape(t)}\b", re.IGNORECASE))
    for t in (
        "kafkaesque", "hitchcockian", "lynchian", "felliniesque", "kubrickian",
        "tarantino", "spielbergian", "orwellian", "dickensian", "lovecraftian",
        "tarkovskian", "bergmanesque", "ghibli", "a24", "pixar", "disney",
    )
]
_RAW_METADATA_LEAK_PATTERNS = [
    ("mpaa_rating", re.compile(r"\b(?:PG-13|NC-17|TV-MA|TV-14|TV-PG|rated\s+(?:G|PG|R|PG-13|NC-17))\b", re.IGNORECASE)),
    ("runtime_minutes", re.compile(r"\b\d+\s*(?:min|mins|minutes)\b", re.IGNORECASE)),
]
_DIRECTOR_SURNAME_STOPLIST = {
    "wood", "ford", "stone", "king", "west", "park", "black", "white", "brown", "green",
    "young", "short", "long", "scott", "hall", "hill", "camp", "love", "gray", "hart",
    "cross", "ward", "reed", "lane", "ray", "lee", "chu", "wan", "wise", "rich", "wild",
    "sharp", "bright", "strong", "mann", "berg",
}


def build_generate_content_payload(
    movie: Movie, *, model: str = "gemini-3.5-flash-lite", disable_thinking: bool = True, temperature: float = 0.20
) -> Dict[str, Any]:
    return build_gemini_payload(
        model=model, disable_thinking=disable_thinking, temperature=temperature, **_movie_enrich_kwargs(movie)
    )


def build_batch_jsonl_line(
    movie: Movie, *, model: str = "gemini-3.5-flash-lite", disable_thinking: bool = True, temperature: float = 0.20
) -> Dict[str, Any]:
    return {
        "key": str(movie.tmdb_id),
        "request": build_generate_content_payload(
            movie, model=model, disable_thinking=disable_thinking, temperature=temperature
        ),
    }


def parse_generate_content_response(resp: Dict[str, Any]) -> Optional[str]:
    return extract_gemini_text(resp)[0]


def parse_batch_response_line(line_obj: Dict[str, Any]) -> Tuple[int, Optional[str], Optional[str]]:
    tmdb_id = int(line_obj.get("key"))
    if err := line_obj.get("error"):
        return tmdb_id, None, (err.get("message") if isinstance(err, dict) else str(err)) or "batch_item_error"
    text, finish_reason = extract_gemini_text(line_obj.get("response") or {})
    if finish_reason == "MAX_TOKENS":
        return tmdb_id, None, "truncated_max_tokens"
    return (tmdb_id, text, None) if text else (tmdb_id, None, "empty_or_short_candidate")


def extract_usage_from_batch_line(line_obj: Dict[str, Any]) -> Dict[str, int]:
    usage = (line_obj.get("response") or {}).get("usageMetadata") or {}
    return {
        "prompt": int(usage.get("promptTokenCount") or 0),
        "candidates": int(usage.get("candidatesTokenCount") or 0),
        "thoughts": int(usage.get("thoughtsTokenCount") or 0),
    }


def _estimate_usd(model: str, count: int, avg_in: float, avg_out: float) -> Optional[float]:
    rates = BATCH_RATES_PER_1M.get(model)
    if not rates or not count:
        return None
    return count * ((avg_in / 1e6) * rates[0] + (avg_out / 1e6) * rates[1])


def audit_descriptions(movies_by_tid: Dict[int, Any], parsed: Dict[int, str]) -> Dict[str, Any]:
    """Audit descriptions for word counts, formatting, cliches, eponyms, and entity leaks."""
    word_counts: List[int] = []
    under_45 = over_95 = 0
    mood_label_hits, non_ascii_punct_hits, truncated_hits = [], [], []
    cliche_hits, eponym_hits, entity_leak_hits, raw_metadata_leak_hits, macro_region_hits = [], [], [], [], []

    for tid, desc in parsed.items():
        wc = len(desc.split())
        word_counts.append(wc)
        under_45 += wc < 45
        over_95 += wc > 95
        if not desc.rstrip().endswith((".", "!", "?")):
            truncated_hits.append(tid)
        if _MOOD_LABEL_RE.search(desc):
            mood_label_hits.append(tid)
        if any(ch in _NON_ASCII_PUNCT_CHARS for ch in desc):
            non_ascii_punct_hits.append(tid)
        for term, pat in _BANNED_CLICHE_PATTERNS:
            if pat.search(desc):
                cliche_hits.append({"tmdb_id": tid, "term": term})
        for term, pat in _BANNED_EPONYM_PATTERNS:
            if pat.search(desc):
                eponym_hits.append({"tmdb_id": tid, "term": term})
        for kind, pat in _RAW_METADATA_LEAK_PATTERNS:
            if m_leak := pat.search(desc):
                raw_metadata_leak_hits.append({"tmdb_id": tid, "kind": kind, "match": m_leak.group(0)})
        if m_macro := _MACRO_REGION_RE.search(desc):
            macro_region_hits.append({"tmdb_id": tid, "match": m_macro.group(0)})

        movie = movies_by_tid.get(tid)
        if not movie:
            continue
        title = (getattr(movie, "title", None) or "").strip()
        if len(title) >= 3 and re.search(rf"\b{re.escape(title)}\b", desc, re.IGNORECASE):
            entity_leak_hits.append({"tmdb_id": tid, "kind": "title", "match": title})
        for d in getattr(movie, "directors", None) or []:
            parts = (d or "").strip().split()
            surname = parts[-1].strip(",.") if parts else ""
            if len(surname) >= 4 and surname.lower() not in _DIRECTOR_SURNAME_STOPLIST:
                if re.search(rf"\b{re.escape(surname)}\b", desc, re.IGNORECASE):
                    entity_leak_hits.append({"tmdb_id": tid, "kind": "director_surname", "match": surname})

    return {
        "count": len(parsed),
        "word_count": {
            "min": min(word_counts) if word_counts else 0,
            "median": round(statistics.median(word_counts), 1) if word_counts else 0,
            "max": max(word_counts) if word_counts else 0,
            "under_45": under_45,
            "over_95": over_95,
        },
        "mood_label_hits": mood_label_hits,
        "non_ascii_punct_hits": non_ascii_punct_hits,
        "cliche_hits": cliche_hits,
        "eponym_hits": eponym_hits,
        "entity_leak_hits": entity_leak_hits,
        "raw_metadata_leak_hits": raw_metadata_leak_hits,
        "macro_region_hits": macro_region_hits,
        "truncated_hits": truncated_hits,
    }


def _require_api_key() -> str:
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise SystemExit("GEMINI_API_KEY is not set in the environment.")
    return key


def _parse_ids(raw: str) -> List[int]:
    return [int(x.strip()) for x in raw.split(",") if x.strip()]


async def _fetch_candidate_movies(
    mode: str, weak_threshold: float, limit: int, tmdb_ids: Optional[List[int]] = None, offset: int = 0
) -> List[Movie]:
    usable = func.length(func.trim(func.coalesce(Movie.overview, ""))) >= MIN_OVERVIEW_CHARS
    async with AsyncSessionLocal() as db:
        if tmdb_ids:
            rows = (await db.execute(select(Movie).where(Movie.tmdb_id.in_(tmdb_ids)))).scalars().all()
            by_id = {m.tmdb_id: m for m in rows}
            ordered = [by_id[t] for t in tmdb_ids if t in by_id]
            if limit and len(ordered) < limit:
                extra = (
                    await db.execute(
                        select(Movie)
                        .where(Movie.tmdb_id.notin_(tmdb_ids), Movie.has_enriched_embedding.is_(True), usable)
                        .order_by(Movie.popularity.desc().nullslast(), Movie.tmdb_id.asc())
                        .limit(limit - len(ordered))
                    )
                ).scalars().all()
                ordered.extend(extra)
            return ordered[:limit] if limit else ordered

        q = (
            select(Movie)
            .where(Movie.tmdb_id.is_not(None), usable)
            .order_by(Movie.popularity.desc().nullslast(), Movie.tmdb_id.asc())
        )
        if mode == "weak":
            q = q.where(
                or_(
                    Movie.has_enriched_embedding.is_(False),
                    Movie.embedding_quality_score.is_(None),
                    Movie.embedding_quality_score < weak_threshold,
                )
            )
        if offset > 0:
            q = q.offset(offset)
        if limit > 0:
            q = q.limit(limit)
        return (await db.execute(q)).scalars().all()


async def cmd_test(model: str, tmdb_ids: List[int], limit: int, disable_thinking: bool) -> None:
    key = _require_api_key()
    movies = await _fetch_candidate_movies("all", 0.45, limit, tmdb_ids=tmdb_ids)
    totals = {"prompt": 0, "candidates": 0, "thoughts": 0}
    samples = []

    async with httpx.AsyncClient(timeout=60.0) as client:
        for m in movies:
            payload = build_generate_content_payload(m, model=model, disable_thinking=disable_thinking)
            t0 = time.perf_counter()
            try:
                url = f"{GEMINI_BASE_URL}/v1beta/models/{model}:generateContent"
                headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
                r = await client.post(url, headers=headers, json=payload)
                if r.status_code == 400 and disable_thinking:
                    payload["generationConfig"].pop("thinkingConfig", None)
                    r = await client.post(url, headers=headers, json=payload)
            except httpx.HTTPError as exc:
                samples.append({"tmdb_id": m.tmdb_id, "title": m.title, "elapsed_s": round(time.perf_counter() - t0, 2), "error": f"{type(exc).__name__}: {exc}"})
                continue
            elapsed_s = round(time.perf_counter() - t0, 2)
            if r.status_code != 200:
                samples.append({"tmdb_id": m.tmdb_id, "title": m.title, "elapsed_s": elapsed_s, "error": f"HTTP {r.status_code}: {r.text[:240]}"})
                continue
            data = r.json()
            u = extract_usage_from_batch_line({"response": data})
            for k in totals:
                totals[k] += u[k]
            samples.append({
                "tmdb_id": m.tmdb_id, "title": m.title, "year": m.year, "elapsed_s": elapsed_s,
                "old_model": m.enriched_by_model, "old_description": m.cinematic_description,
                "new_description": parse_generate_content_response(data), "usage": u,
            })

    ok_n = sum(1 for s in samples if s.get("new_description"))
    avg_in = totals["prompt"] / ok_n if ok_n else 0
    avg_out = (totals["candidates"] + totals["thoughts"]) / ok_n if ok_n else 0
    est_21k = _estimate_usd(model, 21681, avg_in, avg_out)
    est_674 = _estimate_usd(model, 674, avg_in, avg_out)
    print(json.dumps({
        "model": model, "ok": ok_n, "total": len(samples),
        "avg_prompt_tokens": round(avg_in, 1),
        "avg_output_tokens_incl_thoughts": round(avg_out, 1),
        "total_thought_tokens": totals["thoughts"],
        "batch_rate_per_1m": BATCH_RATES_PER_1M.get(model),
        "estimated_batch_usd_21681": round(est_21k, 2) if est_21k is not None else None,
        "estimated_batch_usd_674": round(est_674, 3) if est_674 is not None else None,
        "samples": samples,
    }, indent=2, ensure_ascii=False))


async def cmd_submit(
    model: str, mode: str, weak_threshold: float, limit: int, out_dir: Path,
    disable_thinking: bool, tmdb_ids: Optional[List[int]] = None, offset: int = 0,
) -> None:
    key = _require_api_key()
    movies = await _fetch_candidate_movies(mode, weak_threshold, limit, tmdb_ids=tmdb_ids, offset=offset)
    if not movies:
        raise SystemExit("No candidate movies matched the requested filter.")
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / f"batch_{model}_{mode}_off{offset}_{len(movies)}.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as f:
        for m in movies:
            f.write(json.dumps(build_batch_jsonl_line(m, model=model, disable_thinking=disable_thinking), ensure_ascii=False) + "\n")

    raw_bytes = jsonl_path.read_bytes()
    async with httpx.AsyncClient(timeout=120.0) as client:
        start_resp = await client.post(
            f"{GEMINI_BASE_URL}/upload/v1beta/files",
            headers={
                "x-goog-api-key": key, "X-Goog-Upload-Protocol": "resumable",
                "X-Goog-Upload-Command": "start", "X-Goog-Upload-Header-Content-Length": str(len(raw_bytes)),
                "X-Goog-Upload-Header-Content-Type": "application/jsonl", "Content-Type": "application/json",
            },
            json={"file": {"display_name": jsonl_path.name}},
        )
        start_resp.raise_for_status()
        fin_resp = await client.post(
            start_resp.headers["x-goog-upload-url"],
            headers={"Content-Length": str(len(raw_bytes)), "X-Goog-Upload-Offset": "0", "X-Goog-Upload-Command": "upload, finalize"},
            content=raw_bytes,
        )
        fin_resp.raise_for_status()
        file_name = fin_resp.json()["file"]["name"]
        batch_resp = await client.post(
            f"{GEMINI_BASE_URL}/v1beta/models/{model}:batchGenerateContent",
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json={"batch": {"display_name": f"vectorbox-{mode}-off{offset}-{len(movies)}", "input_config": {"file_name": file_name}}},
        )
        if batch_resp.status_code >= 400:
            print(f"Batch API HTTP {batch_resp.status_code}: {batch_resp.text[:600]}", file=sys.stderr)
        batch_resp.raise_for_status()
        print(json.dumps({"jsonl_path": str(jsonl_path), "count": len(movies), "file_name": file_name, "job": batch_resp.json()}, indent=2))


async def cmd_status(job_name: str) -> None:
    key = _require_api_key()
    async with httpx.AsyncClient(timeout=30.0) as client:
        r = await client.get(f"{GEMINI_BASE_URL}/v1beta/{job_name}", headers={"x-goog-api-key": key})
        r.raise_for_status()
        print(json.dumps(r.json(), indent=2, ensure_ascii=False))


async def cmd_apply(job_name: str, model_label: Optional[str], dry_run: bool, out_json: Optional[Path] = None) -> None:
    key = _require_api_key()
    async with httpx.AsyncClient(timeout=180.0) as client:
        meta_resp = await client.get(f"{GEMINI_BASE_URL}/v1beta/{job_name}", headers={"x-goog-api-key": key})
        meta_resp.raise_for_status()
        meta = meta_resp.json()
        meta_inner = meta.get("metadata") or {}
        state = meta_inner.get("state") or meta.get("state")
        if state not in ("JOB_STATE_SUCCEEDED", "BATCH_STATE_SUCCEEDED"):
            raise SystemExit(f"Batch job is not finished successfully yet: state={state}")
        responses_file = (meta.get("response") or {}).get("responsesFile") or (meta_inner.get("output") or {}).get("responsesFile")
        if not responses_file:
            raise SystemExit(f"Missing responsesFile in batch metadata. top_keys={list(meta.keys())} meta_keys={list(meta_inner.keys())}")
        dl = await client.get(f"{GEMINI_BASE_URL}/download/v1beta/{responses_file}:download", params={"alt": "media"}, headers={"x-goog-api-key": key})
        dl.raise_for_status()

    parsed: Dict[int, str] = {}
    usage_by_tid: Dict[int, Dict[str, int]] = {}
    errors: List[Tuple[int, str]] = []
    totals = {"prompt": 0, "candidates": 0, "thoughts": 0}
    for raw_line in dl.text.splitlines():
        if not raw_line.strip():
            continue
        line_obj = json.loads(raw_line)
        tid, desc, err = parse_batch_response_line(line_obj)
        u = extract_usage_from_batch_line(line_obj)
        usage_by_tid[tid] = u
        for k in totals:
            totals[k] += u[k]
        if desc:
            parsed[tid] = desc
        else:
            errors.append((tid, err or "unknown"))

    raw_model = model_label or meta_inner.get("model") or ""
    model_short = raw_model.replace("models/", "")
    ok_n = len(parsed)
    out_total = totals["candidates"] + totals["thoughts"]
    avg_in = totals["prompt"] / ok_n if ok_n else 0
    avg_out = out_total / ok_n if ok_n else 0
    job_usd = _estimate_usd(model_short, ok_n, avg_in, avg_out)
    proj_usd = _estimate_usd(model_short, 21681, avg_in, avg_out)

    # Single DB pass: load rows for audit and optionally apply updates in the same session.
    movies_by_tid: Dict[int, Movie] = {}
    updated_db = 0
    model_tag = model_label or meta_inner.get("model") or "gemini-batch"
    if parsed:
        async with AsyncSessionLocal() as db:
            tids = list(parsed.keys())
            for start in range(0, len(tids), 500):
                rows = (await db.execute(select(Movie).where(Movie.tmdb_id.in_(tids[start : start + 500])))).scalars().all()
                for m in rows:
                    movies_by_tid[m.tmdb_id] = m
                    if not dry_run:
                        m.cinematic_description = parsed[m.tmdb_id]
                        m.enriched_by_model = model_tag
                        m.has_enriched_embedding = True
                        m.embedding_quality_score = None
                        updated_db += 1
                if not dry_run:
                    await db.commit()

    summary = {
        "job": job_name, "model": model_short or raw_model, "parsed_ok": ok_n,
        "errors": len(errors), "error_samples": errors[:5],
        "usage": {**totals, "avg_prompt": round(avg_in, 1), "avg_output_incl_thoughts": round(avg_out, 1)},
        "job_batch_usd": round(job_usd, 5) if job_usd is not None else None,
        "projected_batch_usd_21681": round(proj_usd, 2) if proj_usd is not None else None,
        "audit": audit_descriptions(movies_by_tid, parsed),
        "dry_run": dry_run, "updated_db": updated_db,
    }
    if (dry_run or not parsed) and out_json is not None:
        out_json.parent.mkdir(parents=True, exist_ok=True)
        items = [
            {
                "tmdb_id": tid, "title": m.title if m else None, "year": m.year if m else None,
                "mpaa_rating": m.mpaa_rating if m else None, "old_model": m.enriched_by_model if m else None,
                "old_description": m.cinematic_description if m else None, "new_description": desc,
                "usage": usage_by_tid.get(tid),
            }
            for tid, desc in parsed.items()
            for m in (movies_by_tid.get(tid),)
        ]
        out_json.write_text(json.dumps({"summary": summary, "items": items}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=2, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_test = sub.add_parser("test")
    p_test.add_argument("--model", default="gemini-3.5-flash-lite")
    p_test.add_argument("--tmdb-ids", default=",".join(map(str, DEFAULT_TEST_TMDB_IDS)))
    p_test.add_argument("--limit", type=int, default=10)
    p_test.add_argument("--allow-thinking", action="store_true")

    p_sub = sub.add_parser("submit")
    p_sub.add_argument("--model", default="gemini-3.1-flash-lite")
    p_sub.add_argument("--mode", choices=["all", "weak"], default="all")
    p_sub.add_argument("--weak-threshold", type=float, default=0.45)
    p_sub.add_argument("--limit", type=int, default=0)
    p_sub.add_argument("--offset", type=int, default=0)
    p_sub.add_argument("--tmdb-ids", default="")
    p_sub.add_argument("--out-dir", type=Path, default=Path("/tmp/gemini_batch"))
    p_sub.add_argument("--allow-thinking", action="store_true")

    p_stat = sub.add_parser("status")
    p_stat.add_argument("--job", required=True)

    p_apply = sub.add_parser("apply")
    p_apply.add_argument("--job", required=True)
    p_apply.add_argument("--model", default=None)
    p_apply.add_argument("--dry-run", action="store_true")
    p_apply.add_argument("--out-json", type=Path, default=None)

    args = parser.parse_args()
    if args.cmd == "test":
        asyncio.run(cmd_test(args.model, _parse_ids(args.tmdb_ids), args.limit, disable_thinking=not args.allow_thinking))
    elif args.cmd == "submit":
        asyncio.run(cmd_submit(args.model, args.mode, args.weak_threshold, args.limit, args.out_dir, disable_thinking=not args.allow_thinking, tmdb_ids=_parse_ids(args.tmdb_ids) or None, offset=args.offset))
    elif args.cmd == "status":
        asyncio.run(cmd_status(args.job))
    elif args.cmd == "apply":
        asyncio.run(cmd_apply(args.job, args.model, args.dry_run, out_json=args.out_json))


if __name__ == "__main__":
    main()
