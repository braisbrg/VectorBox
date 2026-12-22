export interface Contributor {
    type: "anchor" | "cluster" | "vibe" | "auteur" | "crowd" | "cult_actor" | "watchlist" | "upcoming" | "leaving_soon";
    label?: string;
    seed_title?: string;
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
    original_out?: boolean;
    service?: string;
    days_left?: number;
}
