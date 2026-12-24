"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { useMutation } from "@tanstack/react-query";
import { useUser } from "@clerk/nextjs";
import { isAxiosError } from "axios";
import { Loader2 } from "lucide-react";
import { api } from "@/lib/api";
import { QuickLook, QuickLookFilm } from "@/components/quick-look";
import { useLanguage } from "@/components/language-provider";
import { cn } from "@/lib/utils";
import {
    intentToChips,
    Kbd,
    MagicBoxTitleResults,
    MagicBoxVibeResults,
    searchToQuickLook,
    type Chip,
    type SearchIntent,
    type SearchResult,
    type TitleResult,
} from "@/components/magic-box-results";
import { useSuggestionKeys } from "@/hooks/useSuggestionKeys";

const RECENTS_KEY = "vb_mb_recents";
const MODE_KEY = "vb_mb_mode";
const GUEST_MAX_QUERY = 140;

export function MagicBox({ embedded = false, onClose, initialQuery }: {
    embedded?: boolean;
    onClose?: () => void;
    initialQuery?: string;
}) {
    const { isSignedIn } = useUser();
    const suggestions = useSuggestionKeys();
    const { language, t } = useLanguage();
    const router = useRouter();
    const [lowConfidence, setLowConfidence] = useState(false);
    const [degraded, setDegraded] = useState(false);
    const [relaxedFilter, setRelaxedFilter] = useState<string | null>(null);
    const [hiddenWatched, setHiddenWatched] = useState(0);
    const [query, setQuery] = useState("");
    const [results, setResults] = useState<SearchResult[]>([]);
    const [intent, setIntent] = useState<SearchIntent | null>(null);
    const [active, setActive] = useState(0);
    const [elapsed, setElapsed] = useState<number | null>(null);
    const [recents, setRecents] = useState<string[]>([]);
    const [quickLook, setQuickLook] = useState<QuickLookFilm | null>(null);
    const [onlyWatchlist, setOnlyWatchlist] = useState(false);
    const [clearedFilters, setClearedFilters] = useState<string[]>([]);
    const [mode, setModeState] = useState<"vibe" | "title">("vibe");
    const setMode = useCallback((m: "vibe" | "title") => {
        setModeState(m);
        try { localStorage.setItem(MODE_KEY, m); } catch {}
    }, []);
    const [titleResults, setTitleResults] = useState<TitleResult[]>([]);
    const [directorCard, setDirectorCard] = useState<{ name: string; film_count: number; profile_path?: string | null } | null>(null);
    const [titleSearching, setTitleSearching] = useState(false);
    const [titleFailed, setTitleFailed] = useState(false);
    const inputRef = useRef<HTMLInputElement>(null);

    useEffect(() => {
        try {
            setRecents(JSON.parse(localStorage.getItem(RECENTS_KEY) || "[]"));
            const saved = localStorage.getItem(MODE_KEY);
            if (saved === "title" || saved === "vibe") setModeState(saved);
        } catch {}
        inputRef.current?.focus();
    }, []);

    useEffect(() => {
        if (mode !== "title") return;
        const q = query.trim();
        setTitleFailed(false);
        if (q.length < 2) {
            setTitleResults([]);
            setDirectorCard(null);
            setTitleSearching(false);
            return;
        }
        let stale = false; // an older, slower answer must not replace the current one
        setTitleSearching(true);
        const h = setTimeout(async () => {
            try {
                const { data: payload } = await api.get(`/api/search/autocomplete?q=${encodeURIComponent(q)}`);
                if (stale) return;
                setTitleResults(Array.isArray(payload) ? payload : payload?.films || []);
                setActive(0);
                setDirectorCard(Array.isArray(payload) ? null : payload?.director || null);
            } catch {
                if (stale) return;
                setTitleResults([]);
                setDirectorCard(null);
                setTitleFailed(true);
            } finally {
                if (!stale) setTitleSearching(false);
            }
        }, 300);
        return () => {
            stale = true;
            clearTimeout(h);
        };
    }, [mode, query]);

    const go = useCallback((href: string) => {
        onClose?.();
        router.push(href);
    }, [onClose, router]);
    // QuickLook, not /movie/<id>: that page asks for an account.
    const openTitleResult = useCallback((r: TitleResult) => setQuickLook({
        tmdb_id: r.tmdb_id,
        title: r.title,
        title_es: r.title_es,
        year: r.year,
        overview: r.overview || undefined,
        poster_url: r.poster_path,
    }), []);
    const closeQuickLook = useCallback(() => setQuickLook(null), []);

    // QuickLook links to other pages, and the modal would stay on top of them.
    const pathname = usePathname();
    const openedOn = useRef(pathname);
    useEffect(() => {
        if (pathname !== openedOn.current) onClose?.();
    }, [pathname, onClose]);

    const searchMutation = useMutation({
        mutationFn: async ({ text, cleared, watched }: { text: string; cleared?: string[]; watched?: boolean }) => {
            const t0 = performance.now();
            const res = isSignedIn
                ? await api.post("/api/search/natural", {
                      query: text,
                      ...(cleared && cleared.length ? { cleared_filters: cleared } : {}),
                      country_code: "ES",
                      watchlist: onlyWatchlist,
                      include_watched: Boolean(watched),
                  })
                : await api.post("/api/search/try", { query: text.slice(0, GUEST_MAX_QUERY), country_code: "ES" });
            return { data: res.data, ms: Math.round(performance.now() - t0) };
        },
        onSuccess: ({ data, ms }) => {
            setLowConfidence(Boolean(data.low_confidence));
            setDegraded(Boolean(data.degraded));
            if (data.watchlist_applied) setOnlyWatchlist(true);
            setRelaxedFilter(data.relaxed_filter ?? null);
            setHiddenWatched(data.hidden_watched ?? 0);
            setResults(Array.from(new Map((data.results as SearchResult[]).map((r) => [r.movie_id, r])).values()));
            setIntent(data.intent);
            setActive(0);
            setElapsed(ms);
        },
    });

    const { mutate } = searchMutation;
    const runSearch = useCallback(
        (text: string) => {
            if (!text.trim()) return;
            setQuery(text);
            setClearedFilters([]);
            mutate({ text, cleared: [] });
            setRecents((prev) => {
                const next = [text, ...prev.filter((r) => r !== text)].slice(0, 5);
                localStorage.setItem(RECENTS_KEY, JSON.stringify(next));
                return next;
            });
        },
        [mutate]
    );

    // After the effect that reads the saved searches and mode, so it adds to them.
    useEffect(() => {
        if (!initialQuery) return;
        setModeState("vibe");
        runSearch(initialQuery);
    }, [initialQuery, runSearch]);

    // What was searched, not what is being typed now.
    const searched = searchMutation.variables?.text ?? "";
    const showingWatched = Boolean(searchMutation.variables?.watched);

    const removeChip = (chip: Chip) => {
        if (!intent || chip.clears.length === 0) return;
        const nextCleared = Array.from(new Set([...clearedFilters, ...chip.clears]));
        setClearedFilters(nextCleared);
        searchMutation.mutate({ text: searched, cleared: nextCleared, watched: showingWatched });
    };
    const openResult = useCallback(
        (r: SearchResult) => setQuickLook(searchToQuickLook(r, searched)),
        [searched],
    );

    useEffect(() => {
        if (quickLook) return;
        const onDocKey = (e: KeyboardEvent) => {
            if (!["ArrowDown", "ArrowUp", "Enter"].includes(e.key)) return;
            const list = mode === "title" ? titleResults : results;
            if (!list.length) return;
            const target = e.target as HTMLElement | null;
            const inInput = target === inputRef.current || target === document.body;
            if (e.key === "ArrowDown") { e.preventDefault(); setActive((a) => Math.min(a + 1, list.length - 1)); }
            else if (e.key === "ArrowUp") { e.preventDefault(); setActive((a) => Math.max(a - 1, 0)); }
            else if (e.key === "Enter" && inInput && list[active]) {
                e.preventDefault();
                if (mode === "title") openTitleResult(list[active] as TitleResult);
                else openResult(list[active] as SearchResult);
            }
        };
        window.addEventListener("keydown", onDocKey);
        return () => window.removeEventListener("keydown", onDocKey);
    }, [quickLook, mode, titleResults, results, active, openTitleResult, openResult]);

    const hasResults = intent !== null;
    const searchLimited = mode === "vibe" && isAxiosError(searchMutation.error) && searchMutation.error.response?.status === 429;
    const hasMatched = mode === "title" ? titleResults.length > 0 : hasResults;

    return (
        <div className={cn("flex w-full flex-col border-2 border-primary bg-bg font-mono", !embedded && "shadow-acid-primary")}>
            <div className="flex border-b-2 border-border-2">
                {(["vibe", "title"] as const).map((mo) => (
                    <button
                        key={mo}
                        type="button"
                        onClick={() => { setMode(mo); inputRef.current?.focus(); }}
                        aria-pressed={mode === mo}
                        className={cn(
                            "flex flex-1 items-center justify-center gap-2 border-b-2 py-3 font-mono text-[11px] uppercase tracking-[0.1em] transition-colors sm:py-2.5",
                            mode === mo ? "-mb-0.5 border-primary bg-bg-2 font-bold text-primary" : "-mb-0.5 border-transparent text-fg-3 hover:text-fg"
                        )}
                    >
                        <span aria-hidden>{mo === "title" ? "⌕" : "◐"}</span>
                        {t(mo === "vibe" ? "mb.mode_vibe" : "mb.mode_title")}
                    </button>
                ))}
            </div>

            <form
                onSubmit={(e) => {
                    e.preventDefault();
                    if (mode === "title") { if (titleResults[0]) openTitleResult(titleResults[0]); return; }
                    runSearch(query);
                }}
                className="flex items-center gap-2.5 border-b border-border-2 px-4 py-3.5 transition-colors focus-within:border-b-primary focus-within:bg-bg-2/40"
            >
                <span aria-hidden className="font-display text-lg text-primary">{mode === "title" ? "⌕" : "◐"}</span>
                <input
                    ref={inputRef}
                    value={query}
                    onChange={(e) => setQuery(e.target.value)}
                    aria-label={t("ui.mb_search_label")}
                    placeholder={t(mode === "title" ? "mb.title_placeholder" : "mobile.placeholder")}
                    className="min-w-0 flex-1 bg-transparent font-mono text-base text-fg placeholder:text-fg-3 focus:outline-none sm:text-[15px]"
                />
                {mode === "vibe" && isSignedIn && (
                    <button
                        type="button"
                        onClick={() => setOnlyWatchlist((v) => !v)}
                        aria-pressed={onlyWatchlist}
                        title={t("mb.only_watchlist")}
                        className={cn(
                            "shrink-0 border px-2 py-1 font-display text-[10px] uppercase tracking-[0.1em] transition-colors",
                            onlyWatchlist ? "border-primary bg-primary text-primary-ink" : "border-border-2 text-fg-3 hover:border-fg-3"
                        )}
                    >
                        {t("mb.only_watchlist")}
                    </button>
                )}
                {(mode === "title" ? titleSearching : searchMutation.isPending) ? (
                    <Loader2 className="size-4 animate-spin text-primary" />
                ) : mode === "vibe" && elapsed != null ? (
                    <span className="hidden font-display text-[11px] tracking-[0.1em] text-fg-3 sm:inline">{elapsed}ms</span>
                ) : onClose ? (
                    <Kbd k="esc" />
                ) : null}
            </form>

            {(mode === "title" ? titleFailed : searchMutation.isError) && (
                <p role="alert" className="border-b border-danger px-4 py-2.5 font-mono text-[11px] text-danger">
                    {t(searchLimited ? "mb.rate_limited" : "mb.search_failed")}
                </p>
            )}

            {mode === "title" && !titleFailed && (
                <MagicBoxTitleResults
                    query={query}
                    searching={titleSearching}
                    directorCard={directorCard}
                    results={titleResults}
                    language={language}
                    // The director's page asks for an account.
                    onSelectDirector={isSignedIn ? (name) => go(`/director/${encodeURIComponent(name)}`) : undefined}
                    onSelectFilm={openTitleResult}
                    t={t}
                />
            )}

            {mode === "vibe" && !hasResults && !searchMutation.isPending && (
                <div className="px-4 py-3.5">
                    {recents.length > 0 && (
                        <>
                            <div className="eyebrow mb-2">{t("mb.recent")}</div>
                            <div className="mb-3.5 flex flex-col">
                                {recents.map((r, i) => (
                                    <button key={r} onClick={() => runSearch(r)} className={cn("flex items-center gap-2 py-1.5 text-left", i > 0 && "border-t border-dashed border-border-2")}>
                                        <span className="font-display text-[11px] text-fg-3">↻</span>
                                        <span className="flex-1 font-mono text-xs text-fg-2">{r}</span>
                                    </button>
                                ))}
                            </div>
                        </>
                    )}
                    <div className="eyebrow mb-2">{t("mb.try_")}</div>
                    <div className="flex flex-col gap-1.5">
                        {suggestions.map((key) => t(key)).map((s) => (
                            <button key={s} onClick={() => runSearch(s)} className="border border-border-2 bg-bg-2 px-3 py-2 text-left font-mono text-xs text-fg transition-colors hover:border-primary">
                                “{s}”
                            </button>
                        ))}
                    </div>
                </div>
            )}

            {mode === "vibe" && hasResults && intent && (
                <MagicBoxVibeResults
                    chips={intentToChips(intent, language, t)}
                    isSignedIn={isSignedIn}
                    isPending={searchMutation.isPending}
                    degraded={degraded}
                    lowConfidence={lowConfidence}
                    relaxedFilter={relaxedFilter}
                    notApplied={intent.not_applied ?? []}
                    hiddenWatched={hiddenWatched}
                    showingWatched={showingWatched}
                    onToggleWatched={() => mutate({ text: searched, cleared: clearedFilters, watched: !showingWatched })}
                    results={results}
                    active={active}
                    language={language}
                    onRemoveChip={removeChip}
                    onSelectResult={openResult}
                    onHoverResult={setActive}
                    t={t}
                />
            )}

            <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1.5 border-t border-border-2 bg-bg-2 px-4 py-2.5 font-mono text-[11px] text-fg-3">
                <div className="flex items-center gap-3.5" aria-live="polite">
                    {hasMatched && <span>{mode === "title" ? titleResults.length : results.length} {t("mb.matched")}</span>}
                    <span className="hidden md:inline"><Kbd k="↑↓" /> {t("mb.navigate")}</span>
                    <span className="hidden md:inline"><Kbd k="↵" /> {t("mb.select")}</span>
                </div>
                <span>{t("mb.powered")}</span>
            </div>

            <QuickLook film={quickLook} onClose={closeQuickLook} />
        </div>
    );
}
