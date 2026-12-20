"""Shared name-free reference text (overview + genres + keywords) for embedding quality checks."""
from __future__ import annotations


def build_embedding_reference_text(movie) -> str:
    """Name-free reference text from a Movie's overview + genres + keywords."""
    parts: list[str] = []
    if movie.overview:
        parts.append(movie.overview)
    if movie.genres:
        parts.append("Genres: " + ", ".join(movie.genres))
    if movie.keywords:
        parts.append("Themes: " + ", ".join((movie.keywords or [])[:15]))
    return ". ".join(parts).strip()
