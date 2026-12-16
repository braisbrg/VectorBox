"""
SQLAlchemy database models with security considerations
"""
from sqlalchemy import Column, Integer, BigInteger, String, Float, DateTime, Date, ForeignKey, Text, Boolean, Index
from sqlalchemy.orm import relationship
from sqlalchemy.dialects.postgresql import ARRAY, UUID, JSONB
from datetime import datetime, timezone
import uuid

from config import Base


class User(Base):
    """User profiles"""
    __tablename__ = "users"
    
    id = Column(Integer, primary_key=True, index=True)
    uuid = Column(UUID(as_uuid=True), default=uuid.uuid4, unique=True, nullable=False)
    username = Column(String(50), unique=True, index=True, nullable=False)
    email = Column(String(255), unique=True, index=True)  # For future auth
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    country_code = Column(String(2), default="ES")  # ISO 3166-1 alpha-2
    
    letterboxd_username = Column(String(50), nullable=True, index=True)  # Linked Letterboxd profile

    # Clerk auth (dual-auth transitional — legacy cookie still works while clerk_user_id is NULL)
    clerk_user_id = Column(String(255), unique=True, nullable=True, index=True)
    is_anonymous = Column(Boolean, nullable=False, server_default="false")

    # Descubrimiento: si los cortometrajes (<= SHORT_FILM_MAX_RUNTIME) entran en
    # el feed. Por defecto NO — un corto de 6 minutos compitiendo con un largo en
    # la misma fila no es una recomendación comparable, y el Q los puntúa igual de
    # alto (Paperman 93.4, Piper 94.9). Las superficies que el usuario elige
    # (watchlist, historial, búsqueda por título) los sirven igualmente.
    include_shorts = Column(Boolean, nullable=False, server_default="false")
    min_vbs = Column(Integer, nullable=True)  # NULL = adaptive floor min(62, max(45, median(loved_vbs)))

    # Onboarding (carousel cold-start flow)
    tag_preferences = Column(JSONB, nullable=True)  # {"avoided": [...]}
    onboarding_completed = Column(Boolean, nullable=False, server_default="false")
    onboarding_ratings_count = Column(Integer, nullable=False, server_default="0")

    # Activity tracking (anonymous user cleanup)
    last_active_at = Column(DateTime(timezone=True), nullable=True, default=lambda: datetime.now(timezone.utc))

    # Relationships
    ratings = relationship("UserRating", back_populates="user", cascade="all, delete-orphan")
    clusters = relationship("UserCluster", back_populates="user", cascade="all, delete-orphan")
    streaming_providers = relationship("StreamingProvider", back_populates="user", cascade="all, delete-orphan")


class ApiBudget(Base):
    """OMDb API budget tracking for enrichment scheduler"""
    __tablename__ = "api_budget"
    
    id = Column(Integer, primary_key=True)
    date = Column(Date, unique=True, nullable=False)
    omdb_calls_used = Column(Integer, default=0, server_default="0")
    omdb_calls_limit = Column(Integer, default=1000, server_default="1000")


class Movie(Base):
    """Movie metadata cache from TMDB"""
    __tablename__ = "movies"
    
    id = Column(Integer, primary_key=True, index=True)
    tmdb_id = Column(Integer, unique=True, nullable=False, index=True)
    title = Column(String(500), nullable=False)
    original_title = Column(String(500))
    year = Column(Integer, index=True)
    runtime = Column(Integer)  # minutes
    genres = Column(ARRAY(String))  # Array of genre names
    overview = Column(Text)
    poster_path = Column(String(255))
    backdrop_path = Column(String(255))
    vote_average = Column(Float)
    vote_count = Column(Integer)  # New: For popularity filtering
    popularity = Column(Float)
    original_language = Column(String(10))  # New: For language filtering
    keywords = Column(ARRAY(String))  # New: For vibe filtering
    letterboxd_uri = Column(String(500))  # From CSV
    directors = Column(ARRAY(String))  # Signal B: Auteur Expert
    cast = Column(ARRAY(String))  # Top 8 Cast Members
    production_companies = Column(ARRAY(String), nullable=True)  # TMDB studios (A24, Ghibli, Pixar...)
    writers = Column(ARRAY(String), nullable=True)               # Screenplay / Writer / Story (top 5)
    composers = Column(ARRAY(String), nullable=True)             # Original Music Composer / Music (top 3)
    cinematographers = Column(ARRAY(String), nullable=True)      # Director of Photography (top 3)
    budget = Column(BigInteger, nullable=True)
    revenue = Column(BigInteger, nullable=True)
    videos = Column(JSONB, nullable=True)                        # Curated YouTube trailers/teasers (top 3)
    
    # Phase 12: VectorBox Score & i18n
    imdb_id = Column(String(20), unique=True)
    imdb_rating = Column(Float)
    metacritic_rating = Column(Integer)
    vectorbox_score = Column(Float)
    title_es = Column(String(500))
    overview_es = Column(Text)
    collection_id = Column(Integer, index=True)  # New: For Franchise Bias fix
    release_dates = Column(JSONB)  # Localized release dates map
    imdb_vote_count = Column(Integer, nullable=True)
    letterboxd_rating = Column(Float, nullable=True)          # 0.0-5.0 native scale from MDBList
    letterboxd_vote_count = Column(Integer, nullable=True)
    mdblist_synced_at = Column(DateTime(timezone=True), nullable=True)
    has_enriched_embedding = Column(Boolean, default=False, server_default="false")  # LLM-enriched vector
    enriched_by_model = Column(String, nullable=True)  # Stores the Groq model ID used to generate the cinematic embedding description
    cinematic_description = Column(Text, nullable=True)  # LLM-generated cinematic description used for embedding
    embedding_quality_score = Column(Float, nullable=True)  # Cosine sim of stored Qdrant vector vs embeddinggemma name-free reference (0-1). NULL = unchecked.
    # Mood: percentil 0-100 del catálogo. NULL = sin calcular, nunca 50.
    # Proyecciones del vector de Qdrant — ver services/mood_axes.py.
    mood_gravedad = Column(Float, nullable=True)
    mood_humanidad = Column(Float, nullable=True)

    # Release tracking
    release_date_us = Column(Date, nullable=True)
    release_date_es = Column(Date, nullable=True)
    release_date_ww = Column(Date, nullable=True)
    is_upcoming = Column(Boolean, nullable=False, server_default="false")

    # Extended metadata (added 2026-05-15 — see migration o3p4q5r6s7t8)
    mpaa_rating = Column(String(10), nullable=True)            # OMDb Rated (G/PG/PG-13/R/NC-17/NR/TV-14)
    awards_text = Column(Text, nullable=True)                  # OMDb Awards raw string
    oscar_wins = Column(Integer, nullable=False, server_default="0")
    omdb_countries = Column(ARRAY(String), nullable=True)      # OMDb Country split (e.g. ["USA", "UK"])
    omdb_languages = Column(ARRAY(String), nullable=True)      # OMDb Language split (e.g. ["English", "Spanish"])
    # DATA-1: `collection_id` is declared once above (line ~85, with index=True).
    # The duplicate definition that used to sit here silently shadowed it and
    # dropped the index attr from the model. The DB already has the physical
    # index (ix_movies_collection_id), so no migration is needed — this just
    # realigns the ORM with the live schema.
    collection_name = Column(String(200), nullable=True)
    is_adult = Column(Boolean, nullable=False, server_default="false")
    # Soft-delete flag for non-films (UFC/AEW events, wrestling PPVs, multi-hour
    # cartoon vaults, etc.). Honoured by movie_quality_gate() so they never appear
    # in recommendations — but NOT consulted by watchlist / history / direct
    # lookup paths, so user-chosen entries remain visible.
    is_excluded = Column(Boolean, nullable=False, server_default="false")
    tagline = Column(Text, nullable=True)                      # TMDB tagline
    # DATA-1: `backdrop_path` is already declared above (line ~67). The duplicate
    # that used to sit here silently shadowed it (no behavioural change, but
    # confusing) — removed.

    # Metadata freshness
    last_metadata_refresh = Column(DateTime, nullable=True)
    last_enriched = Column(DateTime, nullable=True)

    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))
    
    # Relationships
    ratings = relationship("UserRating", back_populates="movie")
    
    # Indexes for common queries
    __table_args__ = (
        Index('idx_movie_year_genre', 'year', 'genres'),
        Index('idx_movie_tmdb', 'tmdb_id'),
    )


class UserRating(Base):
    """User ratings from Letterboxd"""
    __tablename__ = "user_ratings"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    movie_id = Column(Integer, ForeignKey("movies.id", ondelete="CASCADE"), nullable=False)
    rating = Column(Float)  # 0.5 to 5.0 stars
    is_watchlist = Column(Boolean, default=False)
    is_liked = Column(Boolean, default=False)
    is_watched = Column(Boolean, default=False)
    is_rejected = Column(Boolean, default=False, server_default="false")  # "Not Interested" rejection
    # Posición en la watchlist de Letterboxd (1 = lo primero de la página 1). La
    # estampa el scrape; NULL = fila que ningún scrape ha visto (import por ZIP).
    # `created_at` NO sirve para esto: es la fecha en que escribimos la fila.
    watchlist_rank = Column(Integer)
    watched_date = Column(DateTime)
    watch_count = Column(Integer, default=1, server_default="1")
    source = Column(String(20), nullable=False, default="letterboxd", server_default="letterboxd")  # 'letterboxd' | 'app'
    review = Column(Text)  # Optional review text
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    
    # Relationships
    user = relationship("User", back_populates="ratings")
    movie = relationship("Movie", back_populates="ratings")
    
    # Unique constraint: one rating per user per movie
    __table_args__ = (
        Index('idx_user_movie', 'user_id', 'movie_id', unique=True),
    )


class UserCluster(Base):
    """K-Means clusters representing user taste profiles"""
    __tablename__ = "user_clusters"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    cluster_id = Column(Integer, nullable=False)  # 0 to n_clusters-1
    cluster_label = Column(String(100))  # e.g., "80s Horror", "French Drama"
    movie_count = Column(Integer)  # Number of movies in this cluster
    avg_rating = Column(Float)  # Average rating for movies in this cluster
    dominant_genres = Column(ARRAY(String))
    sample_movie_ids = Column(ARRAY(Integer))  # Representative movies
    medoid_movie_id = Column(Integer, nullable=True)  # Internal Movie.id of the medoid film
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    
    # Relationships
    user = relationship("User", back_populates="clusters")
    
    __table_args__ = (
        Index('idx_user_cluster', 'user_id', 'cluster_id', unique=True),
    )


class StreamingProvider(Base):
    """User's selected streaming services"""
    __tablename__ = "streaming_providers"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    provider_id = Column(Integer, nullable=False)  # TMDB provider ID
    provider_name = Column(String(100))  # e.g., "Netflix", "HBO Max"
    country_code = Column(String(2))  # ISO 3166-1 alpha-2
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    
    # Relationships
    user = relationship("User", back_populates="streaming_providers")
    
    __table_args__ = (
        Index('idx_user_provider', 'user_id', 'provider_id', unique=True),
    )


class MovieAvailability(Base):
    """Cache for movie streaming availability by country"""
    __tablename__ = "movie_availability"

    id = Column(Integer, primary_key=True, index=True)
    movie_id = Column(Integer, ForeignKey("movies.id", ondelete="CASCADE"), nullable=False)
    country_code = Column(String(2), nullable=False)  # ISO 3166-1 alpha-2
    providers = Column(JSONB)  # List of provider names/IDs
    last_updated = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    # Relationships
    movie = relationship("Movie", backref="availability")

    __table_args__ = (
        Index('idx_movie_country', 'movie_id', 'country_code', unique=True),
    )


class StreamingChange(Base):
    """Altas y bajas de catálogo en los servicios de streaming, por país.

    Se llena en UNA pasada diaria (fase del orquestador) y se lee en local: la API de
    MovieOfTheNight da **1000 peticiones al mes**, así que una llamada por request de
    usuario agotaría el mes en horas. La cuota viene en las cabeceras de cada respuesta
    (`X-Quota-Granted/Used/Reset`), o sea que el consumo se mide, no se estima.

    `tmdb_id` en vez de FK a `movies`: los cambios llegan para todo el catálogo del
    servicio, incluidas películas que aún no tenemos. Guardarlas igual evita perder el
    dato mientras la ingesta las alcanza; el cruce con `Movie` se hace al leer.
    """
    __tablename__ = "streaming_changes"

    id = Column(Integer, primary_key=True, index=True)
    tmdb_id = Column(Integer, nullable=False, index=True)
    country_code = Column(String(2), nullable=False)   # ISO 3166-1 alpha-2, en minúsculas
    service = Column(String(40), nullable=False)       # id del servicio: netflix, prime...
    change_type = Column(String(16), nullable=False)   # new | expiring
    # subscription | rent | buy | addon. Para «llega/se va de TUS servicios» sólo vale
    # `subscription`: que una película se pueda alquilar no es que esté incluida.
    option_type = Column(String(16), nullable=True)
    # Cuándo ocurre. Medido 2026-08-11: los 25 `expiring` de la primera página lo traen,
    # así que el caso «sin fecha» que se temía no existe en la práctica.
    effective_at = Column(DateTime(timezone=True), nullable=True)
    link = Column(Text, nullable=True)                 # deep link al servicio
    fetched_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        # Un mismo cambio puede volver en varias pasadas: la clave lo hace idempotente.
        Index("idx_streaming_change_unico", "tmdb_id", "country_code", "service",
              "change_type", unique=True),
        Index("idx_streaming_change_lectura", "country_code", "change_type", "effective_at"),
    )


class ZipUpload(Base):
    """Letterboxd ZIP-export idempotency log (F-35).

    Keyed by (user_id, sha256 of the uploaded bytes). If the same user
    re-uploads the same file, the second request is a no-op. Also stores
    `max_watched_date` so a later upload with an older max is flagged as
    a likely stale-backup warning.
    """
    __tablename__ = "zip_uploads"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    sha256 = Column(String(64), nullable=False)
    films_count = Column(Integer, nullable=True)
    max_watched_date = Column(Date, nullable=True)
    processed_at = Column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("uq_zip_uploads_user_sha", "user_id", "sha256", unique=True),
    )
