"""Single source of truth for Groq LLM model IDs, chains, and client creation.

Verify live models via `GET https://api.groq.com/openai/v1/models` before editing.
"""
import os
from typing import Optional
from openai import AsyncOpenAI

# Canonical Gemini enrichment model (Prompt v3.2 + Batch API).
GEMINI_ENRICH_MODEL = "gemini-3.8-flash"

# Reasoning models spend token budget on chain-of-thought and leak <think> unless capped.
REASONING_EFFORT = {
    "qwen/qwen3.8-27b": "none",
    "openai/gpt-oss-120b": "low",
    "openai/gpt-oss-20b": "low",
}

# Enrichment / cluster naming — prose quality first; each model has its own 8k TPM bucket.
ENRICH_CHAIN = [
    "qwen/qwen3.8-27b",
    "openai/gpt-oss-120b",
    "openai/gpt-oss-20b",
]

# Magic Box parsing — speed + determinism first (temperature=0, structured output).
PARSER_CHAIN = [
    "openai/gpt-oss-120b",
    "qwen/qwen3.8-27b",
]


def create_async_llm_client(timeout: float = 30.0) -> Optional[AsyncOpenAI]:
    """Create bounded AsyncOpenAI client (Groq preferred, Gemini fallback)."""
    groq_key = os.getenv("GROQ_API_KEY")
    if groq_key:
        return AsyncOpenAI(
            api_key=groq_key,
            base_url="https://api.groq.com/openai/v1",
            max_retries=0,
            timeout=timeout,
        )
    gemini_key = os.getenv("GEMINI_API_KEY")
    if gemini_key:
        return AsyncOpenAI(
            api_key=gemini_key,
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            max_retries=0,
            timeout=timeout,
        )
    return None
