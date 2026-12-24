"use client";

import Image from "next/image";
import { QBadge } from "@/components/film-parts";
import type { QuickLookFilm } from "@/components/quick-look";
import { getTMDBImageUrl, type ShowcaseFilm } from "@/lib/api";
import { cn, fmtRuntime, genreLabel, localizedTitle } from "@/lib/utils";

export interface SearchResult {
    movie_id: number;
    title: string;
    overview: string;
    poster_path: string | null;
    score: number | null;
    year: number;
    runtime?: number;
    genres: string[];
    vectorbox_score?: number;
    title_es?: string;
    overview_es?: string;
    ai_reason?: string;
    outside_filters?: string | null;
}

export interface TitleResult {
    tmdb_id: number;
    title: string;
    title_es?: string | null;
    overview?: string;
    year: number | null;
    poster_path: string | null;
    director: string | null;
}

export interface SearchIntent {
    semantic_query: string;
    year_min?: number | null;
    year_max?: number | null;
    include_genres?: string[] | null;
    min_runtime_minutes?: number | null;
    max_runtime_minutes?: number | null;
    min_rating?: number | null;
    min_vectorbox_score?: number | null;
    popularity_vibe?: string | null;
    original_language?: string | null;
    reference_movie?: string | null;
    quality_gate_bypass?: boolean;
    countries?: string[] | null;
    spoken_languages?: string[] | null;
    awards_contains?: string[] | null;
    production_companies?: string[] | null;
    crew_role?: string | null;
    crew_name?: string | null;
    mpaa_ratings?: string[] | null;
    min_oscar_wins?: number | null;
    min_imdb_rating?: number | null;
    min_metacritic?: number | null;
    reasoning: string;
}

export interface Chip {
    key: string;
    value: string;
    clears: string[];
}

export function intentToChips(intent: SearchIntent): Chip[] {
    const chips: Chip[] = [];
    if (intent.reference_movie) chips.push({ key: "REF", value: intent.reference_movie, clears: ["reference_movie"] });
    if (intent.production_companies?.length)
        chips.push({ key: "STUDIO", value: intent.production_companies.join(" · "), clears: ["production_companies"] });
    if (intent.crew_name)
        chips.push({
            key: "CREW",
            value: intent.crew_role ? `${intent.crew_role}: ${intent.crew_name}` : intent.crew_name,
            clears: ["crew_role", "crew_name"],
        });
    if (intent.include_genres?.length)
        chips.push({ key: "GENRE", value: intent.include_genres.join(" · ").toLowerCase(), clears: ["include_genres"] });
    if (intent.countries?.length)
        chips.push({ key: "COUNTRY", value: intent.countries.join(" · "), clears: ["countries"] });
    if (intent.year_min || intent.year_max)
        chips.push({ key: "ERA", value: `${intent.year_min ?? "…"}–${intent.year_max ?? "…"}`, clears: ["year_min", "year_max"] });
    if (intent.max_runtime_minutes || intent.min_runtime_minutes)
        chips.push({
            key: "DURATION",
            value: intent.max_runtime_minutes ? `<${intent.max_runtime_minutes} min` : `>${intent.min_runtime_minutes} min`,
            clears: ["max_runtime_minutes", "min_runtime_minutes"],
        });
    if (intent.min_vectorbox_score)
        chips.push({ key: "Q", value: `≥${Math.round(intent.min_vectorbox_score)}`, clears: ["min_vectorbox_score"] });
    if (intent.min_rating) chips.push({ key: "RATING", value: `≥${intent.min_rating}`, clears: ["min_rating"] });
    if (intent.min_imdb_rating) chips.push({ key: "IMDB", value: `≥${intent.min_imdb_rating}`, clears: ["min_imdb_rating"] });
    if (intent.min_metacritic) chips.push({ key: "META", value: `≥${intent.min_metacritic}`, clears: ["min_metacritic"] });
    if (intent.min_oscar_wins) chips.push({ key: "OSCARS", value: `≥${intent.min_oscar_wins}`, clears: ["min_oscar_wins"] });
    if (intent.mpaa_ratings?.length)
        chips.push({ key: "MPAA", value: intent.mpaa_ratings.join(" · "), clears: ["mpaa_ratings"] });
    if (intent.awards_contains?.length)
        chips.push({ key: "AWARDS", value: intent.awards_contains.join(" · "), clears: ["awards_contains"] });
    if (intent.popularity_vibe && intent.popularity_vibe !== "any")
        chips.push({ key: "VIBE", value: intent.popularity_vibe.replace("_", " "), clears: ["popularity_vibe"] });
    if (intent.original_language) chips.push({ key: "LANG", value: intent.original_language, clears: ["original_language"] });
    if (intent.spoken_languages?.length)
        chips.push({ key: "AUDIO", value: intent.spoken_languages.join(" · "), clears: ["spoken_languages"] });
    if (intent.semantic_query) chips.push({ key: "SEMANTIC", value: intent.semantic_query, clears: [] });
    return chips;
}

/** What a search result already knows of its film, for QuickLook. */
export function searchToQuickLook(r: Omit<ShowcaseFilm, "score">, searched?: string): QuickLookFilm {
    return {
        tmdb_id: r.movie_id,
        title: r.title,
        title_es: r.title_es,
        year: r.year,
        runtime: r.runtime,
        overview: r.overview || undefined,
        overview_es: r.overview_es,
        genres: r.genres,
        poster_url: r.poster_path,
        q: r.vectorbox_score,
        reason: searched ? { key: "reason.asked", vars: { x: searched } } : undefined,
    };
}

export const SUGGESTION_KEYS = [1, 2, 3, 4, 5, 6, 7, 8].map((n) => `mb.sug_${n}`);

export function Kbd({ k }: { k: string }) {
    return (
        <span className="border border-border-2 bg-bg-3 px-[5px] py-px font-display text-[10px] tracking-[0.05em] text-fg-2">
            {k}
        </span>
    );
}

type TFn = (key: string) => string;

export function MagicBoxTitleResults({
    query,
    searching,
    directorCard,
    results,
    language,
    onSelectDirector,
    onSelectFilm,
    t,
}: {
    query: string;
    searching: boolean;
    directorCard: { name: string; film_count: number; profile_path?: string | null } | null;
    results: TitleResult[];
    language: string;
    onSelectDirector?: (name: string) => void;
    onSelectFilm: (r: TitleResult) => void;
    t: TFn;
}) {
    return (
        <div className="max-h-[420px] overflow-y-auto px-4 py-3.5">
            {directorCard && onSelectDirector && (
                <button
                    onClick={() => onSelectDirector(directorCard.name)}
                    className="group mb-2 flex w-full items-center gap-3 border-2 border-primary bg-bg-2 px-3 py-2.5 text-left transition-colors hover:bg-bg-3"
                >
                    {directorCard.profile_path ? (
                        <span className="relative block size-9 shrink-0 overflow-hidden border border-border-2 bg-bg-3">
                            <Image src={getTMDBImageUrl(directorCard.profile_path, "w185") || ""} alt={directorCard.name} fill sizes="36px" className="object-cover" />
                        </span>
                    ) : (
                        <span className="flex size-9 shrink-0 items-center justify-center border border-border-2 bg-bg-3 font-display text-[13px] text-fg-3">
                            {directorCard.name.charAt(0)}
                        </span>
                    )}
                    <span className="font-display text-[11px] uppercase tracking-[0.12em] text-primary">{t("mb.director")}</span>
                    <span className="min-w-0 flex-1 truncate font-mono text-[13px] text-fg">{directorCard.name}</span>
                    <span className="font-mono text-[11px] text-fg-3">{directorCard.film_count} {t("director.count")}</span>
                    <span className="font-display text-sm text-fg-3 transition-colors group-hover:text-primary">→</span>
                </button>
            )}
            {results.length > 0 ? (
                <div className="flex flex-col">
                    {results.map((r) => (
                        <div
                            key={r.tmdb_id}
                            className="group relative flex items-center gap-3 border-b border-border px-1 py-2 text-left transition-colors last:border-b-0 hover:bg-bg-2"
                        >
                            <span className="relative block h-12 w-8 shrink-0 overflow-hidden border border-border-2 bg-bg-3">
                                {r.poster_path && <Image src={getTMDBImageUrl(r.poster_path, "w92")} alt="" fill sizes="32px" className="object-cover" />}
                            </span>
                            <div className="min-w-0 flex-1">
                                <button
                                    type="button"
                                    onClick={() => onSelectFilm(r)}
                                    className="block w-full truncate text-left font-mono text-[13px] text-fg transition-colors after:absolute after:inset-0 after:z-10 hover:text-primary focus-visible:text-primary"
                                >
                                    {localizedTitle(r, language)}
                                </button>
                                {r.director && !onSelectDirector && <span className="block truncate font-mono text-[11px] text-fg-3">{r.director}</span>}
                                {r.director && onSelectDirector && (
                                    <button
                                        type="button"
                                        onClick={() => onSelectDirector(r.director!)}
                                        className="relative z-20 block max-w-full truncate text-left font-mono text-[11px] text-fg-3 hover:text-primary hover:underline"
                                    >
                                        {r.director}
                                    </button>
                                )}
                            </div>
                            {r.year && <span className="font-mono text-[11px] text-fg-3">{r.year}</span>}
                            <span aria-hidden className="font-display text-sm text-fg-3 transition-colors group-hover:text-primary">→</span>
                        </div>
                    ))}
                </div>
            ) : (
                <p className="py-4 text-center font-mono text-[11px] text-fg-3">
                    {query.trim().length >= 2 && !searching ? t("mb.title_none") : t("mb.title_hint")}
                </p>
            )}
        </div>
    );
}

export function MagicBoxVibeResults({
    chips,
    isSignedIn,
    isPending,
    degraded,
    lowConfidence,
    relaxedFilter,
    results,
    active,
    language,
    onRemoveChip,
    onSelectResult,
    onHoverResult,
    t,
}: {
    chips: Chip[];
    isSignedIn?: boolean;
    isPending: boolean;
    degraded: boolean;
    lowConfidence: boolean;
    relaxedFilter: string | null;
    results: SearchResult[];
    active: number;
    language: string;
    onRemoveChip: (c: Chip) => void;
    onSelectResult: (r: SearchResult) => void;
    onHoverResult: (index: number) => void;
    t: TFn;
}) {
    return (
        <>
            <div className="border-b border-border-2 bg-bg-2 px-4 py-2.5">
                <div className="eyebrow mb-1.5 text-fg-3">{t("mb.parsed")}</div>
                <div className="flex flex-wrap gap-1.5">
                    {chips.map((c) => (
                        <span key={c.key + c.value} className="flex items-center border border-border-2 bg-bg-3 font-mono text-[11px]">
                            <span className="bg-primary px-[7px] py-[3px] font-display text-[10px] font-bold tracking-[0.1em] text-primary-ink">{c.key}</span>
                            <span className="px-[7px] py-[3px] text-fg">{c.value}</span>
                            {c.clears.length > 0 && isSignedIn && (
                                <button
                                    type="button"
                                    onClick={() => onRemoveChip(c)}
                                    aria-label={t("aria.remove_filter").replace("{k}", c.key)}
                                    className="inline-flex min-h-[24px] min-w-[24px] items-center justify-center border-l border-border-2 px-[7px] py-[3px] text-[11px] text-fg-3 transition-colors hover:text-danger"
                                >
                                    ×
                                </button>
                            )}
                        </span>
                    ))}
                </div>
            </div>

            <div className="max-h-[380px] overflow-y-auto">
                {degraded && !isPending && (
                    <p className="border-b border-warn/40 bg-warn/10 px-3 py-2 font-mono text-[11px] leading-relaxed text-fg-2">{t("mb.degraded")}</p>
                )}
                {results.length === 0 && !isPending && (
                    lowConfidence ? (
                        <div className="p-8 text-center">
                            <p className="font-mono text-xs uppercase tracking-widest text-fg-2">{t("mb.low_conf")}</p>
                            <p className="mx-auto mt-2 max-w-[42ch] font-mono text-[11px] leading-relaxed text-fg-3">{t("mb.low_conf_hint")}</p>
                        </div>
                    ) : (
                        <div className="p-8 text-center font-mono text-xs uppercase tracking-widest text-fg-3">{t("mb.no_results")}</div>
                    )
                )}
                {results.map((r, i) => (
                    <div key={r.movie_id} className="contents">
                        {r.outside_filters && !results[i - 1]?.outside_filters && (
                            <div className="sticky top-0 z-10 -mx-1 mb-1 mt-3 border-y border-primary bg-bg-3 px-2 py-1.5 font-mono text-[11px] leading-snug text-primary">
                                {t(`mb.relaxed_${relaxedFilter ?? r.outside_filters}`)}
                            </div>
                        )}
                        <button
                            onClick={() => onSelectResult(r)}
                            onMouseEnter={() => onHoverResult(i)}
                            className={cn(
                                "flex w-full items-center gap-3 border-b border-border-2 px-4 py-2.5 text-left transition-colors",
                                i === active ? "border-l-[3px] border-l-primary bg-bg-2" : "border-l-[3px] border-l-transparent"
                            )}
                        >
                            <span className="w-5 font-display text-[11px] text-fg-3">{String(i + 1).padStart(2, "0")}</span>
                            <div className="poster-art relative h-[54px] w-9 shrink-0 border border-border-2">
                                {r.poster_path && <Image src={getTMDBImageUrl(r.poster_path, "w154")} alt="" fill sizes="36px" className="object-cover" />}
                            </div>
                            <div className="min-w-0 flex-1">
                                <div className="truncate font-mono text-[13px] text-fg">
                                    {localizedTitle(r, language)} <span className="text-fg-3">{[r.year, fmtRuntime(r.runtime)].filter(Boolean).map((v) => ` · ${v}`).join("")}</span>
                                </div>
                                <div className="mt-0.5 truncate font-mono text-[11px] text-fg-3">
                                    {r.outside_filters && <span className="mr-1.5 text-primary">{t(`mb.outside_${r.outside_filters}`)}</span>}
                                    {/* The model writes its reason in English whatever the app's language. */}
                                    {(language === "en" && r.ai_reason) || (r.genres || []).slice(0, 3).map((g) => genreLabel(g, t)).join(" · ").toLowerCase()}
                                </div>
                            </div>
                            <QBadge score={r.vectorbox_score} inline />
                            {i === active && <Kbd k="↵" />}
                        </button>
                    </div>
                ))}
            </div>
        </>
    );
}
