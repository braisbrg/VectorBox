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


# Singleton instance
_model_instance = None
# El check-then-set de abajo no era atómico: dos peticiones simultáneas contra un
# proceso recién arrancado veían ambas `None` y cargaban el modelo dos veces —
# 5,3 s y ~1,2 GB por copia. Nunca dio un error, sólo memoria y latencia de más.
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
    """Carga el modelo AHORA, para que no lo pague el primer usuario.

    Medido 2026-08-03 contra `/api/search/try` recién reiniciado el backend:
    8,3 s la primera petición frente a 1,55 s las siguientes. Los 6,75 s de
    diferencia son la carga del modelo, y CLAUDE.md obliga a reiniciar el backend
    tras CUALQUIER cambio, así que ese coste se paga en cada despliegue y en cada
    iteración de desarrollo.

    Es bloqueante a propósito: el arranque tarda unos segundos más y a cambio
    "arrancado" significa "puede responder", que es lo que un healthcheck debería
    poder creerse.
    """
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
    """The text a film is embedded from. One recipe for both encoders and for
    scripts/check_integrity.py, which compares stored vectors against it.

    `text_override` (the LLM's cinematic_description) wins; otherwise overview,
    genres and the first 15 keywords. Without the title by default: its tokens
    pull off-theme neighbours (Howl's → The Howling).
    """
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
        """
        Generate embedding from movie metadata.
        If text_override is provided (e.g. from cinematic enricher), use it directly.
        Otherwise combines: overview, genres, keywords (and title if include_title=True).

        Default is `include_title=False` because title tokens cause off-theme
        neighbours (e.g. Howl's → The Howling/Witch films, Faster Faster → Fast X).
        Title-aware callers (e.g. the /movies title search endpoint) must opt in.
        """
        model = get_model()
        combined_text = embedding_text({**movie_data, "text_override": text_override}, include_title)

        if not combined_text:
            raise ValueError("No text available for embedding generation")
        
        # Generate embedding
        embedding = model.encode(combined_text, convert_to_numpy=True)
        
        return embedding
    
    def generate_batch_embeddings(self, movies_data: List[dict], include_title: bool = False) -> List[np.ndarray]:
        """Generate embeddings for multiple movies (more efficient).

        Default `include_title=False` matches `generate_embedding` to avoid the
        title-token leakage that pollutes neighbour search.
        """
        model = get_model()
        # Misma regla que generate_embedding: la cinematic_description manda, si
        # no el lote reescribe con la receta de reserva lo que el enriquecido ya
        # había hecho bien.
        texts = [embedding_text(movie, include_title) or movie.get("title", "Unknown")
                 for movie in movies_data]

        # Batch encoding (much faster)
        embeddings = model.encode(texts, convert_to_numpy=True, show_progress_bar=True)
        
        return embeddings
