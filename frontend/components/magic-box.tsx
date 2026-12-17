"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { useMutation } from "@tanstack/react-query";
import { useUser } from "@clerk/nextjs";
import { Loader2 } from "lucide-react";
import { api } from "@/lib/api";
import { QuickLook, QuickLookFilm } from "@/components/quick-look";
import { useLanguage } from "@/components/language-provider";
import { useDialogA11y } from "@/hooks/useDialogA11y";
import { cn, localizedOverview, localizedTitle } from "@/lib/utils";
import {
    intentToChips,
    Kbd,
    MagicBoxTitleResults,
    MagicBoxVibeResults,
    TRY_SUGGESTIONS,
    type Chip,
    type SearchIntent,
    type SearchResult,
    type TitleResult,
} from "@/components/magic-box-results";

const OPEN_EVENT = "vb:magic-box";
export const openMagicBox = (mode?: "vibe" | "title") =>
    window.dispatchEvent(new CustomEvent(OPEN_EVENT, { detail: mode ? { mode } : undefined }));

const RECENTS_KEY = "vb_mb_recents";
const MODE_KEY = "vb_mb_mode";
const GUEST_MAX_QUERY = 140;

export function MagicBox({ embedded = false, onClose, initialMode }: {
    embedded?: boolean;
    onClose?: () => void;
    initialMode?: "vibe" | "title";
}) {
    const { isSignedIn } = useUser();
    const { language, t } = useLanguage();
    const router = useRouter();
    const [lowConfidence, setLowConfidence] = useState(false);
    const [degraded, setDegraded] = useState(false);
    const [relaxedFilter, setRelaxedFilter] = useState<string | null>(null);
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
    const inputRef = useRef<HTMLInputElement>(null);

    useEffect(() => {
        try {
            setRecents(JSON.parse(localStorage.getItem(RECENTS_KEY) || "[]"));
            const saved = initialMode ?? localStorage.getItem(MODE_KEY);
            if (saved === "title" || saved === "vibe") setModeState(saved);
        } catch {}
        inputRef.current?.focus();
    }, [initialMode]);

    useEffect(() => {
        if (mode !== "title") return;
        const q = query.trim();
        if (q.length < 2) {
            setTitleResults([]);
            return;
        }
        setTitleSearching(true);
        const h = setTimeout(async () => {
            try {
                const { data: payload } = await api.get(`/api/search/autocomplete?q=${encodeURIComponent(q)}`);
                setTitleResults(Array.isArray(payload) ? payload : payload?.films || []);
                setActive(0);
                setDirectorCard(Array.isArray(payload) ? null : payload?.director || null);
            } catch {
                setTitleResults([]);
                setDirectorCard(null);
            } finally {
                setTitleSearching(false);
            }
        }, 300);
        return () => clearTimeout(h);
    }, [mode, query]);

    const go = useCallback((href: string) => {
        onClose?.();
        router.push(href);
    }, [onClose, router]);
    const openTitleResult = useCallback((r: TitleResult) => go(`/movie/${r.tmdb_id}`), [go]);

    const searchMutation = useMutation({
        mutationFn: async ({ text, cleared }: { text: string; cleared?: string[] }) => {
            const t0 = performance.now();
            const res = isSignedIn
                ? await api.post("/api/search/natural", {
                      query: text,
                      ...(cleared && cleared.length ? { cleared_filters: cleared } : {}),
                      country_code: "ES",
                      watchlist: onlyWatchlist,
                  })
                : await api.post("/api/search/try", { query: text.slice(0, GUEST_MAX_QUERY), country_code: "ES" });
            return { data: res.data, ms: Math.round(performance.now() - t0) };
        },
        onSuccess: ({ data, ms }) => {
            setLowConfidence(Boolean(data.low_confidence));
            setDegraded(Boolean(data.degraded));
            if (data.watchlist_applied) setOnlyWatchlist(true);
            setRelaxedFilter(data.relaxed_filter ?? null);
            setResults(Array.from(new Map((data.results as SearchResult[]).map((r) => [r.movie_id, r])).values()));
            setIntent(data.intent);
            setActive(0);
            setElapsed(ms);
        },
    });

    const runSearch = useCallback(
        (text: string) => {
            if (!text.trim()) return;
            setQuery(text);
            setClearedFilters([]);
            searchMutation.mutate({ text, cleared: [] });
            const next = [text, ...recents.filter((r) => r !== text)].slice(0, 5);
            setRecents(next);
            localStorage.setItem(RECENTS_KEY, JSON.stringify(next));
        },
        [recents, searchMutation]
    );

    const removeChip = (chip: Chip) => {
        if (!intent || chip.clears.length === 0) return;
        const nextCleared = Array.from(new Set([...clearedFilters, ...chip.clears]));
        setClearedFilters(nextCleared);
        searchMutation.mutate({ text: query, cleared: nextCleared });
    };

    const openResult = useCallback((r: SearchResult) => {
        setQuickLook({
            tmdb_id: r.movie_id,
            title: localizedTitle(r, language),
            year: r.year,
            runtime: r.runtime,
            overview: localizedOverview(r, language),
            poster_url: r.poster_path,
            q: r.vectorbox_score,
            contextLine: r.ai_reason || (r.genres || []).slice(0, 3).join(" · ").toLowerCase() || undefined,
        });
    }, [language]);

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
                    className="flex-1 bg-transparent font-mono text-base text-fg placeholder:text-fg-3 focus:outline-none sm:text-[15px]"
                />
                {mode === "vibe" && isSignedIn && (
                    <button
                        type="button"
                        onClick={() => setOnlyWatchlist((v) => !v)}
                        title={t("mb.only_watchlist")}
                        className={cn(
                            "shrink-0 border px-2 py-1 font-display text-[9px] uppercase tracking-[0.1em] transition-colors",
                            onlyWatchlist ? "border-primary bg-primary text-primary-ink" : "border-border-2 text-fg-3 hover:border-fg-3"
                        )}
                    >
                        {t("mb.only_watchlist")}
                    </button>
                )}
                {(mode === "title" ? titleSearching : searchMutation.isPending) ? (
                    <Loader2 className="size-4 animate-spin text-primary" />
                ) : mode === "vibe" && elapsed != null ? (
                    <span className="font-display text-[10px] tracking-[0.1em] text-fg-3">{elapsed}ms</span>
                ) : onClose ? (
                    <Kbd k="esc" />
                ) : null}
            </form>

            {mode === "title" && (
                <MagicBoxTitleResults
                    query={query}
                    searching={titleSearching}
                    directorCard={directorCard}
                    results={titleResults}
                    onSelectDirector={(name) => go(`/director/${encodeURIComponent(name)}`)}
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
                        {TRY_SUGGESTIONS.map((s) => (
                            <button key={s} onClick={() => runSearch(s)} className="border border-border-2 bg-bg-2 px-3 py-2 text-left font-mono text-xs text-fg transition-colors hover:border-primary">
                                “{s}”
                            </button>
                        ))}
                    </div>
                </div>
            )}

            {mode === "vibe" && hasResults && intent && (
                <MagicBoxVibeResults
                    chips={intentToChips(intent)}
                    isSignedIn={isSignedIn}
                    isPending={searchMutation.isPending}
                    degraded={degraded}
                    lowConfidence={lowConfidence}
                    relaxedFilter={relaxedFilter}
                    results={results}
                    active={active}
                    language={language}
                    onRemoveChip={removeChip}
                    onSelectResult={openResult}
                    onHoverResult={setActive}
                    t={t}
                />
            )}

            <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1.5 border-t border-border-2 bg-bg-2 px-4 py-2.5 font-mono text-[10px] text-fg-3">
                <div className="flex items-center gap-3.5" aria-live="polite">
                    {hasMatched && <span>{mode === "title" ? titleResults.length : results.length} {t("mb.matched")}</span>}
                    <span className="hidden md:inline"><Kbd k="↑↓" /> {t("mb.navigate")}</span>
                    <span className="hidden md:inline"><Kbd k="↵" /> {t("mb.select")}</span>
                </div>
                <span>{t("mb.powered")}</span>
            </div>

            <QuickLook film={quickLook} context="magic" onClose={() => setQuickLook(null)} />
        </div>
    );
}

export function MagicBoxModal() {
    const [open, setOpen] = useState(false);
    const [requestedMode, setRequestedMode] = useState<"vibe" | "title" | undefined>();
    const modalRef = useRef<HTMLDivElement>(null);
    const { t } = useLanguage();
    const close = useCallback(() => setOpen(false), []);

    useDialogA11y({ open, onClose: close, containerRef: modalRef });

    useEffect(() => {
        const onKey = (e: KeyboardEvent) => {
            if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); setOpen((o) => !o); }
        };
        const onOpen = (e: Event) => {
            setRequestedMode((e as CustomEvent).detail?.mode);
            setOpen(true);
        };
        window.addEventListener("keydown", onKey);
        window.addEventListener(OPEN_EVENT, onOpen);
        return () => {
            window.removeEventListener("keydown", onKey);
            window.removeEventListener(OPEN_EVENT, onOpen);
        };
    }, []);

    if (!open) return null;
    return (
        <div className="fixed inset-0 z-[70] flex items-start justify-center bg-bg p-0 lg:bg-black/60 lg:p-4 lg:pt-[12vh]" onClick={close}>
            <div
                ref={modalRef}
                role="dialog"
                aria-modal="true"
                aria-label={t("ui.magic_box")}
                className="h-full w-full overflow-y-auto pt-[max(env(safe-area-inset-top),12px)] lg:h-auto lg:max-w-[680px] lg:pt-0"
                onClick={(e) => e.stopPropagation()}
            >
                <MagicBox onClose={close} initialMode={requestedMode} />
            </div>
        </div>
    );
}
