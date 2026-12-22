"""
Embedding generation service using Sentence Transformers
"""
from sentence_transformers import SentenceTransformer
from typing import List
import logging
import re
import threading

import numpy as np

logger = logging.getLogger(__name__)


_model_instance = None
# Guard concurrent cold-start loads so the 1.2GB model is instantiated once.
_model_lock = threading.Lock()


def get_model():
    """Lazy load the model only once"""
    global _model_instance
    if _model_instance is None:
        with _model_lock:
            if _model_instance is None:
                logger.info(f"Loading AI Model into Memory (Singleton): {EmbeddingService.MODEL_NAME}")
                _model_instance = SentenceTransformer(EmbeddingService.MODEL_NAME)
                logger.info("Model loaded successfully")
    return _model_instance


def warmup() -> None:
    """Eagerly load the embedding model at startup to avoid first-request latency."""
    get_model()

_DASH_RE = re.compile(r"[\u2010\u2011\u2012\u2013\u2014\u2212]")
_SQUOTE_RE = re.compile(r"[\u2018\u2019]")
_DQUOTE_RE = re.compile(r"[\u201c\u201d]")
_MOOD_LABEL_RE = re.compile(r"\bMood:\s*", re.IGNORECASE)


def normalize_embedding_text(text: str) -> str:
    """Normalize punctuation and strip the literal `Mood:` label without dropping keywords."""
    if not text:
        return ""
    t = _DASH_RE.sub("-", text)
    t = _SQUOTE_RE.sub("'", t)
    t = _DQUOTE_RE.sub('"', t)
    t = _MOOD_LABEL_RE.sub("", t)
    return " ".join(t.split()).strip()


def embedding_text(movie: dict, include_title: bool = False) -> str:
    """Canonical text fed to the encoder (`text_override` wins; title omitted by default)."""
    if movie.get("text_override"):
        return normalize_embedding_text(movie["text_override"])
    parts: List[str] = []
    if include_title and movie.get("title"):
        parts.append(movie["title"])
    if movie.get("overview"):
        parts.append(movie["overview"])
    genres = movie.get("genres")
    if isinstance(genres, list) and genres:
        parts.append(f"Genres: {', '.join(genres)}")
    keywords = movie.get("keywords")
    if isinstance(keywords, list) and keywords:
        parts.append(f"Themes: {', '.join(keywords[:15])}")
    return normalize_embedding_text(". ".join(parts))


class EmbeddingService:
    """Generate embeddings for movie metadata"""
    
    MODEL_NAME = "google/embeddinggemma-300m"  # 768 dimensions
    
    def __init__(self):
        # Model is now loaded lazily via get_model()
        pass
    
    def generate_embedding(self, movie_data: dict, include_title: bool = False, text_override: str = None) -> np.ndarray:
        """Encode one movie (`include_title=False` avoids title-token neighbour pollution)."""
        model = get_model()
        combined_text = embedding_text({**movie_data, "text_override": text_override}, include_title)

        if not combined_text:
            raise ValueError("No text available for embedding generation")
        
        # Generate embedding
        embedding = model.encode(combined_text, convert_to_numpy=True)
        
        return embedding
    
    def generate_batch_embeddings(self, movies_data: List[dict], include_title: bool = False) -> List[np.ndarray]:
        """Batch-encode movies using the same recipe as `generate_embedding`."""
        model = get_model()
        texts = [embedding_text(movie, include_title) or movie.get("title", "Unknown") for movie in movies_data]
        return model.encode(texts, convert_to_numpy=True, show_progress_bar=True)
