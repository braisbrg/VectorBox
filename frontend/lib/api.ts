/**
 * API Client for CineMatch Backend
 * Security: Input sanitization, error handling
 */
import axios, { AxiosError } from "axios";
import type { Contributor } from "@/types/feed";
import type { SearchIntent } from "@/components/magic-box-results";

const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

// Versioned localStorage key for the cached UserSession. Bump the suffix
// whenever UserSession's shape changes so old client caches are ignored
// instead of crashing on schema drift.
export const USER_SESSION_KEY = "vectorbox_user:v1";

// Create axios instance with defaults
export const api = axios.create({
    baseURL: typeof window === "undefined" ? API_URL : undefined, // Proxy on client, Direct on server
    timeout: 60000, // 60 seconds
    headers: {
        "Content-Type": "application/json",
    },
    withCredentials: true,
});

// Auth: primary path is the Clerk session JWT (attached by AuthBridge's request
// interceptor). Legacy httponly `vectorbox_token` cookie remains valid during
// the Clerk migration - `withCredentials: true` keeps it flowing.

api.interceptors.response.use(
    (response) => response,
    (error: AxiosError) => {
        if (error.response) {
            console.error("API Error:", error.response.data);
            if (error.response.status === 401 && typeof window !== "undefined") {
                localStorage.removeItem(USER_SESSION_KEY);
            }
        } else if (error.request) {
            console.error("Network Error:", error.message);
        }
        return Promise.reject(error);
    }
);

// Types
// Types
export interface UserSession {
    id: number;
    username: string; // vectorbox_handle
    token?: string;
    letterboxd_username?: string; // letterboxd_handle
    has_data?: boolean;
}

export interface VectorboxUser {
    id: number;
    username: string;
    country_code?: string;
    created_at?: string;
    has_data?: boolean;
    letterboxd_username?: string;
    include_shorts?: boolean;
    min_vbs?: number | null;
    streaming_providers?: number[];
    rss_auto_sync?: boolean;
    group_discoverable?: boolean;
}

export interface UserPreferencesPatch {
    include_shorts?: boolean;
    min_vbs?: number | null;
    country_code?: string;
    streaming_providers?: number[];
    rss_auto_sync?: boolean;
    group_discoverable?: boolean;
}

// v1.1: Task progress tracking
export interface TaskStatus {
    task_id: string;
    status: "pending" | "processing" | "completed" | "failed";
    progress: number;
    step?: string;
}

const getJson = <T>(url: string, config?: Parameters<typeof api.get>[1]) => api.get<T>(url, config).then((r) => r.data);
const postJson = <T>(url: string, data?: unknown, config?: Parameters<typeof api.post>[2]) =>
    api.post<T>(url, data, config).then((r) => r.data);
const patchJson = <T>(url: string, data?: unknown) => api.patch<T>(url, data).then((r) => r.data);
const deleteJson = <T>(url: string) => api.delete<T>(url).then((r) => r.data);

export interface FeedItem {
    id: number;
    title: string;
    poster_url?: string;
    match_score: number | null;
    streaming_providers: string[];
    year?: number;
    runtime?: number;
    letterboxd_uri?: string;
    rating?: number;
    overview?: string;
    contributors?: Contributor[];
    // Phase 12 Fields
    vectorbox_score?: number;
    imdb_rating?: number;
    metacritic_rating?: number;

    title_es?: string;
    overview_es?: string;
    letterboxd_rating?: number;
    release_dates?: Record<string, string>;
    backdrop_url?: string | null;
    genres?: string[];
    directors?: string[];
}

export interface FeedSection {
    id: string;
    title: string;
    type: string;
    items: FeedItem[];
}
// API Functions
export const uploadExportZIP = async (file: File, force: boolean = false): Promise<{
    status: string;
    message: string;
    movies_processed: number;
    movies_enriched: number;
    errors: string[];
    task_id: string;
}> => {
    const formData = new FormData();
    formData.append("file", file);

    const response = await api.post(`/api/upload/export`, formData, {
        params: force ? { force: true } : undefined,
        headers: {
            "Content-Type": "multipart/form-data",
        },
    });

    return response.data;
};

// v1.1: Task progress polling
export const getTaskStatus = (taskId: string): Promise<TaskStatus> =>
    getJson(`/api/tasks/${encodeURIComponent(taskId)}`);

// ---- Group rec (/grp) ----
export interface GroupMember {
    username: string;
    source: "vectorbox" | "letterboxd";
    films: number | null;
    status?: "ok" | "unavailable" | "low_data";
}

export interface GroupRecommendation {
    movie: {
        tmdb_id: number;
        title: string;
        year?: number;
        runtime?: number;
        genres: string[];
        overview?: string;
        poster_path?: string | null;
        vote_average?: number;
        vectorbox_score?: number | null;
        title_es?: string;
        overview_es?: string;
    };
    /** 60–99 on the film-to-film scale, like `contributors[].score`; null when nobody could be compared. */
    similarity_score: number | null;
    streaming_providers: string[];
    /** DB members who already have this film watchlisted (agreement matrix). */
    watchlisted_by: string[];
    contributors: { username: string; score: number }[];
}

export interface GroupVibeResponse {
    members: GroupMember[];
    recommendations: GroupRecommendation[];
}

export interface GroupVibeOptions {
    sources?: Record<string, "letterboxd" | "vectorbox">;
    /** "tonight favours X" — ranking leans on this member. */
    focus?: string | null;
    /** Session filters: runtime cap (min) + provider names. */
    maxRuntime?: number | null;
    providers?: string[];
    /** Los mismos dos del feed y la watchlist: desde qué año, y suelo de VBS. */
    yearMin?: number | null;
    minScore?: number | null;
    countryCode?: string;
}

export const getGroupVibe = (usernames: string[], opts: GroupVibeOptions = {}): Promise<GroupVibeResponse> =>
    postJson("/api/rss/group/vibe", {
        usernames,
        sources: opts.sources,
        focus: opts.focus || undefined,
        max_runtime: opts.maxRuntime || undefined,
        providers: opts.providers?.length ? opts.providers : undefined,
        year_min: opts.yearMin || undefined,
        min_score: opts.minScore || undefined,
        country_code: (opts.countryCode || "ES").toUpperCase(),
    });

export const syncRSS = (username: string): Promise<{
    status: string;
    stats: Record<string, unknown>;
    message: string;
    task_id?: string | null;
}> => postJson(`/api/rss/sync/${encodeURIComponent(username)}`);

export const getRssSyncStatus = (): Promise<{ syncing: boolean }> => getJson("/api/rss/sync-status");

export const getUsers = (): Promise<VectorboxUser[]> => getJson("/api/users");

export const getWildcardRecommendation = (): Promise<FeedSection> =>
    getJson("/api/recommendations/random-row?scope=global");

export const getRandomRecommendation = (scope: string = "global"): Promise<FeedSection> =>
    getJson(`/api/recommendations/random-row?scope=${encodeURIComponent(scope)}`);

export const getHiddenGemsRecommendation = (): Promise<FeedSection> => getJson("/api/recommendations/hidden-gems");

export interface FeedResponse {
    feed: FeedSection[];
    status?: "ok" | "incomplete" | "error";
}

export interface AuthResponse {
    token: string;
    user_id: number;
    username: string;
    has_data?: boolean;
    letterboxd_username?: string;
}

export const getCurrentUser = (): Promise<AuthResponse> => getJson("/api/auth/me");

export const linkLetterboxd = (
    userId: number,
    letterboxdUsername: string,
): Promise<{ message: string; letterboxd_username: string }> =>
    patchJson(`/api/users/${userId}/link-letterboxd`, { letterboxd_username: letterboxdUsername });

export const updatePreferences = (patch: UserPreferencesPatch): Promise<VectorboxUser> =>
    patchJson("/api/users/me/preferences", patch);

export const unlinkLetterboxd = (): Promise<{ status: string; letterboxd_username: null }> =>
    deleteJson("/api/users/me/letterboxd");

export const deleteAccount = (): Promise<{ status: string; user_id: number }> =>
    deleteJson("/api/users/me");

export const getFeed = (
    scope: "global" | "watchlist" = "global",
    countryCode: string = "ES",
    streamingProviders: number[] = [],
    forceRefresh: boolean = false
): Promise<FeedResponse> =>
    getJson("/api/recommendations/feed", {
        params: {
            scope,
            country_code: countryCode,
            ...(streamingProviders.length ? { streaming_providers: streamingProviders.join(",") } : {}),
            ...(forceRefresh ? { force_refresh: true } : {}),
        },
    });

export const getTMDBImageUrl = (path: string | null, size: string = "w500") => {
    if (!path) return "/placeholder-poster.png";
    return `https://image.tmdb.org/t/p/${size}${path}`;
};

// FIX-LB: Always build Letterboxd film URLs from tmdb_id. Stored letterboxd_uri values
// can point at user reviews ("/username/film/...") or shorturls ("boxd.it/..."), which
// don't resolve to the canonical film page.
export const getLetterboxdUrl = (tmdbId: number): string => {
    return `https://letterboxd.com/tmdb/${tmdbId}/`;
};

export const getWatchlist = (
    page: number = 1,
    limit: number = 20,
    countryCode: string = "ES",
    filters: {
        sort_by?: string;
        lang?: string;
        runtime_min?: number;
        runtime_max?: number;
        year_min?: number;
        year_max?: number;
        genres?: string;
        min_rating?: number;
        streaming_providers?: string;
        include_watched?: boolean;
    } = {}
): Promise<{
    items: FeedItem[];
    total: number;
    page: number;
    limit: number;
    stats?: { total_runtime_min: number; total_films: number; upcoming: number };
}> => {
    const params: Record<string, string | number | boolean> = { page, limit, country_code: countryCode };
    for (const [k, v] of Object.entries(filters)) {
        if (v !== undefined && v !== null && v !== "" && v !== false) params[k] = v;
    }
    return getJson("/api/recommendations/watchlist", { params });
};

/** Every saved film, by TMDB id. Read it through `useWatchlist`. */
export const getWatchlistIds = (): Promise<number[]> => getJson("/api/recommendations/watchlist/ids");

export interface WatchlistIndexItem {
    id: number;
    title: string;
    title_es?: string;
    year?: number;
    runtime?: number;
    genres: string[];
    directors: string[];
    poster_url?: string | null;
    vectorbox_score?: number | null;
    streaming_providers: string[];
    streaming_provider_ids: number[];
    is_watched: boolean;
    overview?: string;
    overview_es?: string;
    contributors: Contributor[];
}

export const getWatchlistIndex = (
    countryCode: string = "ES",
    includeWatched: boolean = false
): Promise<{ items: WatchlistIndexItem[] }> =>
    getJson("/api/recommendations/watchlist/index", {
        params: {
            country_code: countryCode,
            ...(includeWatched ? { include_watched: true } : {}),
        },
    });

export const getWatchlistRandom = (countryCode: string = "ES"): Promise<FeedItem> =>
    getJson("/api/recommendations/watchlist/random", { params: { country_code: countryCode } });

export const rejectMovie = (tmdbId: number): Promise<{ status: string; tmdb_id: number; rejected: boolean }> =>
    postJson(`/api/recommendations/reject/${tmdbId}`);

export interface RejectedMovie {
    tmdb_id: number;
    title: string;
    title_es?: string | null;
    year?: number;
    poster_path?: string;
}

export const getRejectedMovies = (): Promise<RejectedMovie[]> => getJson("/api/recommendations/movies/rejected");

export const unrejectMovie = (tmdbId: number): Promise<{ status: string; tmdb_id: number; rejected: boolean }> =>
    deleteJson(`/api/recommendations/movies/${tmdbId}/reject`);

export const markWatched = (tmdbId: number): Promise<{ status: string; tmdb_id: number; watched: boolean }> =>
    postJson(`/api/recommendations/movies/${tmdbId}/watched`);

export const rerollCluster = (): Promise<void> => postJson("/api/recommendations/feed/reroll-cluster");

// ---- Why-this breakdown (ACID why surfaces: rail D1 / dossier D2 / /why D3) ----
export interface WhyAnchor {
    tmdb_id: number;
    title: string;
    title_es?: string | null;
    year?: number;
    rating?: number;
    weight: number;
    reason: string;
    watch_count?: number;
    watched_date?: string | null;
    poster_url?: string | null;
}

export interface WhyNeighbor {
    tmdb_id: number;
    title: string;
    title_es?: string | null;
    year?: number;
    dist: number;
    poster_url?: string | null;
}

export interface WhyQualityBreakdown {
    vbs: number | null;
    min_vbs: number;
    passes_min_vbs: boolean;
    sources: {
        letterboxd: { rating: number | null; votes: number | null; weight: number };
        imdb: { rating: number | null; votes: number | null; weight: number };
        metacritic: { rating: number | null; weight: number };
        tmdb: { rating: number | null; votes: number | null; weight: number };
    };
}

export interface WhyBreakdown {
    tmdb_id: number;
    title: string;
    title_es?: string | null;
    year?: number;
    runtime?: number;
    director?: string | null;
    q?: number | null;
    poster_url?: string | null;
    trident: { vibe: number; auteur: number; crowd: number };
    signals_present?: { vibe: boolean; auteur: boolean; crowd: boolean };
    quality_breakdown?: WhyQualityBreakdown;
    anti_vector_warning?: { cosine: number; closest_title: string; closest_title_es?: string | null; closest_tmdb_id: number } | null;
    anchors: WhyAnchor[];
    neighbors: WhyNeighbor[];
    cluster?: { id: number; name: string; movie_count: number; avg_rating: number } | null;
    auteur?: { name: string; films_rated: number; note: string } | null;
    gem?: { vote_count: number; note: string } | null;
    rank?: number | null;
    rank_pool?: number | null;
}

export const getWhy = (tmdbId: number): Promise<WhyBreakdown> => getJson(`/api/recommendations/why/${tmdbId}`);

// ---- Movie dossier ----
export interface MovieVideo {
    key: string;
    name?: string;
    type?: string;
    official?: boolean;
}

export interface MovieDetail {
    tmdb_id: number;
    title: string;
    year?: number;
    runtime?: number;
    genres: string[];
    overview?: string;
    poster_url?: string | null;
    backdrop_path?: string | null;
    directors?: string[];
    cast?: string[];
    production_companies?: string[];
    writers?: string[];
    composers?: string[];
    cinematographers?: string[];
    budget?: number | null;
    revenue?: number | null;
    videos?: MovieVideo[];
    trailer_key?: string | null;
    tagline?: string | null;
    tagline_es?: string | null;
    original_title?: string | null;
    countries?: string[];
    oscar_wins?: number;
    /** Keys of `award.*` in the messages. */
    awards?: string[];
    /** Its collection in order, itself included. Empty when we only have this one. */
    saga?: { tmdb_id: number; title: string; title_es?: string | null; year?: number | null; poster_path?: string | null; vectorbox_score?: number | null }[];
    match_score: number | null;
    vectorbox_score?: number | null;
    imdb_rating?: number;
    metacritic_rating?: number;
    /** TMDB: la única nota con cobertura del 100%. */
    vote_average?: number | null;
    vote_count?: number | null;
    imdb_vote_count?: number | null;
    letterboxd_rating?: number | null;
    letterboxd_vote_count?: number | null;
    title_es?: string;
    overview_es?: string;
    /** Null when it could not be found out, which is not the same as nowhere. */
    streaming_providers?: string[] | null;
    /** Where and when it opens, if it has not yet. */
    release?: Contributor | null;
    /** Decisión previa de este usuario. null sin sesión o fuera de catálogo. */
    user_state?: MovieUserState | null;
}

/** Lo que este usuario ya decidió sobre esta película. `null` sin sesión, o
 *  cuando la película no está en el catálogo (no puede haber decisión previa). */
export interface MovieUserState {
    rating: number | null;
    is_watched: boolean;
    is_watchlist: boolean;
    is_liked: boolean;
    is_rejected: boolean;
    review?: string | null;
    watched_date?: string | null;
    /** Marked here, so it can be taken back here: Letterboxd's own marks return with the next import. */
    from_app?: boolean;
}

export const getMovieDetail = (tmdbId: number, country: string = "ES"): Promise<MovieDetail> =>
    getJson(`/api/movies/${tmdbId}`, { params: { country: country.toUpperCase() } });

export interface SimilarMovie {
    movie_id: number;
    title: string;
    poster_path?: string | null;
    year?: number;
    runtime?: number;
    similarity_score: number | null;
    vectorbox_score?: number | null;
    overview?: string;
    overview_es?: string;
    title_es?: string;
}

export interface MultiSeedResponse {
    blend_mode?: "centroid" | "rrf";
    source_movies: { tmdb_id: number; title: string }[];
    recommendations: SimilarMovie[];
}

export const getSimilarMovies = async (tmdbId: number, limit: number = 10): Promise<SimilarMovie[]> =>
    (await getJson<{ recommendations?: SimilarMovie[] }>(`/api/recommendations/similar/${tmdbId}?limit=${limit}`)).recommendations || [];

/** Add/remove a film on the user's watchlist (rating preserved server-side). */
export const setWatchlist = (tmdbId: number, on: boolean): Promise<void> =>
    postJson(`/api/movies/${tmdbId}/rate`, { is_watchlist: on });

// ---- Vector space (/space taste map) ----
export interface SpacePoint {
    tmdb_id: number;
    title: string;
    year?: number;
    poster_url?: string | null;
    x: number; // normalized [0,1]
    y: number;
    cluster_id: number | null;
    seen: boolean;
    q?: number | null;
    /** Cosine distance to the user's taste centroid in full 768-d space. */
    dc: number;
}

export interface SpaceResponse {
    points: SpacePoint[];
    centroid: { x: number; y: number } | null;
    clusters: { id: number; name: string }[];
    total: number;
    library_total?: number;
}

export const getSpace = (): Promise<SpaceResponse> => getJson("/api/recommendations/space");

// ---- Profile hub (/you) ----
export interface ProfileAggregates {
    username: string;
    letterboxd_username?: string | null;
    member_since?: string | null;
    tier: string;
    signature?: string | null;
    stats: {
        films: number;
        clusters: number;
        avg_rating: number | null;
        streak_days: number;
        this_month: number;
    };
    trident: { vibe: number; auteur: number; gems: number };
    activity_sparkline: number[];
    top_clusters: { id: number; name: string; films: number }[];
    /** Optional taste-card badge sources (real data). */
    top_director?: string | null;
    top_actor?: string | null;
    top_genres?: string[];
    /** Taste-card defining films — loved (≥4★/liked), highest first. */
    defining_films?: { tmdb_id: number; title: string; title_es?: string | null; year?: number; poster_url?: string | null }[];
    recently_rated: { tmdb_id: number; title: string; title_es?: string | null; year?: number; poster_url?: string | null; rating?: number; q?: number | null }[];
}

export const getMyProfile = (): Promise<ProfileAggregates> => getJson("/api/users/me/profile");

/** Un-rate a film (profile "recently rated" → ✕). */
export const unrateFilm = (tmdbId: number): Promise<void> => deleteJson(`/api/users/me/ratings/${tmdbId}`);

export const rateFilm = (tmdbId: number, rating: number): Promise<void> => postJson(`/api/movies/${tmdbId}/rate`, { rating });

/** Take back a film marked as seen here, and its rating. */
export const unwatchFilm = (tmdbId: number): Promise<void> => deleteJson(`/api/users/me/ratings/${tmdbId}?watched=true`);

// ---- Stats (/stats) — distributions only; headline numbers live in ProfileAggregates ----
/** A film as the stats lists reference it. */
export interface StatsFilm {
    tmdb_id: number;
    title: string;
    title_es?: string | null;
    year?: number | null;
}

export interface StatsResponse {
    films: number;
    rated_films: number;
    /** Films carrying a watched_date of any kind — including bulk-log dates. */
    dated_films: number;
    /** Of those, the ones on a plausible viewing day. What per_year/weekday plot. */
    diary_films: number;
    runtime: { total_hours: number; avg_minutes: number };
    rating_histogram: { stars: number; films: number }[];
    decades: { decade: number; films: number }[];
    per_year: { year: number; films: number }[];
    genres: { name: string; films: number }[];
    languages: { name: string; films: number }[];
    countries: { name: string; films: number }[];
    directors: { name: string; films: number }[];
    /** Top-billed leads only — Movie.cast holds 3 per film. */
    actors: { name: string; films: number }[];
    runtime_bands: { name: string; films: number }[];
    /** Empty when the library has no diary dates at all. */
    weekday: { day: number; films: number }[];
    /** Only decades with ≥3 rated films — an average of one is not an average. */
    decade_ratings: { decade: number; avg: number; films: number }[];
    obscurity: { median_votes: number | null; obscure_share: number | null; films: number };
    /** `films` is the count carrying BOTH your rating and IMDb's, not the library. */
    vs_crowd: {
        delta: number | null;
        films: number;
        above: (StatsFilm & { delta: number })[];
        below: (StatsFilm & { delta: number })[];
    };
    rewatches: { films: number; extra_plays: number; top: (StatsFilm & { plays: number })[] };
    /** `films` is its own denominator: the quadrants exclude the dead band, so
     *  they do NOT sum to it, and films without axes are outside both. */
    mood: {
        films: number;
        gravedad: number | null;
        humanidad: number | null;
        quadrants: { name: string; films: number }[];
    };
}

export const getMyStats = (): Promise<StatsResponse> => getJson("/api/users/me/stats");

export interface FilterSearchParams {
    yearMin?: number | null;
    yearMax?: number | null;
    maxRuntime?: number | null;
    /** Minimum VectorBox quality score Q (0-100). */
    minScore?: number | null;
    genres?: string[];
    /** ISO country for provider availability. */
    countryCode?: string;
    /** TMDB provider IDs to require. */
    providers?: number[];
    /** Mood: "moving" | "dark" | "comforting" | "popcorn" | "deep_cut".
     *  Fuente de verdad: QUADRANTS en backend/services/mood_axes.py. */
    mood?: string | null;
    /** Restrict every row to the user's unwatched watchlist (SOURCE toggle). */
    watchlist?: boolean;
}

// Sectioned rail filter endpoint (providers at-source; year/runtime/genre/VBS output-filtered).
export const getFilteredFeed = (params: FilterSearchParams): Promise<FeedResponse> =>
    postJson("/api/recommendations/feed/filtered", {
        year_min: params.yearMin || null,
        year_max: params.yearMax || null,
        max_runtime: params.maxRuntime || null,
        min_score: params.minScore || null,
        genres: params.genres && params.genres.length ? params.genres : null,
        providers: params.providers && params.providers.length ? params.providers : null,
        country_code: params.countryCode || "ES",
        mood: params.mood || null,
        watchlist: params.watchlist || false,
    });

// ---- Landing showcase (pure Redis cache reader; warmed by scripts/warm_showcase.py) ----
export const SHOWCASE_SLUGS = ["grief", "heist70", "loneliness"] as const;
export type ShowcaseSlug = (typeof SHOWCASE_SLUGS)[number];

// NOT FeedItem: /search/natural returns its own shape (movie_id, poster_path,
// score) and the showcase caches that response verbatim, so the landing maps it
// explicitly rather than pretending the two are interchangeable.
export interface ShowcaseFilm {
    movie_id: number;
    title: string;
    title_es?: string;
    overview?: string;
    overview_es?: string;
    poster_path?: string | null;
    year?: number;
    runtime?: number;
    genres?: string[];
    score?: number;
    vectorbox_score?: number | null;
    imdb_rating?: number;
    metacritic_rating?: number;
    streaming_providers?: string[];
    /** The filter it does not meet, when there were too few that did. */
    outside_filters?: string | null;
}

export interface ShowcaseResponse {
    slug: string;
    lang: string;
    query: string;
    results: ShowcaseFilm[];
    /** true when the warm run fell back to pure semantic search (parser down). */
    degraded: boolean;
}

export const getShowcase = (slug: ShowcaseSlug, lang: string): Promise<ShowcaseResponse> =>
    getJson("/api/search/showcase", { params: { slug, lang } });

// Mirrors TRY_MAX_QUERY_LENGTH in routers/search.py. Enforced on the input too,
// so the cap is something you can see rather than a 422 you discover.
export const TRY_MAX_QUERY = 140;

export interface TrySearchResponse {
    results: ShowcaseFilm[];
    intent?: SearchIntent;
    relaxed_filter?: string | null;
    // The catalogue had nothing close enough to call a recommendation, so the
    // list is deliberately empty rather than twenty films picked for no reason.
    low_confidence?: boolean;
    // The rules left part of the sentence out and no model was there to read it
    // (Groq's free tier is 100 requests a day). The films are real, that part is not in them.
    degraded?: boolean;
}

/** The public door: a sentence, no account. 5/minute per IP, 140 chars, no Tier-2. */
export const searchTry = (query: string): Promise<TrySearchResponse> =>
    postJson("/api/search/try", { query: query.slice(0, TRY_MAX_QUERY), country_code: "ES" });

export interface TitleResult {
    tmdb_id: number;
    title: string;
    title_es?: string | null;
    overview?: string;
    year: number | null;
    poster_path: string | null;
    director: string | null;
}

export interface TitleMatches {
    films: TitleResult[];
    director: { name: string; film_count: number; profile_path?: string | null } | null;
}

export const findTitles = async (q: string): Promise<TitleMatches> => {
    const found = await getJson<TitleMatches | []>("/api/search/autocomplete", { params: { q } });
    return Array.isArray(found) ? { films: [], director: null } : found; // [] is the answer to a single letter
};

// ---- A person's page (/director/[name], /actor/[name]...) ----
export const PERSON_ROLES = ["director", "actor", "writer", "composer", "cinematographer"] as const;
export type PersonRole = (typeof PERSON_ROLES)[number];
export type FilmKind = "feature" | "documentary" | "short";

export interface PersonFilm {
    tmdb_id: number;
    title: string;
    title_es?: string | null;
    year?: number | null;
    poster_path?: string | null;
    vectorbox_score?: number | null;
    runtime?: number | null;
    kind: FilmKind;
    genres: string[];
}

export interface Colleague {
    name: string;
    films: number;
    role?: PersonRole;
}

export interface PersonProfile {
    name: string;
    total: number;
    offset: number;
    sort: string;
    profile_path?: string | null;
    biography?: string | null;
    birthday?: string | null;
    deathday?: string | null;
    place_of_birth?: string | null;
    wikidata_id?: string | null;
    /** How many films they have in each of their trades. */
    roles: Partial<Record<PersonRole, number>>;
    /** Who they share two films or more with, themselves excluded. */
    recurring_cast: Colleague[];
    directed_by: Colleague[];
    team: Colleague[];
    span?: { from: number; to: number } | null;
    /** Of the features alone. */
    avg_score?: number | null;
    /** Null when signed out — the page renders without it. */
    library?: {
        seen: number;
        rated: number;
        watchlisted: number;
        avg_rating: number | null;
        /** Null under the 3-film floor: below that it is noise, not a taste. */
        vs_your_avg: number | null;
        best_unseen: {
            tmdb_id: number;
            title: string;
            title_es?: string | null;
            year?: number | null;
            poster_path?: string | null;
            vectorbox_score?: number | null;
        } | null;
        film_states?: Record<string, {
            seen: boolean;
            rating: number | null;
            is_watchlist: boolean;
            is_liked: boolean;
        }>;
    } | null;
    films: PersonFilm[];
}

export type PersonSort = "popularity" | "year" | "score" | "title";

export const getPerson = (role: PersonRole, name: string, sort: PersonSort = "popularity", lang = "en"): Promise<PersonProfile> =>
    getJson(`/api/directors/${encodeURIComponent(name)}`, { params: { role, sort, lang, limit: 200 } });
