export interface Contributor {
    type: "anchor" | "cluster" | "vibe" | "auteur" | "crowd" | "cult_actor" | "watchlist" | "upcoming" | "genre" | "leaving_soon";
    label?: string;
    seed_title?: string;
    seed_title_es?: string | null;
    seed_year?: number;
    seed_rating?: number;
    cluster_name?: string;
    medoid_title?: string;
    similarity?: number;
    score?: number;
    director?: string;
    actor?: string;
    region?: string | null;
    release_date?: string | null;
    /** Country where an "upcoming" film has already opened. */
    out_in?: string | null;
    service?: string;
    days_left?: number;
}
