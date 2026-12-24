"use client";

import { useState, useEffect, useCallback, useMemo, useRef } from "react";
import { Wordmark } from "@/components/ui/wordmark";
import { useRouter } from "next/navigation";
import { useAuth } from "@clerk/nextjs";
import { m, AnimatePresence } from "framer-motion";
import dynamic from "next/dynamic";
import Image from "next/image";
import Link from "next/link";
import { getTMDBImageUrl, api } from "@/lib/api";
import { cn, fmtRuntime, fmtScore, genreLabel, localizedOverview, localizedTitle } from "@/lib/utils";
import { QBadge } from "@/components/film-parts";
import type { QuickLookFilm } from "@/components/quick-look";
import { useLanguage } from "@/components/language-provider";
import { AcidError } from "@/components/ui/acid-error";
import {
    GuestForkBanner,
    OnboardingAside,
    OnboardingSearchModal,
    SIGNAL_BUTTONS,
    SIGNAL_REVEALS,
    type OnboardingMovie,
    type Signal,
} from "@/components/onboarding/onboarding-parts";

const QuickLook = dynamic(() => import("@/components/quick-look").then((mod) => mod.QuickLook), { ssr: false });

export default function OnboardingCarouselPage() {
    const { t, language } = useLanguage();
    const router = useRouter();
    const { isSignedIn } = useAuth();

    const [movies, setMovies] = useState<OnboardingMovie[]>([]);
    const [currentIndex, setCurrentIndex] = useState(0);
    const [ratings, setRatings] = useState<Record<number, Signal>>({});
    const [ratedCount, setRatedCount] = useState(0);
    const [completed, setCompleted] = useState(false);
    const [loading, setLoading] = useState(true);
    const [loadFailed, setLoadFailed] = useState(false);
    const [showSelection, setShowSelection] = useState<boolean | null>(null);
    useEffect(() => {
        if (isSignedIn !== undefined) setShowSelection(!isSignedIn && localStorage.getItem("vb_onb_rate") !== "1");
    }, [isSignedIn]);
    const [showPeek, setShowPeek] = useState(false);
    const [showRegistration, setShowRegistration] = useState(false);
    const [direction, setDirection] = useState(1);
    const [searchOpen, setSearchOpen] = useState(false);
    const [searchQuery, setSearchQuery] = useState("");
    const [searchResults, setSearchResults] = useState<OnboardingMovie[]>([]);
    const [searchLoading, setSearchLoading] = useState(false);
    const [isLoadingMore, setIsLoadingMore] = useState(false);
    // Set by an error or an empty page: without it the effect below asks again at once, forever.
    const [moreStopped, setMoreStopped] = useState(false);
    const [saveFailed, setSaveFailed] = useState(false);
    const [page, setPage] = useState(1);
    // Undefined until a film is first opened, so QuickLook is not downloaded before that.
    const [look, setLook] = useState<QuickLookFilm | null>();
    const closeLook = useCallback(() => setLook(null), []);
    const openLook = useCallback(
        (movie: OnboardingMovie) => setLook({ ...movie, poster_url: movie.poster_path, q: movie.vectorbox_score }),
        [],
    );
    const isMounted = useRef(true);

    useEffect(() => {
        isMounted.current = true;
        return () => { isMounted.current = false; };
    }, []);

    useEffect(() => {
        const hydrate = async () => {
            try {
                await api.post("/api/onboarding/init-session");
                if (!isMounted.current) return;
                try {
                    const { data: statusData } = await api.get("/api/onboarding/status");
                    if (isMounted.current) {
                        setRatedCount(statusData.ratings_count || 0);
                        setCompleted(Boolean(statusData.completed));
                    }
                } catch {}
                const { data } = await api.get("/api/onboarding/movies");
                if (isMounted.current) setMovies(data as OnboardingMovie[]);
            } catch (e) {
                console.error("Failed to load onboarding movies:", e);
                if (isMounted.current) setLoadFailed(true);
            } finally {
                if (isMounted.current) setLoading(false);
            }
        };
        hydrate();
    }, []);

    const pendingSaves = useRef(new Map<number, Promise<unknown>>());
    const saveRating = useCallback(async (tmdbId: number, signal: Signal) => {
        const req = api.post("/api/onboarding/rate", { tmdb_id: tmdbId, signal }).then(
            () => setSaveFailed(false),
            async (e) => {
                console.error("Failed to save rating:", e);
                setSaveFailed(true);
                setRatings(({ [tmdbId]: _lost, ...rest }) => rest);
                // The server knows how many it kept; a lost rating must not count towards the 15.
                const { data } = await api.get("/api/onboarding/status").catch(() => ({ data: null }));
                if (data) setRatedCount(data.ratings_count);
            }
        );
        pendingSaves.current.set(tmdbId, req);
        await req;
    }, []);
    const removeRating = useCallback((tmdbId: number) => {
        const prior = pendingSaves.current.get(tmdbId) ?? Promise.resolve();
        const req = prior.then(() => api.delete(`/api/onboarding/rate/${tmdbId}`)).catch((e) => console.error("Failed to undo rating:", e));
        pendingSaves.current.set(tmdbId, req);
    }, []);

    const applyRating = useCallback(
        (tmdbId: number, signal: Signal) => {
            const newCount = tmdbId in ratings ? ratedCount : ratedCount + 1;
            setRatings((prev) => ({ ...prev, [tmdbId]: signal }));
            setRatedCount(newCount);
            saveRating(tmdbId, signal);
            if (newCount === 10) setShowPeek(true);
            if (newCount >= 15) {
                setCompleted(true);
                if (!showRegistration) setShowRegistration(true);
            }
        },
        [ratings, ratedCount, saveRating, showRegistration]
    );

    const handleRate = useCallback(
        (signal: Signal) => {
            if (currentIndex >= movies.length) return;
            setDirection(1);
            applyRating(movies[currentIndex].tmdb_id, signal);
            setCurrentIndex((i) => i + 1);
        },
        [currentIndex, movies, applyRating]
    );

    const handleSkip = useCallback(() => {
        setDirection(1);
        setCurrentIndex((prev) => (prev >= movies.length ? prev : prev + 1));
    }, [movies.length]);

    const handleUndo = useCallback(() => {
        if (currentIndex <= 0) return;
        const prevIndex = currentIndex - 1;
        const prevMovie = movies[prevIndex];
        const wasRated = prevMovie.tmdb_id in ratings;
        const nextRatings = { ...ratings };
        delete nextRatings[prevMovie.tmdb_id];
        if (wasRated) removeRating(prevMovie.tmdb_id);
        setDirection(-1);
        setCurrentIndex(prevIndex);
        setRatings(nextRatings);
        if (wasRated) setRatedCount((c) => c - 1);
    }, [currentIndex, movies, ratings, removeRating]);

    const loadMoreMovies = useCallback(async () => {
        setIsLoadingMore(true);
        const nextPage = page + 1;
        try {
            let avoided: string[] = [];
            try {
                avoided = JSON.parse(localStorage.getItem("vb_guest_tags:v1") || "{}").avoided || [];
            } catch { /* corrupt tags - load without them */ }
            const { data: newMovies } = await api.get<OnboardingMovie[]>("/api/onboarding/movies", {
                params: {
                    page: nextPage,
                    exclude_ids: movies.map((m) => m.tmdb_id).join(","),
                    ...(avoided.length > 0 ? { avoided_tags: avoided.join(",") } : {}),
                },
            });
            setMovies((prev) => [...prev, ...newMovies]);
            setPage(nextPage);
            if (newMovies.length === 0) setMoreStopped(true);
        } catch (e) {
            console.error("Failed to load more movies:", e);
            setMoreStopped(true);
        } finally {
            setIsLoadingMore(false);
        }
    }, [movies, page]);

    useEffect(() => {
        if (movies.length > 0 && currentIndex >= movies.length - 3 && !isLoadingMore && !moreStopped) loadMoreMovies();
    }, [currentIndex, movies.length, isLoadingMore, moreStopped, loadMoreMovies]);

    const openSearch = useCallback(() => setSearchOpen(true), []);
    const closeSearch = useCallback(() => {
        setSearchOpen(false);
        setSearchQuery("");
        setSearchResults([]);
    }, []);

    const handleSearchRate = useCallback(
        (movie: OnboardingMovie, signal: Signal) => {
            applyRating(movie.tmdb_id, signal);
            closeSearch();
        },
        [applyRating, closeSearch]
    );

    useEffect(() => {
        if (searchQuery.trim().length < 2) {
            setSearchResults([]);
            return;
        }
        let cancelled = false;
        setSearchLoading(true);
        const timer = setTimeout(async () => {
            try {
                const { data } = await api.get<OnboardingMovie[]>("/api/onboarding/search", { params: { q: searchQuery } });
                if (!cancelled) setSearchResults(data);
            } catch (e) {
                if (!cancelled) setSearchResults([]);
                console.error("Search failed:", e);
            } finally {
                if (!cancelled) setSearchLoading(false);
            }
        }, 300);
        return () => {
            cancelled = true;
            clearTimeout(timer);
        };
    }, [searchQuery]);

    const handlersRef = useRef({ handleRate, handleSkip, handleUndo, openSearch, closeSearch, searchOpen, showSelection, looking: !!look });
    useEffect(() => {
        handlersRef.current = { handleRate, handleSkip, handleUndo, openSearch, closeSearch, searchOpen, showSelection, looking: !!look };
    });
    useEffect(() => {
        const handler = (e: KeyboardEvent) => {
            const target = e.target;
            const h = handlersRef.current;
            // The rating keys must not act on a card while another film is being read.
            if (h.showSelection || h.looking) return;
            if (h.searchOpen) {
                if (e.key === "Escape") { e.preventDefault(); h.closeSearch(); }
                return;
            }
            if (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement) return;
            if (e.key === "1") h.handleRate("negative");
            else if (e.key === "2") h.handleRate("neutral");
            else if (e.key === "3") h.handleRate("positive");
            else if (e.key === "4") h.handleRate("favorite");
            else if (e.key === " ") { e.preventDefault(); h.handleSkip(); }
            else if (e.key === "ArrowLeft") h.handleUndo();
            else if (e.key === "/") { e.preventDefault(); h.openSearch(); }
        };
        window.addEventListener("keydown", handler);
        return () => window.removeEventListener("keydown", handler);
    }, []);

    const handleSaveProfile = () => router.push("/login?migrate=true");
    const currentMovie = currentIndex < movies.length ? movies[currentIndex] : null;
    const progress = movies.length > 0 ? Math.min((ratedCount / 15) * 100, 100) : 0;
    const jailed =
        Boolean(isSignedIn) && !completed && ratedCount < 15 &&
        typeof window !== "undefined" && localStorage.getItem("vb_skip_onboarding") !== "true";
    const coldStart = !isSignedIn || jailed;

    const signalChips = useMemo(() => {
        const counts: Record<string, number> = {};
        for (const [idStr, signal] of Object.entries(ratings)) {
            if (signal === "negative") continue;
            const mv = movies.find((mm) => mm.tmdb_id === Number(idStr));
            for (const g of mv?.genres ?? []) counts[g] = (counts[g] || 0) + 1;
        }
        const revealed = SIGNAL_REVEALS.filter((th) => ratedCount >= th).length;
        return Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, revealed).map(([g]) => g.toLowerCase());
    }, [ratings, movies, ratedCount]);

    if (loading || showSelection === null) {
        return (
            <div className="flex min-h-screen items-center justify-center bg-bg">
                <div className="space-y-4 text-center">
                    <div className="mx-auto size-8 animate-spin border-2 border-primary border-t-transparent" />
                    <p className="font-mono text-xs uppercase tracking-widest text-fg-3">{t("gonb.loading_films")}</p>
                </div>
            </div>
        );
    }

    if (showSelection) {
        return (
            <main className="flex min-h-screen flex-col items-center justify-center bg-bg p-4 text-fg">
                <div className="w-full max-w-lg space-y-6">
                    <div>
                        <p className="eyebrow mb-2 text-primary">{t("gonb.sel_eyebrow")}</p>
                        <h1 className="font-display text-3xl uppercase tracking-[-0.02em] md:text-4xl">{t("gonb.sel_title")}</h1>
                    </div>
                    {[
                        {
                            title: t("gonb.sel_feed"),
                            sub: t("gonb.sel_feed_sub"),
                            cls: "border border-border-2 hover:border-primary text-fg group-hover:text-primary",
                            onClick: () => router.push("/explore"),
                        },
                        {
                            title: t("gonb.sel_rate"),
                            sub: t("gonb.sel_rate_sub"),
                            cls: "border-2 border-primary shadow-acid text-primary transition-transform hover:-translate-x-px hover:-translate-y-px",
                            onClick: () => { localStorage.setItem("vb_onb_rate", "1"); router.push("/onboarding/tags"); },
                        },
                    ].map((opt) => (
                        <button key={opt.title} onClick={opt.onClick} className={cn("group block w-full bg-bg-2 p-5 text-left transition-colors", opt.cls)}>
                            <div className="flex items-center justify-between">
                                <span className="font-display text-lg uppercase tracking-tight">{opt.title}</span>
                                <span className="font-display text-lg">→</span>
                            </div>
                            <p className="mt-1.5 font-mono text-[11px] leading-relaxed text-fg-3">{opt.sub}</p>
                        </button>
                    ))}
                </div>
            </main>
        );
    }

    if (loadFailed && movies.length === 0) {
        return (
            <div className="flex min-h-screen items-center justify-center bg-bg p-4">
                <AcidError onRetry={() => window.location.reload()} className="max-w-2xl" />
            </div>
        );
    }

    const runtimeStr = currentMovie ? fmtRuntime(currentMovie.runtime) : null;

    return (
        <div className="relative min-h-screen bg-bg text-fg">
            <header className="relative z-20 border-b border-border-2 px-4 py-3">
                <div className="mx-auto flex max-w-7xl items-center justify-between">
                    <div className="flex items-baseline gap-3">
                        <div className="font-display text-lg uppercase tracking-tight"><Link href="/"><Wordmark /></Link></div>
                        <h1 className="sr-only">{t("gonb.coldstart")}</h1>
                        <span className="hidden font-mono text-[10px] uppercase tracking-[0.18em] text-fg-3 sm:inline">
                            {isSignedIn ? t("gonb.session") : `${t("gonb.guest_session")} · ${t("gonb.coldstart")}`}
                        </span>
                    </div>
                    <div className="flex items-center gap-3">
                        {isSignedIn ? (
                            <>
                                <Link href="/import" className="border border-border-2 px-3 py-1.5 font-mono text-[11px] uppercase tracking-wider text-fg-2 transition-colors hover:border-primary hover:text-primary">
                                    {t("gonb.import_lb")}
                                </Link>
                                {jailed ? (
                                    <span className="font-mono text-[11px] uppercase text-fg-3">
                                        {t("gonb.rated")} <span className="text-primary">{ratedCount}</span> / 15
                                    </span>
                                ) : (
                                    <button onClick={() => router.push("/feed?onboarding_complete=true")} className="border border-border-2 px-3 py-1.5 font-mono text-[11px] uppercase tracking-wider text-fg-2 transition-colors hover:border-primary hover:text-primary">
                                        {t("gonb.back_to_feed")}
                                    </button>
                                )}
                            </>
                        ) : (
                            <>
                                <span className={cn("font-mono text-[11px] uppercase text-fg-3", ratedCount >= 15 && "hidden sm:inline")}>
                                    {t("gonb.film")} {currentIndex + 1} · {t("gonb.rated")} <span className="text-primary">{Math.min(ratedCount, 15)}</span> / 15
                                </span>
                                {ratedCount >= 15 && (
                                    <>
                                        <button onClick={() => router.push("/explore?onboarding_complete=true")} className="border border-primary px-3 py-1.5 font-mono text-[11px] font-bold uppercase tracking-wider text-primary transition-colors hover:bg-primary hover:text-primary-ink">
                                            {t("gonb.view_explore")}
                                        </button>
                                        <button onClick={handleSaveProfile} className="bg-primary px-3 py-1.5 font-display text-[11px] font-bold uppercase tracking-wider text-primary-ink">
                                            {t("gonb.save_profile")}
                                        </button>
                                    </>
                                )}
                            </>
                        )}
                    </div>
                </div>
            </header>

            <main className="relative z-10 mx-auto grid max-w-7xl grid-cols-1 gap-8 px-4 py-4 md:py-8 wide:grid-cols-[1fr_340px]">
                <div>
                    <div className="mb-4 space-y-2.5 lg:hidden">
                        {coldStart && (
                            <div>
                                <div className="mb-1 flex items-baseline justify-between font-display text-[10px] uppercase tracking-[0.15em] text-fg-3">
                                    <span>{t("gonb.start")}</span>
                                    <span className="text-primary">{t("gonb.unlock_15")}</span>
                                </div>
                                <div className="h-1.5 border border-border-2 bg-bg-3">
                                    <div className="h-full bg-primary transition-[width] duration-300" style={{ width: `${progress}%` }} />
                                </div>
                            </div>
                        )}
                        {signalChips.length > 0 && (
                            <div className="flex flex-wrap gap-1.5">
                                {signalChips.slice(0, 4).map((g) => <span key={g} className="chip accent">{g}</span>)}
                            </div>
                        )}
                    </div>

                    <button onClick={openSearch} className="mb-3.5 flex w-full items-center gap-3 border border-border-2 bg-bg-2 px-4 py-2.5 font-mono text-xs text-fg-3 transition-colors hover:border-primary md:mb-5 md:py-3">
                        <span className="text-primary">⌕</span>
                        <span className="flex-1 truncate text-left">{t("gonb.primer")}</span>
                        <kbd className="border border-border-2 bg-bg-3 px-1.5 py-0.5 font-display text-[10px] text-fg-2">/</kbd>
                    </button>

                    {saveFailed && (
                        <p role="alert" className="mb-3.5 border border-danger/60 px-4 py-2.5 font-mono text-xs text-danger">{t("ui.action_failed")}</p>
                    )}

                    {currentMovie ? (
                        <>
                            <div className="flex flex-row gap-3.5 border border-border-2 bg-bg-2 p-3.5 md:gap-6 md:p-5">
                                <div className="w-[104px] shrink-0 md:w-[180px]">
                                    <AnimatePresence mode="wait" custom={direction}>
                                        <m.div
                                            key={currentMovie.tmdb_id}
                                            custom={direction}
                                            initial={{ opacity: 0, x: direction * 60 }}
                                            animate={{ opacity: 1, x: 0 }}
                                            exit={{ opacity: 0, x: direction * -60 }}
                                            transition={{ duration: 0.25 }}
                                            className="poster-art relative aspect-[2/3] w-full overflow-hidden border border-border-2"
                                        >
                                            {currentMovie.poster_path ? (
                                                <Image src={getTMDBImageUrl(currentMovie.poster_path, "w500")} alt="" fill sizes="(max-width: 768px) 104px, 180px" className="object-cover" priority />
                                            ) : (
                                                <div className="flex size-full items-center justify-center font-display text-3xl tracking-[0.1em] text-fg/5">VBX</div>
                                            )}
                                            <QBadge score={currentMovie.vectorbox_score} />
                                            {/* The title is the keyboard's way in; this one is for the pointer. */}
                                            <button
                                                type="button"
                                                tabIndex={-1}
                                                aria-hidden
                                                onClick={() => openLook(currentMovie)}
                                                className="absolute inset-0 z-10 border-2 border-transparent transition-colors hover:border-primary"
                                            />
                                        </m.div>
                                    </AnimatePresence>
                                </div>

                                <div className="min-w-0 flex-1">
                                    <AnimatePresence mode="wait">
                                        <m.div key={currentMovie.tmdb_id} initial={{ opacity: 0, y: 10 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -10 }} transition={{ duration: 0.2 }} className="space-y-2 md:space-y-3.5">
                                            <div>
                                                <h2 className="font-display text-lg uppercase leading-tight tracking-[-0.01em] text-fg md:text-3xl">
                                                    <button type="button" aria-haspopup="dialog" onClick={() => openLook(currentMovie)} className="text-left uppercase transition-colors hover:text-primary">
                                                        {localizedTitle(currentMovie, language)}
                                                    </button>
                                                </h2>
                                                <div className="mt-1.5 flex items-center gap-3 font-mono text-xs text-fg-3 md:mt-2">
                                                    {currentMovie.year && <span>{currentMovie.year}</span>}
                                                    {runtimeStr && <span>{runtimeStr}</span>}
                                                    {!!currentMovie.vote_average && (
                                                        <span className="text-fg-2">{fmtScore(currentMovie.vote_average, 10, language)} TMDB</span>
                                                    )}
                                                </div>
                                            </div>
                                            {currentMovie.genres && currentMovie.genres.length > 0 && (
                                                <div className="flex flex-wrap gap-1.5">
                                                    {currentMovie.genres.map((g) => <span key={g} className="chip">{genreLabel(g, t)}</span>)}
                                                </div>
                                            )}
                                            {localizedOverview(currentMovie, language) && (
                                                <p className="line-clamp-2 font-mono text-xs leading-relaxed text-fg-2 md:line-clamp-4 md:text-sm">{localizedOverview(currentMovie, language)}</p>
                                            )}
                                        </m.div>
                                    </AnimatePresence>
                                </div>
                            </div>

                            <div className="mt-4 space-y-3">
                                <div className="grid grid-cols-2 gap-2.5 md:grid-cols-4">
                                    {SIGNAL_BUTTONS.map(({ signal, key, icon, label, sub, border, hover, fav }) => (
                                        <button
                                            key={signal}
                                            onClick={() => handleRate(signal)}
                                            className={cn(
                                                "flex flex-row items-center gap-2 border border-border-2 border-l-[3px] px-3 py-2.5 text-left font-mono transition-colors md:flex-col md:items-start md:gap-2.5 md:px-4 md:py-5",
                                                border,
                                                hover,
                                                fav && "bg-primary/[0.05]"
                                            )}
                                        >
                                            <span className="flex size-6 shrink-0 items-center justify-center border border-border-2 font-display text-base leading-none text-fg-3 md:size-8 md:text-2xl">
                                                <span className="md:hidden">{icon}</span>
                                                <span className="hidden md:inline">{key}</span>
                                            </span>
                                            <span className="block text-xs leading-none text-fg md:text-sm">
                                                {t(label)}{fav && <span className="text-primary"> ★</span>}
                                            </span>
                                            <span className="hidden text-[11px] text-fg-3 md:block">{t(sub)}</span>
                                        </button>
                                    ))}
                                </div>

                                <div className="mt-2 flex items-center justify-between gap-2">
                                    <button onClick={handleSkip} className="flex items-center gap-2 border border-dashed border-border-2 px-4 py-2 font-mono text-xs text-fg-3 transition-colors hover:border-fg-3 hover:text-fg-2">
                                        {t("gonb.havent_seen")}
                                        <span className="text-[10px] uppercase opacity-60">{t("gonb.doesnt_count")}</span>
                                    </button>
                                    <div className="flex gap-2">
                                        <button onClick={handleUndo} disabled={currentIndex <= 0} className="flex items-center gap-1 border border-border-2 px-3 py-2 font-mono text-xs text-fg-3 transition-colors hover:border-fg-3 hover:text-fg-2 disabled:cursor-not-allowed disabled:opacity-30">
                                            {t("gonb.undo")}
                                        </button>
                                        <button onClick={openSearch} className="flex items-center gap-1 border border-border-2 px-3 py-2 font-mono text-xs text-fg-3 transition-colors hover:border-fg-3 hover:text-fg-2">
                                            <span className="text-[11px] opacity-60">/</span> {t("gonb.search")}
                                        </button>
                                    </div>
                                </div>

                                {isLoadingMore && currentIndex >= movies.length - 1 && (
                                    <div className="mt-4 animate-pulse text-center font-mono text-xs text-fg-3">{t("gonb.loading_more")}</div>
                                )}

                                <div className="hidden items-center justify-center gap-4 font-mono text-[10px] uppercase text-fg-3 md:flex">
                                    {SIGNAL_BUTTONS.map((b) => <span key={b.key}>{b.key} · {t(b.label)}</span>)}
                                    <span>{t("gonb.kbd_space_skip")}</span>
                                    <span>{t("gonb.kbd_undo")}</span>
                                    <span>{t("gonb.kbd_search")}</span>
                                </div>
                            </div>
                        </>
                    ) : (
                        <div className="space-y-6 py-20 text-center">
                            {ratedCount < 15 ? moreStopped ? (
                                <AcidError onRetry={() => setMoreStopped(false)} />
                            ) : (
                                <div className="animate-pulse font-mono text-sm text-fg-3">{t("gonb.loading_more")}</div>
                            ) : (
                                <>
                                    <p className="font-display text-4xl text-primary">✓</p>
                                    <h2 className="font-display text-2xl uppercase tracking-tight">
                                        {t("gonb.all_rated_1")} <span className="text-primary">{t("gonb.all_rated_2")}</span>
                                    </h2>
                                    <p className="font-mono text-sm text-fg-3">{t("gonb.profile_ready_note")}</p>
                                    <button onClick={handleSaveProfile} className="bg-primary px-8 py-3 font-display text-sm font-bold uppercase tracking-wider text-primary-ink">
                                        {t("gonb.save_profile")}
                                    </button>
                                </>
                            )}
                        </div>
                    )}

                    <AnimatePresence>
                        {!isSignedIn && showPeek && ratedCount >= 10 && ratedCount < 15 && (
                            <m.div initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -10 }} className="mt-8 border border-primary/40 bg-bg-2 p-4">
                                <div className="flex items-center justify-between">
                                    <div className="space-y-1">
                                        <p className="font-display text-xs uppercase tracking-wider text-primary">{t("gonb.peek_title")}</p>
                                        <p className="font-mono text-[11px] text-fg-3">{t("gonb.peek_note")}</p>
                                    </div>
                                    <button onClick={() => setShowPeek(false)} className="font-mono text-[11px] uppercase text-fg-3 transition-colors hover:text-fg-2">
                                        {t("gonb.dismiss")}
                                    </button>
                                </div>
                            </m.div>
                        )}
                    </AnimatePresence>

                    <AnimatePresence>
                        {!isSignedIn && showRegistration && ratedCount >= 15 && currentMovie && (
                            <GuestForkBanner
                                ratedCount={ratedCount}
                                onCreateAccount={() => router.push("/register")}
                                onSignIn={handleSaveProfile}
                                onGuestExplore={() => router.push("/explore?onboarding_complete=true")}
                                onDismiss={() => setShowRegistration(false)}
                                t={t}
                            />
                        )}
                    </AnimatePresence>
                </div>

                <OnboardingAside ratings={ratings} movies={movies} ratedCount={ratedCount} signalChips={signalChips} coldStart={coldStart} progress={progress} t={t} />
            </main>

            <OnboardingSearchModal
                open={searchOpen}
                query={searchQuery}
                setQuery={setSearchQuery}
                loading={searchLoading}
                results={searchResults}
                ratings={ratings}
                onClose={closeSearch}
                onRate={handleSearchRate}
                onLook={openLook}
                t={t}
            />

            {look !== undefined && <QuickLook film={look} onClose={closeLook} />}
        </div>
    );
}
