"use client";

// Watchlist — handoff screens-v3/watchlist.jsx: hero stat strip (saved · total
// runtime · upcoming) + provider segs + sort row + 5-col data-strip grid.
// Real data via getWatchlist.
// Leaving-soon cell omitted: no provider-expiry data in the backend yet.

import { useState, useEffect, useMemo } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { m } from "framer-motion";
import { Dices, Loader2, Search, SlidersHorizontal, X } from "lucide-react";
import { useRouter } from "next/navigation";
import { FeedItem, getWatchlist, getWatchlistIndex, getWatchlistRandom, markWatched, rejectMovie } from "@/lib/api";
import { getProvidersForCountry } from "@/lib/constants";
import { filterAndRankWatchlist } from "@/lib/watchlist-search";
import { SubScreenHeader } from "@/components/shell/sub-screen-header";
import { useLanguage } from "@/components/language-provider";
import { AcidError } from "@/components/ui/acid-error";
import { MovieCard } from "@/components/ui/movie-card";
import { FilterFab } from "@/components/shell/filter-fab";
import { BottomSheet } from "@/components/shell/bottom-sheet";
import { useWatchlist } from "@/hooks/useWatchlist";
import { invalidateFilm, scheduleFeedInvalidation } from "@/lib/feed-invalidation";
import { cn, isUnreleased, localizedTitle } from "@/lib/utils";

interface WatchlistViewProps {
    userId: number;
    username: string;
    countryCode?: string;
    streamingProviders?: number[];
    onInspect?: (movie: import("@/lib/api").FeedItem, sectionId?: string) => void;
}

const WATCHLIST_FILTERS_KEY = "watchlist_filters";

interface WatchlistFilters {
    runtimeMax?: number;
    runtimeMin?: number;
    yearMin?: number;
    yearMax?: number;
    genre?: string;
    sortBy: "date_added" | "title" | "rating";
    /** Ver las que ya viste y siguen en la lista. Apagado por defecto:
     *  la watchlist es "lo que quiero ver". */
    includeWatched?: boolean;
    streaming: number[];
    minRating?: number;
}

const getPersistedFilters = (): Partial<WatchlistFilters> | null => {
    try {
        const saved = localStorage.getItem(WATCHLIST_FILTERS_KEY);
        if (saved) return JSON.parse(saved);
    } catch {}
    return null;
};

const EMPTY_PROVIDERS: number[] = [];

const SORTS: { k: WatchlistFilters["sortBy"]; key: string }[] = [
    { k: "date_added", key: "wl.sort_added" },
    { k: "rating", key: "wl.sort_quality" },
    { k: "title", key: "wl.sort_title" },
];

// Shared filter controls — rendered in the desktop bar AND the mobile sheet.
// Top-level components (not nested) so inputs don't remount per keystroke.

function ProviderPills({
    countryCode,
    streaming,
    onUpdate,
}: {
    countryCode: string;
    streaming: number[];
    onUpdate: (updates: Partial<WatchlistFilters>) => void;
}) {
    const { t } = useLanguage();
    return (
        <div className="flex min-w-0 max-w-full flex-col items-start gap-1">
        <div className="flex max-w-full overflow-x-auto border border-border-2 scrollbar-hide">
            <button
                onClick={() => onUpdate({ streaming: [] })}
                className={cn(
                    "shrink-0 border-r border-border-2 px-3 py-1.5 font-mono text-[11px] transition-colors",
                    streaming.length === 0 ? "bg-primary font-bold text-primary-ink" : "text-fg-2 hover:text-fg"
                )}
            >
                {t("wl.all")}
            </button>
            {getProvidersForCountry(countryCode).map((p) => {
                const on = streaming.includes(p.id);
                return (
                    <button
                        key={p.id}
                        onClick={() =>
                            onUpdate({
                                streaming: on ? streaming.filter((id) => id !== p.id) : [...streaming, p.id],
                            })
                        }
                        className={cn(
                            "shrink-0 border-r border-border-2 px-3 py-1.5 font-mono text-[11px] lowercase transition-colors last:border-r-0",
                            on ? "bg-primary font-bold text-primary-ink" : "text-fg-2 hover:text-fg"
                        )}
                    >
                        {p.name}
                    </button>
                );
            })}
        </div>
        <span className="font-mono text-[10px] text-fg-3">{t("insp.justwatch")}</span>
        </div>
    );
}

function SortRow({ sortBy, onUpdate }: { sortBy: WatchlistFilters["sortBy"]; onUpdate: (u: Partial<WatchlistFilters>) => void }) {
    const { t } = useLanguage();
    return (
        <div className="flex items-center gap-1 font-mono text-[11px] text-fg-3">
            <span>{t("wl.sort")}</span>
            {SORTS.map((s) => (
                <button
                    key={s.k}
                    onClick={() => onUpdate({ sortBy: s.k })}
                    className={cn(
                        "px-1.5 py-1 transition-colors",
                        sortBy === s.k ? "text-primary underline underline-offset-4" : "text-fg-2 hover:text-fg"
                    )}
                >
                    {t(s.key)}
                </button>
            ))}
        </div>
    );
}

function ExtraFilters({
    filters,
    onUpdate,
    onClearAll,
    idPrefix,
}: {
    filters: WatchlistFilters;
    onUpdate: (u: Partial<WatchlistFilters>) => void;
    onClearAll: () => void;
    idPrefix: string;
}) {
    const { t } = useLanguage();
    const ranges = [
        { id: "runtime", label: t("wl.max_runtime"), value: filters.runtimeMax, fallback: 240, display: filters.runtimeMax ? `${filters.runtimeMax}m` : t("wl.any"), min: 60, max: 240, step: 10, onChange: (v: string) => onUpdate({ runtimeMax: parseInt(v) }) },
        { id: "min-q", label: t("wl.min_q"), value: filters.minRating, fallback: 0, display: filters.minRating ? `${filters.minRating}` : t("wl.any"), min: 0, max: 100, step: 5, onChange: (v: string) => onUpdate({ minRating: parseFloat(v) || undefined }) },
    ];
    const years = [
        { id: "year-from", label: t("wl.year_from"), placeholder: "1980", value: filters.yearMin, key: "yearMin" as const },
        { id: "year-to", label: t("wl.year_to"), placeholder: "2024", value: filters.yearMax, key: "yearMax" as const },
    ];
    return (
        <>
            <div className="grid gap-4 p-4 sm:grid-cols-2 lg:grid-cols-4">
                {ranges.map((r) => (
                    <div key={r.id}>
                        <label htmlFor={`${idPrefix}-${r.id}`} className="eyebrow mb-1.5 flex justify-between gap-2">
                            <span>{r.label}</span>
                            <span className="shrink-0 text-fg-2">{r.display}</span>
                        </label>
                        <input
                            id={`${idPrefix}-${r.id}`}
                            type="range"
                            min={r.min}
                            max={r.max}
                            step={r.step}
                            className="filter-range"
                            value={r.value || r.fallback}
                            onChange={(e) => r.onChange(e.target.value)}
                        />
                    </div>
                ))}
                {years.map((y) => (
                    <div key={y.id}>
                        <label htmlFor={`${idPrefix}-${y.id}`} className="eyebrow mb-1.5 block">{y.label}</label>
                        <input
                            id={`${idPrefix}-${y.id}`}
                            type="number"
                            placeholder={y.placeholder}
                            className="w-full border border-border-2 bg-bg-3 p-2 font-mono text-base focus:border-primary focus:outline-none lg:text-[11px]"
                            value={y.value || ""}
                            onChange={(e) => onUpdate({ [y.key]: e.target.value ? parseInt(e.target.value) : undefined })}
                        />
                    </div>
                ))}
            </div>
            <button
                onClick={onClearAll}
                className="flex w-full items-center justify-center gap-1 border-t border-border-2 py-2 font-mono text-[11px] uppercase tracking-[0.1em] text-fg-3 transition-colors hover:text-danger"
            >
                <X className="size-3" /> {t("wl.clear_all")}
            </button>
        </>
    );
}

export function WatchlistView({ userId, username, countryCode = "ES", streamingProviders = EMPTY_PROVIDERS, onInspect }: WatchlistViewProps) {
    const { t, language } = useLanguage();
    const router = useRouter();
    const queryClient = useQueryClient();
    const { canSave, ready, saved, toggle, failedId } = useWatchlist();
    const [pending, setPending] = useState<Record<number, "watched" | "rejected">>({});
    const [actionFailed, setActionFailed] = useState(false);
    const [showFilters, setShowFilters] = useState(false);
    const [sheetOpen, setSheetOpen] = useState(false);
    const [searchQuery, setSearchQuery] = useState("");
    const [page, setPage] = useState(1);
    const LIMIT = 20;
    const SEARCH_STEP = 60;
    const [shown, setShown] = useState(SEARCH_STEP);
    const [filters, setFilters] = useState<WatchlistFilters>(() => {
        const base: WatchlistFilters = {
            sortBy: "date_added",
            streaming: streamingProviders,
            ...getPersistedFilters(),
        };
        base.streaming = streamingProviders; // streaming always from prop, never from localStorage
        return base;
    });

    const updateFilters = (updates: Partial<WatchlistFilters>) => {
        setFilters((prev) => {
            const next = { ...prev, ...updates };
            const { streaming, ...toPersist } = next;
            localStorage.setItem(WATCHLIST_FILTERS_KEY, JSON.stringify(toPersist));
            return next;
        });
        setPage(1);
    };

    const clearAllFilters = () => {
        localStorage.removeItem(WATCHLIST_FILTERS_KEY);
        setFilters({ sortBy: "date_added", streaming: [] });
        setPage(1);
    };

    const [debouncedFilters, setDebouncedFilters] = useState(filters);
    useEffect(() => {
        const timer = setTimeout(() => setDebouncedFilters(filters), 500);
        return () => clearTimeout(timer);
    }, [filters]);

    const { data, isLoading, error, refetch } = useQuery({
        queryKey: ["watchlist", userId, debouncedFilters, countryCode, page, language],
        queryFn: () =>
            getWatchlist(page, LIMIT, countryCode, {
                sort_by: debouncedFilters.sortBy,
                lang: language,
                runtime_min: debouncedFilters.runtimeMin,
                runtime_max: debouncedFilters.runtimeMax,
                include_watched: debouncedFilters.includeWatched,
                year_min: debouncedFilters.yearMin,
                year_max: debouncedFilters.yearMax,
                genres: debouncedFilters.genre,
                min_rating: debouncedFilters.minRating,
                streaming_providers:
                    debouncedFilters.streaming.length > 0 ? debouncedFilters.streaming.join(",") : undefined,
            }),
    });

    // Server-side roulette draws across the full watchlist, not page 1.
    // Taking the last film off a page leaves it past the end, where the list reads as empty.
    const lastPage = Math.max(1, Math.ceil((data?.total ?? 0) / LIMIT));
    useEffect(() => {
        if (data && page > lastPage) setPage(lastPage);
    }, [data, page, lastPage]);

    const [rolling, setRolling] = useState(false);
    const [rollError, setRollError] = useState(false);
    const pickRandom = async () => {
        setRolling(true);
        setRollError(false);
        try {
            const film = await getWatchlistRandom(countryCode);
            router.push(`/movie/${film.id}`);
        } catch {
            setRollError(true);
        } finally {
            setRolling(false);
        }
    };

    const stats = data?.stats;
    const totalMin = stats?.total_runtime_min ?? 0;
    const extraFilterCount = [filters.runtimeMax, filters.yearMin, filters.yearMax, filters.minRating].filter(Boolean).length;

    const isSearching = searchQuery.trim().length > 0;
    const { data: indexData, isFetching: indexFetching, isError: indexError, refetch: refetchIndex } = useQuery({
        queryKey: ["watchlist-index", userId, countryCode, !!filters.includeWatched],
        queryFn: () => getWatchlistIndex(countryCode, !!filters.includeWatched),
        enabled: userId > 0,
        staleTime: 5 * 60 * 1000,
    });

    const searchedItems: FeedItem[] = useMemo(() => {
        if (!isSearching || !indexData?.items) return [];
        const found = filterAndRankWatchlist(indexData.items, searchQuery, filters).map((item) => ({
            id: item.id,
            title: item.title,
            title_es: item.title_es,
            poster_url: item.poster_url ?? undefined,
            year: item.year,
            runtime: item.runtime,
            overview: item.overview,
            overview_es: item.overview_es,
            vectorbox_score: item.vectorbox_score ?? undefined,
            streaming_providers: item.streaming_providers,
            match_score: null,
            contributors: item.contributors,
        }));
        if (filters.sortBy === "title") {
            found.sort((a, b) => localizedTitle(a, language).localeCompare(localizedTitle(b, language), language));
        }
        return found;
    }, [isSearching, indexData?.items, searchQuery, filters, language]);

    // Only the index says which saved films were already seen.
    const watched = useMemo(() => new Set(indexData?.items.filter((i) => i.is_watched).map((i) => i.id)), [indexData]);

    const decide = async (id: number, kind: "watched" | "rejected") => {
        if (pending[id]) return;
        setPending((p) => ({ ...p, [id]: kind }));
        setActionFailed(false);
        try {
            await (kind === "watched" ? markWatched(id) : rejectMovie(id));
            invalidateFilm(queryClient, id);
            scheduleFeedInvalidation(queryClient);
        } catch (e) {
            console.error(`${kind} failed`, e);
            setActionFailed(true);
        } finally {
            setPending(({ [id]: _done, ...rest }) => rest);
        }
    };

    const card = (item: FeedItem) => {
        const unseen = !filters.includeWatched || (!!indexData && !watched.has(item.id));
        const canDecide = unseen && !item.contributors?.some(isUnreleased);
        return (
            <MovieCard
                key={item.id}
                id={item.id}
                title={item.title}
                title_es={item.title_es}
                posterPath={item.poster_url}
                year={item.year}
                runtime={item.runtime}
                vectorbox_score={item.vectorbox_score}
                contributors={item.contributors}
                onInspect={() => onInspect?.(item, "watchlist")}
                onToggleSave={canSave && ready ? toggle : undefined}
                isSaved={saved.has(item.id)}
                onMarkWatched={canDecide ? (id) => void decide(id, "watched") : undefined}
                onReject={canDecide ? (id) => void decide(id, "rejected") : undefined}
                isMarkingWatched={pending[item.id] === "watched"}
                isRejecting={pending[item.id] === "rejected"}
            />
        );
    };

    if (isLoading && !data) {
        return (
            <div className="flex items-center justify-center py-20">
                <Loader2 className="size-10 animate-spin text-primary" />
            </div>
        );
    }
    // A failed refresh keeps the list that is already on screen.
    if (error && !data) {
        return (
            <div className="mt-6">
                <AcidError onRetry={() => refetch()} />
            </div>
        );
    }

    return (
        <div className="space-y-5 pt-6">
            {/* Mobile back-row — /watch is a sub-screen reached from /you (handoff) */}
            <SubScreenHeader crumb="crumbs.watchlist" fallback="/you" />
            <h1 className="font-display text-2xl uppercase tracking-[-0.02em] text-fg">{t("ui.watchlist_title")}</h1>

            {/* HERO STAT STRIP */}
            <div className="grid grid-cols-2 gap-4 border border-border-2 bg-bg-2 p-4 sm:grid-cols-4">
                <div>
                    <div className="eyebrow mb-1">{t("wl.films_saved")}</div>
                    <div className="font-display text-3xl leading-none text-primary">{stats?.total_films ?? data?.total ?? 0}</div>
                </div>
                <div>
                    <div className="eyebrow mb-1">{t("wl.total_runtime")}</div>
                    <div className="font-display text-[26px] leading-none text-fg">
                        {Math.floor(totalMin / 60)}
                        <span className="text-lg text-fg-3">h</span>
                        {totalMin % 60}
                        <span className="text-lg text-fg-3">m</span>
                    </div>
                    <div className="mt-1 font-mono text-[11px] text-fg-3">~{Math.max(1, Math.ceil(totalMin / 60 / 2))} {t("wl.weekends")}</div>
                </div>
                <div>
                    <div className="eyebrow mb-1">{t("ui.upcoming")}</div>
                    <div className="font-display text-[26px] leading-none text-accent-purple">{stats?.upcoming ?? 0}</div>
                    <div className="mt-1 font-mono text-[11px] text-fg-3">{t("wl.release_pending")}</div>
                </div>
                {/* Fourth cell: server-side roulette so it draws from the whole watchlist, not page 1. */}
                <div>
                    <div className="eyebrow mb-1">
                        {rolling ? t("wl.wish_me_luck_rolling") : t("wl.wish_me_luck")}
                    </div>
                    <button
                        onClick={pickRandom}
                        disabled={rolling}
                        aria-label={t("wl.wish_me_luck")}
                        className="text-primary transition-colors hover:text-fg disabled:opacity-60"
                    >
                        <m.span
                            animate={rolling ? { rotate: 360 } : { rotate: 0 }}
                            transition={rolling
                                ? { repeat: Infinity, duration: 0.6, ease: "linear" }
                                : { duration: 0.2 }}
                            className="block"
                        >
                            <Dices className="size-[26px]" strokeWidth={1.75} />
                        </m.span>
                    </button>
                    {rollError && (
                        <div className="mt-1 font-mono text-[11px] text-danger">{t("wl.wish_me_luck_empty")}</div>
                    )}
                </div>
            </div>

            {/* INSTANT CLIENT SEARCH */}
            <div className="flex items-center gap-2 border border-border-2 bg-bg-2 px-3 py-2 focus-within:border-primary">
                <Search className="size-4 shrink-0 text-fg-3" aria-hidden />
                <input
                    type="search"
                    value={searchQuery}
                    onChange={(e) => {
                        setSearchQuery(e.target.value);
                        setShown(SEARCH_STEP);
                    }}
                    onKeyDown={(e) => {
                        if (e.key === "Escape" && searchQuery) {
                            e.preventDefault();
                            setSearchQuery("");
                        }
                    }}
                    placeholder={t("wl.search_placeholder")}
                    aria-label={t("wl.search_placeholder")}
                    className="min-w-0 flex-1 bg-transparent font-mono text-base text-fg placeholder:text-fg-3 focus:outline-none lg:text-xs"
                />
                {isSearching && (
                    <span className="shrink-0 font-mono text-[11px] uppercase tracking-[0.08em] text-primary">
                        {!indexData ? "…" : `${searchedItems.length} ${t("wl.search_matches")}`}
                    </span>
                )}
                {searchQuery && (
                    <button
                        type="button"
                        onClick={() => setSearchQuery("")}
                        aria-label={t("wl.search_clear")}
                        className="flex size-6 shrink-0 items-center justify-center text-fg-3 transition-colors hover:text-primary"
                    >
                        <X className="size-3.5" />
                    </button>
                )}
            </div>

            {/* FILTER BAR — provider segs · sort · filters toggle (desktop; mobile uses the FAB sheet) */}
            <div className="hidden flex-wrap items-center gap-3 lg:flex">
                <ProviderPills countryCode={countryCode} streaming={filters.streaming} onUpdate={updateFilters} />

                <div className="flex-1" />

                <SortRow sortBy={filters.sortBy} onUpdate={updateFilters} />

                {/* Hidden by default; mark_watched keeps is_watchlist for revisit lists. */}
                <button
                    onClick={() => updateFilters({ includeWatched: !filters.includeWatched })}
                    aria-pressed={!!filters.includeWatched}
                    className={cn(
                        "px-1.5 py-1 font-mono text-[11px] transition-colors",
                        filters.includeWatched
                            ? "text-primary underline underline-offset-4"
                            : "text-fg-3 hover:text-fg"
                    )}
                >
                    {t("wl.include_watched")}
                </button>

                <button
                    onClick={() => setShowFilters((v) => !v)}
                    aria-expanded={showFilters}
                    className={cn(
                        "flex items-center gap-1.5 border px-2.5 py-1.5 font-mono text-[11px] uppercase tracking-[0.1em] transition-colors",
                        showFilters || extraFilterCount > 0
                            ? "border-primary text-primary"
                            : "border-border-2 text-fg-3 hover:border-fg-3 hover:text-fg-2"
                    )}
                >
                    <SlidersHorizontal className="size-3" /> {t("wl.filters")}{extraFilterCount > 0 ? ` · ${extraFilterCount}` : ""}
                </button>
            </div>

            {/* extra filters accordion (desktop) */}
            {showFilters && (
                <m.div
                    initial={{ height: 0, opacity: 0 }}
                    animate={{ height: "auto", opacity: 1 }}
                    className="hidden overflow-hidden border border-border-2 bg-bg-2 lg:block"
                >
                    <ExtraFilters filters={filters} onUpdate={updateFilters} onClearAll={clearAllFilters} idPrefix="wl" />
                </m.div>
            )}

            {/* Mobile: filters FAB + bottom sheet (handoff — no tab bar on /watch, FAB sits low) */}
            <FilterFab
                count={filters.streaming.length + extraFilterCount}
                onClick={() => setSheetOpen(true)}
            />
            <BottomSheet open={sheetOpen} onClose={() => setSheetOpen(false)} ariaLabel={t("ui.filters")}>
                <div className="flex items-center justify-between border-b border-border-2 px-5 pb-3">
                    <span className="text-xs font-bold uppercase tracking-widest text-primary">{t("ui.filters")}</span>
                </div>
                <div className="space-y-4 overflow-y-auto px-5 py-4 pb-[calc(env(safe-area-inset-bottom)+24px)]">
                    <ProviderPills countryCode={countryCode} streaming={filters.streaming} onUpdate={updateFilters} />
                    <SortRow sortBy={filters.sortBy} onUpdate={updateFilters} />
                    <div className="border border-border-2 bg-bg-3/40">
                        <ExtraFilters filters={filters} onUpdate={updateFilters} onClearAll={clearAllFilters} idPrefix="wlm" />
                    </div>
                </div>
            </BottomSheet>

            {(actionFailed || failedId !== null) && (
                <p role="alert" className="font-mono text-[11px] text-danger">{t("ui.action_failed")}</p>
            )}

            {/* GRID */}
            {isSearching ? (
                indexFetching && !indexData ? (
                    <div className="flex items-center justify-center py-16">
                        <Loader2 className="size-8 animate-spin text-primary" />
                    </div>
                ) : indexError && !indexData ? (
                    <AcidError onRetry={() => refetchIndex()} />
                ) : searchedItems.length === 0 ? (
                    <div className="border border-dashed border-border-2 bg-bg-2 p-10 text-center">
                        <p className="font-display text-lg uppercase text-fg-3">{t("wl.search_empty")}</p>
                        <p className="mt-2 font-mono text-[11px] text-fg-3">{t("wl.empty_filtered")}</p>
                    </div>
                ) : (
                    <div className="space-y-6">
                    <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-[repeat(auto-fill,minmax(170px,1fr))]">
                        {searchedItems.slice(0, shown).map(card)}
                    </div>
                    {searchedItems.length > shown && (
                        <div className="flex justify-center border-t border-border-2 pt-4">
                            <button
                                onClick={() => setShown((n) => n + SEARCH_STEP)}
                                className="border border-border-2 px-4 py-2 font-mono text-[11px] uppercase tracking-[0.05em] text-fg-2 transition-colors hover:border-primary hover:text-primary"
                            >
                                {t("wl.load_more")}
                            </button>
                        </div>
                    )}
                    </div>
                )
            ) : !data || data.items.length === 0 ? (
                <div className="border border-dashed border-border-2 bg-bg-2 p-10 text-center">
                    <p className="font-display text-lg uppercase text-fg-3">{t("wl.empty_title")}</p>
                    <p className="mt-2 font-mono text-[11px] text-fg-3">
                        {extraFilterCount > 0 || filters.streaming.length > 0
                            ? t("wl.empty_filtered")
                            : t("wl.empty_note")}
                    </p>
                </div>
            ) : (
                <div className="space-y-6">
                    <div className={cn("grid grid-cols-2 gap-4 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-[repeat(auto-fill,minmax(170px,1fr))]", isLoading && "opacity-60")}>
                        {data.items.map(card)}
                    </div>

                    {data.total > LIMIT && (
                        <div className="flex items-center justify-center gap-4 border-t border-border-2 pt-4">
                            <button
                                onClick={() => setPage((p) => Math.max(1, p - 1))}
                                disabled={page === 1}
                                className="border border-border-2 px-4 py-2 font-mono text-[11px] uppercase tracking-[0.05em] text-fg-2 transition-colors hover:border-primary hover:text-primary disabled:cursor-not-allowed disabled:opacity-40"
                            >
                                {t("ui.prev")}
                            </button>
                            <span className="font-mono text-[11px] uppercase tracking-[0.1em] text-fg-3">
                                {t("ui.page")} {page} / {lastPage}
                            </span>
                            <button
                                onClick={() => setPage((p) => p + 1)}
                                disabled={page >= lastPage}
                                className="border border-border-2 px-4 py-2 font-mono text-[11px] uppercase tracking-[0.05em] text-fg-2 transition-colors hover:border-primary hover:text-primary disabled:cursor-not-allowed disabled:opacity-40"
                            >
                                {t("ui.next")}
                            </button>
                        </div>
                    )}
                </div>
            )}
        </div>
    );
}
