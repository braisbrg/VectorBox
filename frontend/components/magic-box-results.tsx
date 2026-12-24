"use client";

import Image from "next/image";
import { QBadge } from "@/components/film-parts";
import type { QuickLookFilm } from "@/components/quick-look";
import { getTMDBImageUrl, type ShowcaseFilm } from "@/lib/api";
import { PROVIDER_NAMES } from "@/lib/constants";
import { cn, countryLabel, fmtRuntime, genreLabel, joinNames, localizedTitle } from "@/lib/utils";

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
    outside_filters?: string | null;
    is_watched?: boolean;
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
    tags?: string[] | null;
    providers?: number[] | null;
    facts?: string[] | null;
    mood?: string | null;
    exclude_genres?: string[] | null;
    exclude_countries?: string[] | null;
    exclude_terms?: string[] | null;
    not_applied?: string[] | null;
    labels?: Record<string, string> | null;
    reasoning: string;
}

type TFn = (key: string) => string;

export interface Chip {
    key: string;
    value: string;
    clears: string[];
}

// The facts with a text of their own; a place or a period ("tokyo, japan") is shown in the reader's words.
const FACT_LABELS = new Set([
    "silent film", "black and white", "woman director", "based on true story", "based on novel", "based on comic", "based on video game",
    "remake", "stop motion", "christmas", "superhero", "lgbt", "oscar nominated",
]);
// Second names of a country that is already in the list.
const COUNTRY_ALIASES = new Set(["USA", "UK", "West Germany", "East Germany"]);

function countriesLabel(names: string[], language: string): string {
    const shown = names.filter((n) => names.length === 1 || !COUNTRY_ALIASES.has(n));
    return shown.slice(0, 3).map((n) => countryLabel(n, language)).join(" · ") + (shown.length > 3 ? ` +${shown.length - 3}` : "");
}

export function intentToChips(intent: SearchIntent, language: string, t: TFn): Chip[] {
    const chips: Chip[] = [];
    const add = (key: string, value: string | 0 | false | null | undefined, ...clears: string[]) => {
        if (value) chips.push({ key, value, clears });
    };
    const label = (tag: string) => intent.labels?.[tag] ?? tag;
    const list = (values?: string[] | null) => values?.join(" · ");
    const { min_runtime_minutes: min, max_runtime_minutes: max } = intent;

    add("ref", intent.reference_movie, "reference_movie");
    add("theme", list(intent.tags?.map(label)), "tags");
    add("genre", list(intent.include_genres?.map((g) => genreLabel(g, t).toLowerCase())), "include_genres");
    add("crew", intent.crew_name && `${intent.crew_role ? `${t(`mb.role.${intent.crew_role}`)}: ` : ""}${intent.crew_name}`, "crew_role", "crew_name");
    add("studio", intent.production_companies?.[0], "production_companies");
    add("platform", list(intent.providers?.map((id) => PROVIDER_NAMES[id]).filter(Boolean)), "providers");
    add("country", intent.countries?.length && countriesLabel(intent.countries, language), "countries");
    add("era", (intent.year_min || intent.year_max) && `${intent.year_min ?? "…"}–${intent.year_max ?? "…"}`, "year_min", "year_max");
    // A short film asked for leaves out the shorts of under 40 minutes; that is ours to know, not a request.
    add("duration", max ? `<${max} min` : min && `>${min} min`, "max_runtime_minutes", "min_runtime_minutes");
    add("mood", intent.mood && t(`mb.mood.${intent.mood}`), "mood");
    add("facts", list(intent.facts?.map((f) => (FACT_LABELS.has(f) ? t(`mb.fact.${f.replaceAll(" ", "_")}`) : label(f)))), "facts");
    add("without", list([
        ...(intent.exclude_genres ?? []).map((g) => genreLabel(g, t).toLowerCase()),
        ...(intent.exclude_countries?.length ? [countriesLabel(intent.exclude_countries, language)] : []),
        ...(intent.exclude_terms ?? []).filter((term) => intent.labels?.[term]).map(label),
    ]), "exclude_genres", "exclude_countries", "exclude_terms");
    add("oscars", intent.min_oscar_wins && `≥${intent.min_oscar_wins}`, "min_oscar_wins");
    add("awards", list(intent.awards_contains), "awards_contains");
    add("popularity", intent.popularity_vibe && intent.popularity_vibe !== "any" && t(`mb.popularity.${intent.popularity_vibe}`), "popularity_vibe");
    add("quality", intent.min_vectorbox_score && `Q ≥${Math.round(intent.min_vectorbox_score)}`, "min_vectorbox_score");
    add("rating", intent.min_rating && `TMDB ≥${intent.min_rating}`, "min_rating");
    add("rating", intent.min_imdb_rating && `IMDb ≥${intent.min_imdb_rating}`, "min_imdb_rating");
    add("rating", intent.min_metacritic && `Metacritic ≥${intent.min_metacritic}`, "min_metacritic");
    add("age", list(intent.mpaa_ratings), "mpaa_ratings");
    add("language", intent.original_language && new Intl.DisplayNames(language, { type: "language" }).of(intent.original_language), "original_language");
    add("language", list(intent.spoken_languages), "spoken_languages");

    // The words searched by meaning, unless a chip above already says them.
    const said = new Set(["films", "movies", ...(intent.include_genres ?? []).map((g) => g.toLowerCase())]);
    const own = intent.semantic_query.split(", ").some((w) => !said.has(w.toLowerCase()));
    if (own && !intent.tags?.length && !intent.reference_movie && intent.reasoning !== "Deterministic theme") add("search", intent.semantic_query);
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

export function Kbd({ k }: { k: string }) {
    return (
        <span className="border border-border-2 bg-bg-3 px-[5px] py-px font-display text-[10px] tracking-[0.05em] text-fg-2">
            {k}
        </span>
    );
}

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

const WATCHED_COUNT_LIMIT = 99; // the same as the server's: past it, it stops counting

export function MagicBoxVibeResults({
    chips,
    isSignedIn,
    isPending,
    degraded,
    lowConfidence,
    relaxedFilter,
    notApplied,
    hiddenWatched,
    showingWatched,
    onToggleWatched,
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
    notApplied: string[];
    hiddenWatched: number;
    showingWatched: boolean;
    onToggleWatched: () => void;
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
                            <span className="bg-primary px-[7px] py-[3px] font-display text-[10px] font-bold tracking-[0.1em] text-primary-ink">{t(`mb.chip.${c.key}`)}</span>
                            <span className="px-[7px] py-[3px] text-fg">{c.value}</span>
                            {c.clears.length > 0 && isSignedIn && (
                                <button
                                    type="button"
                                    onClick={() => onRemoveChip(c)}
                                    aria-label={t("aria.remove_filter").replace("{k}", `${t(`mb.chip.${c.key}`)} ${c.value}`)}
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
                {notApplied.length > 0 && !isPending && (
                    <p className="border-b border-warn/40 bg-warn/10 px-3 py-2 font-mono text-[11px] leading-relaxed text-fg-2">
                        {t("mb.not_applied").replace("{x}", joinNames(notApplied, language))}
                    </p>
                )}
                {(hiddenWatched > 0 || showingWatched) && !isPending && (
                    <p className="flex flex-wrap items-center gap-x-2 border-b border-border-2 px-3 font-mono text-[11px] leading-relaxed text-fg-3">
                        {!showingWatched && (
                            <span>{t(hiddenWatched === 1 ? "mb.watched_one" : "mb.watched_many").replace("{n}", hiddenWatched >= WATCHED_COUNT_LIMIT ? `${WATCHED_COUNT_LIMIT}+` : String(hiddenWatched))}</span>
                        )}
                        <button type="button" onClick={onToggleWatched} className="min-h-[32px] text-primary underline underline-offset-2 hover:text-fg">
                            {t(showingWatched ? "mb.watched_hide" : "mb.watched_show")}
                        </button>
                    </p>
                )}
                {results.length === 0 && !isPending && (
                    lowConfidence ? (
                        <div className="p-8 text-center">
                            <p className="font-mono text-xs uppercase tracking-widest text-fg-2">{t("mb.low_conf")}</p>
                            <p className="mx-auto mt-2 max-w-[42ch] font-mono text-[11px] leading-relaxed text-fg-3">{t("mb.low_conf_hint")}</p>
                        </div>
                    ) : (
                        <div className="p-8 text-center">
                            <p className="font-mono text-xs uppercase tracking-widest text-fg-2">{t("mb.no_results")}</p>
                            <p className="mx-auto mt-2 max-w-[42ch] font-mono text-[11px] leading-relaxed text-fg-3">{t("mb.no_results_hint")}</p>
                        </div>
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
                                    {r.is_watched && <span className="mr-1.5 text-primary">{t("mb.watched_mark")}</span>}
                                    {(r.genres || []).slice(0, 3).map((g) => genreLabel(g, t)).join(" · ").toLowerCase()}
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
