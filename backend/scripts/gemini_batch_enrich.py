"""
Gemini Batch API enrichment CLI (pure httpx + SQLAlchemy, zero extra SDK deps).

Uses Gemini's official `generateContent` / `batchGenerateContent` REST endpoints
(50% Batch discount applies only to `generateContent`, not Interactions API).

Usage:
    # 1. Read-only comparison on diagnostic + sample films (default 10)
    docker compose exec backend python scripts/gemini_batch_enrich.py test --model gemini-3.5-flash-lite

    # 2. Submit Batch API job (weak films or full catalog)
    docker compose exec backend python scripts/gemini_batch_enrich.py submit --model gemini-3.1-flash-lite --mode all

    # 3. Check Batch job status
    docker compose exec backend python scripts/gemini_batch_enrich.py status --job batches/123456

    # 4. Download results and apply to PostgreSQL (followed by reembed_catalog.py)
    docker compose exec backend python scripts/gemini_batch_enrich.py apply --job batches/123456 --model gemini-3.1-flash-lite
"""
import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy import func, or_, select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import AsyncSessionLocal
from models.database import Movie
from services.cinematic_enricher import MIN_OVERVIEW_CHARS, _strip_think, build_cinematic_messages

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com"
DEFAULT_TEST_TMDB_IDS = [19200, 1195027, 856, 370567]  # Shadows and Fog, My Killer Buddy, Roger Rabbit, Sherlock Gnomes

# Published Batch API rates per 1M tokens ($ USD, Dec 2026) — used strictly for estimate display.
BATCH_RATES_PER_1M: Dict[str, Tuple[float, float]] = {
    "gemini-2.5-flash-lite": (0.05, 0.20),
    "gemini-3.1-flash-lite": (0.125, 0.75),
    "gemini-3.5-flash-lite": (0.15, 1.25),
    "gemini-3.6-flash": (0.375, 1.875),
    "gemini-3.8-flash": (0.375, 1.875),
    "gemini-4-hydrogen": (0.75, 3.75),
}


def _default_thinking_config(model: str) -> Optional[Dict[str, Any]]:
    """Return minimal supported thinkingConfig per Gemini model family."""
    m = (model or "").lower()
    if "gemini-2.5" in m:
        return {"thinkingBudget": 0}
    if "gemini-3.8" in m or "gemini-3.7" in m or m.startswith("gemini-4"):
        return {"thinkingLevel": "low"}
    return {"thinkingLevel": "minimal"}


def build_generate_content_payload(
    movie: Movie, *, model: str = "gemini-3.5-flash-lite", disable_thinking: bool = True
) -> Dict[str, Any]:
    """Build a single GenerateContentRequest body sharing cinematic_enricher's v2 prompt."""
    system_content, user_prompt = build_cinematic_messages(
        title=movie.title or "",
        overview=movie.overview or "",
        genres=movie.genres or [],
        keywords=movie.keywords or [],
        directors=movie.directors or [],
        cast=movie.cast or [],
        year=movie.year or 0,
    )
    thinking_cfg = _default_thinking_config(model) if disable_thinking else None
    gen_cfg: Dict[str, Any] = {
        "temperature": 0.35,
        "maxOutputTokens": 1024 if (thinking_cfg or {}).get("thinkingLevel") == "low" else 250,
    }
    if thinking_cfg is not None:
        gen_cfg["thinkingConfig"] = thinking_cfg
    return {
        "system_instruction": {"parts": [{"text": system_content}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": gen_cfg,
    }


def build_batch_jsonl_line(
    movie: Movie, *, model: str = "gemini-3.5-flash-lite", disable_thinking: bool = True
) -> Dict[str, Any]:
    """Wrap GenerateContentRequest into Gemini's JSONL Batch line (`key` + `request`)."""
    return {
        "key": str(movie.tmdb_id),
        "request": build_generate_content_payload(movie, model=model, disable_thinking=disable_thinking),
    }


def parse_generate_content_response(resp: Dict[str, Any]) -> Optional[str]:
    """Extract cleaned prose from a Gemini GenerateContentResponse payload."""
    candidates = resp.get("candidates") or []
    if not candidates:
        return None
    parts = ((candidates[0] or {}).get("content") or {}).get("parts") or []
    chunks = [p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought") and p.get("text")]
    text = _strip_think("".join(chunks))
    return text if len(text) > 20 else None


def parse_batch_response_line(line_obj: Dict[str, Any]) -> Tuple[int, Optional[str], Optional[str]]:
    """Parse one output JSONL line into `(tmdb_id, description_or_None, error_or_None)`."""
    raw_key = line_obj.get("key")
    tmdb_id = int(raw_key)
    err = line_obj.get("error")
    if err:
        msg = err.get("message") if isinstance(err, dict) else str(err)
        return tmdb_id, None, msg or "batch_item_error"
    resp = line_obj.get("response") or {}
    text = parse_generate_content_response(resp)
    if not text:
        return tmdb_id, None, "empty_or_short_candidate"
    return tmdb_id, text, None


def _require_api_key() -> str:
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise SystemExit("GEMINI_API_KEY is not set in the environment.")
    return key


async def _fetch_candidate_movies(mode: str, weak_threshold: float, limit: int, tmdb_ids: Optional[List[int]] = None) -> List[Movie]:
    async with AsyncSessionLocal() as db:
        if tmdb_ids:
            rows = (
                await db.execute(select(Movie).where(Movie.tmdb_id.in_(tmdb_ids)))
            ).scalars().all()
            by_id = {m.tmdb_id: m for m in rows}
            ordered = [by_id[t] for t in tmdb_ids if t in by_id]
            if limit and len(ordered) < limit:
                extra = (
                    await db.execute(
                        select(Movie)
                        .where(
                            Movie.tmdb_id.notin_(tmdb_ids),
                            Movie.has_enriched_embedding.is_(True),
                            func.length(func.trim(func.coalesce(Movie.overview, ""))) >= MIN_OVERVIEW_CHARS,
                        )
                        .order_by(Movie.popularity.desc().nullslast())
                        .limit(limit - len(ordered))
                    )
                ).scalars().all()
                ordered.extend(extra)
            return ordered[:limit] if limit else ordered

        q = (
            select(Movie)
            .where(
                Movie.tmdb_id.is_not(None),
                func.length(func.trim(func.coalesce(Movie.overview, ""))) >= MIN_OVERVIEW_CHARS,
            )
            .order_by(Movie.popularity.desc().nullslast())
        )
        if mode == "weak":
            q = q.where(
                or_(
                    Movie.has_enriched_embedding.is_(False),
                    Movie.embedding_quality_score.is_(None),
                    Movie.embedding_quality_score < weak_threshold,
                )
            )
        if limit and limit > 0:
            q = q.limit(limit)
        return (await db.execute(q)).scalars().all()


async def cmd_test(model: str, tmdb_ids: List[int], limit: int, disable_thinking: bool) -> None:
    key = _require_api_key()
    movies = await _fetch_candidate_movies("all", 0.45, limit, tmdb_ids=tmdb_ids)
    total_prompt_tok = 0
    total_cand_tok = 0
    total_thought_tok = 0
    samples = []

    async with httpx.AsyncClient(timeout=60.0) as client:
        for m in movies:
            payload = build_generate_content_payload(m, model=model, disable_thinking=disable_thinking)
            t0 = time.perf_counter()
            try:
                r = await client.post(
                    f"{GEMINI_BASE_URL}/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                    json=payload,
                )
                if r.status_code == 400 and disable_thinking:
                    # Fallback if this model rejects explicit thinkingConfig
                    payload["generationConfig"].pop("thinkingConfig", None)
                    r = await client.post(
                        f"{GEMINI_BASE_URL}/v1beta/models/{model}:generateContent",
                        headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                        json=payload,
                    )
            except httpx.HTTPError as exc:
                samples.append({
                    "tmdb_id": m.tmdb_id,
                    "title": m.title,
                    "elapsed_s": round(time.perf_counter() - t0, 2),
                    "error": f"{type(exc).__name__}: {exc}",
                })
                continue

            elapsed_s = round(time.perf_counter() - t0, 2)
            if r.status_code != 200:
                samples.append({
                    "tmdb_id": m.tmdb_id,
                    "title": m.title,
                    "elapsed_s": elapsed_s,
                    "error": f"HTTP {r.status_code}: {r.text[:240]}",
                })
                continue

            data = r.json()
            text = parse_generate_content_response(data)
            usage = data.get("usageMetadata") or {}
            pt = int(usage.get("promptTokenCount") or 0)
            ct = int(usage.get("candidatesTokenCount") or 0)
            tt = int(usage.get("thoughtsTokenCount") or 0)
            total_prompt_tok += pt
            total_cand_tok += ct
            total_thought_tok += tt
            samples.append({
                "tmdb_id": m.tmdb_id,
                "title": m.title,
                "year": m.year,
                "elapsed_s": elapsed_s,
                "old_model": m.enriched_by_model,
                "old_description": m.cinematic_description,
                "new_description": text,
                "usage": {"prompt": pt, "candidates": ct, "thoughts": tt},
            })

    ok_n = sum(1 for s in samples if s.get("new_description"))
    avg_in = total_prompt_tok / ok_n if ok_n else 0
    avg_out = (total_cand_tok + total_thought_tok) / ok_n if ok_n else 0
    rates = BATCH_RATES_PER_1M.get(model)
    est_21681 = None
    est_674 = None
    if rates and ok_n:
        in_rate, out_rate = rates
        est_21681 = round(21681 * ((avg_in / 1e6) * in_rate + (avg_out / 1e6) * out_rate), 2)
        est_674 = round(674 * ((avg_in / 1e6) * in_rate + (avg_out / 1e6) * out_rate), 3)

    print(
        json.dumps(
            {
                "model": model,
                "ok": ok_n,
                "total": len(samples),
                "avg_prompt_tokens": round(avg_in, 1),
                "avg_output_tokens_incl_thoughts": round(avg_out, 1),
                "total_thought_tokens": total_thought_tok,
                "batch_rate_per_1m": rates,
                "estimated_batch_usd_21681": est_21681,
                "estimated_batch_usd_674": est_674,
                "samples": samples,
            },
            indent=2,
            ensure_ascii=False,
        )
    )


async def cmd_submit(model: str, mode: str, weak_threshold: float, limit: int, out_dir: Path, disable_thinking: bool) -> None:
    key = _require_api_key()
    movies = await _fetch_candidate_movies(mode, weak_threshold, limit)
    if not movies:
        raise SystemExit("No candidate movies matched the requested filter.")

    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / f"batch_{model}_{mode}_{len(movies)}.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as f:
        for m in movies:
            f.write(
                json.dumps(
                    build_batch_jsonl_line(m, model=model, disable_thinking=disable_thinking),
                    ensure_ascii=False,
                )
                + "\n"
            )

    raw_bytes = jsonl_path.read_bytes()
    num_bytes = len(raw_bytes)
    async with httpx.AsyncClient(timeout=120.0) as client:
        start_resp = await client.post(
            f"{GEMINI_BASE_URL}/upload/v1beta/files",
            headers={
                "x-goog-api-key": key,
                "X-Goog-Upload-Protocol": "resumable",
                "X-Goog-Upload-Command": "start",
                "X-Goog-Upload-Header-Content-Length": str(num_bytes),
                "X-Goog-Upload-Header-Content-Type": "application/jsonl",
                "Content-Type": "application/json",
            },
            json={"file": {"display_name": jsonl_path.name}},
        )
        start_resp.raise_for_status()
        upload_url = start_resp.headers["x-goog-upload-url"]

        fin_resp = await client.post(
            upload_url,
            headers={
                "Content-Length": str(num_bytes),
                "X-Goog-Upload-Offset": "0",
                "X-Goog-Upload-Command": "upload, finalize",
            },
            content=raw_bytes,
        )
        fin_resp.raise_for_status()
        file_name = fin_resp.json()["file"]["name"]

        batch_resp = await client.post(
            f"{GEMINI_BASE_URL}/v1beta/models/{model}:batchGenerateContent",
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json={
                "batch": {
                    "display_name": f"vectorbox-{mode}-{len(movies)}",
                    "input_config": {"file_name": file_name},
                }
            },
        )
        batch_resp.raise_for_status()
        job = batch_resp.json()
        print(json.dumps({"jsonl_path": str(jsonl_path), "count": len(movies), "file_name": file_name, "job": job}, indent=2))


async def cmd_status(job_name: str) -> None:
    key = _require_api_key()
    async with httpx.AsyncClient(timeout=30.0) as client:
        r = await client.get(f"{GEMINI_BASE_URL}/v1beta/{job_name}", headers={"x-goog-api-key": key})
        r.raise_for_status()
        print(json.dumps(r.json(), indent=2, ensure_ascii=False))


async def cmd_apply(job_name: str, model_label: Optional[str], dry_run: bool) -> None:
    key = _require_api_key()
    async with httpx.AsyncClient(timeout=180.0) as client:
        meta_resp = await client.get(f"{GEMINI_BASE_URL}/v1beta/{job_name}", headers={"x-goog-api-key": key})
        meta_resp.raise_for_status()
        meta = meta_resp.json()
        state = (meta.get("metadata") or {}).get("state")
        if state != "JOB_STATE_SUCCEEDED":
            raise SystemExit(f"Batch job is not finished successfully yet: state={state}")
        responses_file = (meta.get("response") or {}).get("responsesFile")
        if not responses_file:
            raise SystemExit("Missing response.responsesFile in batch metadata.")

        dl = await client.get(
            f"{GEMINI_BASE_URL}/download/v1beta/{responses_file}:download",
            params={"alt": "media"},
            headers={"x-goog-api-key": key},
        )
        dl.raise_for_status()

    parsed: Dict[int, str] = {}
    errors: List[Tuple[int, str]] = []
    for raw_line in dl.text.splitlines():
        if not raw_line.strip():
            continue
        tid, desc, err = parse_batch_response_line(json.loads(raw_line))
        if desc:
            parsed[tid] = desc
        else:
            errors.append((tid, err or "unknown"))

    summary = {
        "job": job_name,
        "parsed_ok": len(parsed),
        "errors": len(errors),
        "error_samples": errors[:5],
        "dry_run": dry_run,
        "updated_db": 0,
    }
    if dry_run or not parsed:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return

    model_tag = model_label or (meta.get("metadata") or {}).get("model") or "gemini-batch"
    async with AsyncSessionLocal() as db:
        tids = list(parsed.keys())
        for start in range(0, len(tids), 500):
            chunk = tids[start : start + 500]
            rows = (await db.execute(select(Movie).where(Movie.tmdb_id.in_(chunk)))).scalars().all()
            for m in rows:
                desc = parsed.get(m.tmdb_id)
                if not desc:
                    continue
                m.cinematic_description = desc
                m.enriched_by_model = model_tag
                m.has_enriched_embedding = True
                m.embedding_quality_score = None
                summary["updated_db"] += 1
            await db.commit()

    print(json.dumps(summary, indent=2, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_test = sub.add_parser("test", help="Run synchronous generateContent test on <=10 films (read-only)")
    p_test.add_argument("--model", default="gemini-3.5-flash-lite")
    p_test.add_argument("--tmdb-ids", default=",".join(map(str, DEFAULT_TEST_TMDB_IDS)))
    p_test.add_argument("--limit", type=int, default=10)
    p_test.add_argument("--allow-thinking", action="store_true")

    p_sub = sub.add_parser("submit", help="Create JSONL, upload to Files API, and submit Batch job")
    p_sub.add_argument("--model", default="gemini-3.1-flash-lite")
    p_sub.add_argument("--mode", choices=["all", "weak"], default="all")
    p_sub.add_argument("--weak-threshold", type=float, default=0.45)
    p_sub.add_argument("--limit", type=int, default=0)
    p_sub.add_argument("--out-dir", type=Path, default=Path("/tmp/gemini_batch"))
    p_sub.add_argument("--allow-thinking", action="store_true")

    p_stat = sub.add_parser("status", help="Inspect Batch job status")
    p_stat.add_argument("--job", required=True)

    p_apply = sub.add_parser("apply", help="Download succeeded Batch results and update PG descriptions")
    p_apply.add_argument("--job", required=True)
    p_apply.add_argument("--model", default=None)
    p_apply.add_argument("--dry-run", action="store_true")

    args = parser.parse_args()
    if args.cmd == "test":
        ids = [int(x.strip()) for x in args.tmdb_ids.split(",") if x.strip()]
        asyncio.run(cmd_test(args.model, ids, args.limit, disable_thinking=not args.allow_thinking))
    elif args.cmd == "submit":
        asyncio.run(cmd_submit(args.model, args.mode, args.weak_threshold, args.limit, args.out_dir, disable_thinking=not args.allow_thinking))
    elif args.cmd == "status":
        asyncio.run(cmd_status(args.job))
    elif args.cmd == "apply":
        asyncio.run(cmd_apply(args.job, args.model, args.dry_run))


if __name__ == "__main__":
    main()
