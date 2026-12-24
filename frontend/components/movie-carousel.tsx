"use client";

import { m, AnimatePresence } from "framer-motion";
import { getWildcardRecommendation, getHiddenGemsRecommendation, rejectMovie, markWatched, rerollCluster, type FeedItem } from "@/lib/api";
import { RefreshCw, ChevronLeft, ChevronRight, ChevronDown } from "lucide-react";
import { useRef, useState, useEffect, useCallback } from "react";
import { MovieCard } from "@/components/ui/movie-card";
import { cn, isUnreleased } from "@/lib/utils";
import { useLanguage } from "@/components/language-provider";
import { useQueryClient } from "@tanstack/react-query";
import { useWatchlist } from "@/hooks/useWatchlist";
import { invalidateFilm, scheduleFeedInvalidation } from "@/lib/feed-invalidation";

interface MovieCarouselProps {
    title: string;
    items: FeedItem[];
    sectionId?: string;
    type?: string;
    titlePrefix?: React.ReactNode;
    priority?: boolean;
    onInspect?: (movie: FeedItem, sectionId?: string) => void;
    onReject?: (id: number) => void;
    /** Film shown in the desktop hero — hidden from this row ≥lg only (mobile has no hero). */
    heroId?: number;
}

export function MovieCarousel({ title, items, sectionId, type, titlePrefix, priority = false, onInspect, onReject, heroId }: MovieCarouselProps) {
    const scrollContainerRef = useRef<HTMLDivElement>(null);
    const isMounted = useRef(true);
    const [failed, setFailed] = useState(false);
    const [localItems, setLocalItems] = useState<FeedItem[]>(items);
    const [isRerolling, setIsRerolling] = useState(false);
    const [collapsed, setCollapsed] = useState(false);
    const [rejectingIds, setRejectingIds] = useState<Set<number>>(new Set());
    const [watchedIds, setWatchedIds] = useState<Set<number>>(new Set());
    const { t } = useLanguage();
    const queryClient = useQueryClient();
    const { canSave, ready, saved, toggle, failedId } = useWatchlist();

    useEffect(() => {
        setLocalItems(items);
    }, [items]);

    useEffect(() => {
        isMounted.current = true;
        return () => {
            isMounted.current = false;
        };
    }, []);

    const runCardAction = useCallback(
        async (
            tmdbId: number,
            apiCall: (id: number) => Promise<unknown>,
            setPending: React.Dispatch<React.SetStateAction<Set<number>>>,
        ) => {
            let removed: { item: FeedItem; index: number } | undefined;
            setLocalItems((prev) => {
                const index = prev.findIndex((item) => item.id === tmdbId);
                if (index < 0) return prev;
                removed = { item: prev[index], index };
                return prev.filter((item) => item.id !== tmdbId);
            });
            setPending((prev) => new Set(prev).add(tmdbId));
            setFailed(false);
            try {
                await apiCall(tmdbId);
                invalidateFilm(queryClient, tmdbId);
                // Coalesce rapid clicks into one /feed refetch via the shared 3s debounce.
                if (isMounted.current) scheduleFeedInvalidation(queryClient);
                onReject?.(tmdbId);
            } catch (error) {
                console.error("Card action failed:", error);
                // Put back only this film: others may have been dismissed meanwhile.
                const back = removed;
                if (isMounted.current) setFailed(true);
                if (isMounted.current && back) {
                    setLocalItems((prev) => (prev.some((i) => i.id === tmdbId) ? prev : prev.toSpliced(back.index, 0, back.item)));
                }
            } finally {
                if (isMounted.current) {
                    setPending((prev) => {
                        const next = new Set(prev);
                        next.delete(tmdbId);
                        return next;
                    });
                }
            }
        },
        [onReject, queryClient],
    );

    const handleReject = useCallback((id: number) => runCardAction(id, rejectMovie, setRejectingIds), [runCardAction]);
    const handleMarkWatched = useCallback((id: number) => runCardAction(id, markWatched, setWatchedIds), [runCardAction]);

    const inspectById = useCallback(
        (id: number) => {
            const movie = localItems.find((item) => item.id === id);
            if (movie) onInspect?.(movie, sectionId);
        },
        [localItems, onInspect, sectionId],
    );

    const isWildcard = type === "wildcard" || sectionId === "wildcard" || sectionId?.startsWith("wildcard_");
    const isHiddenGems = type === "hidden_gems" || sectionId === "hidden_gems";
    const showReroll = isWildcard || isHiddenGems;

    const handleReroll = async () => {
        if (isRerolling) return;
        setIsRerolling(true);
        setFailed(false);
        try {
            const fetcher = isWildcard
                ? getWildcardRecommendation
                : getHiddenGemsRecommendation;
            const newSection = await fetcher();
            if (newSection && isMounted.current) {
                setLocalItems(newSection.items);
            }
        } catch (error) {
            console.error("Failed to reroll:", error);
            if (isMounted.current) setFailed(true);
        } finally {
            if (isMounted.current) setIsRerolling(false);
        }
    };

    if (localItems.length === 0) return null;

    const scroll = (direction: "left" | "right") => {
        const current = scrollContainerRef.current;
        if (!current) return;
        current.scrollBy({ left: direction === "left" ? -current.offsetWidth / 2 : current.offsetWidth / 2, behavior: "smooth" });
    };

    return (
        <AnimatePresence>
            <m.div
                className="mb-8 space-y-3"
                data-testid="feed-carousel"
                initial={{ opacity: 1, height: "auto" }}
                exit={{ opacity: 0, height: 0, marginBottom: 0, overflow: "hidden" }}
                transition={{ duration: 0.3 }}
            >
                <div className="flex items-center justify-between px-1 md:px-2">
                    <div className="flex items-center gap-2">
                        <button
                            onClick={() => setCollapsed((c) => !c)}
                            className="flex size-6 items-center justify-center text-fg-3 transition-colors hover:text-primary"
                            aria-label={collapsed ? t("aria.expand_section") : t("aria.collapse_section")}
                            aria-expanded={!collapsed}
                        >
                            <ChevronDown className={cn("size-4 transition-transform", collapsed && "-rotate-90")} />
                        </button>
                        {titlePrefix}
                        <h2 className="font-display text-lg uppercase tracking-tight text-fg md:text-xl">{title}</h2>
                        {showReroll && (
                            <button
                                onClick={handleReroll}
                                disabled={isRerolling}
                                className={cn(
                                    "flex size-7 items-center justify-center border border-border-2 text-fg-3 transition-colors hover:border-primary hover:text-primary",
                                    isRerolling && "cursor-not-allowed opacity-50",
                                )}
                                title={isWildcard ? t("aria.reroll_wildcard") : t("aria.reroll_gems")}
                                aria-label={isWildcard ? t("aria.reroll_wildcard") : t("aria.reroll_gems")}
                            >
                                <RefreshCw className={cn("size-3.5", isRerolling && "animate-spin")} />
                            </button>
                        )}
                        {sectionId === "niche_picks" && (
                            <button
                                onClick={async () => {
                                    if (isRerolling) return;
                                    setIsRerolling(true);
                                    setFailed(false);
                                    try {
                                        await rerollCluster();
                                        await queryClient.invalidateQueries({ queryKey: ["feed"] });
                                    } catch (error) {
                                        console.error("Failed to reroll cluster:", error);
                                        if (isMounted.current) setFailed(true);
                                    } finally {
                                        if (isMounted.current) setIsRerolling(false);
                                    }
                                }}
                                disabled={isRerolling}
                                className={cn(
                                    "border border-border-2 px-2 py-0.5 font-mono text-[11px] uppercase tracking-wider text-fg-3 transition-colors hover:border-primary hover:text-primary",
                                    isRerolling && "cursor-not-allowed opacity-50",
                                )}
                                title={t("ui.next_cluster")}
                            >
                                [ REROLL ]
                            </button>
                        )}
                        {(failed || localItems.some((i) => i.id === failedId)) && <span role="alert" className="font-mono text-[11px] text-danger">{t("ui.action_failed")}</span>}
                    </div>
                    {!collapsed && (
                        <div className="hidden gap-2 md:flex">
                            <button
                                onClick={() => scroll("left")}
                                className="flex size-8 items-center justify-center border border-border-2 text-fg-3 transition-colors hover:border-primary hover:text-primary"
                                aria-label={t("aria.scroll_left")}
                            >
                                <ChevronLeft className="size-4" />
                            </button>
                            <button
                                onClick={() => scroll("right")}
                                className="flex size-8 items-center justify-center border border-border-2 text-fg-3 transition-colors hover:border-primary hover:text-primary"
                                aria-label={t("aria.scroll_right")}
                            >
                                <ChevronRight className="size-4" />
                            </button>
                        </div>
                    )}
                </div>

                {!collapsed && (
                    <div
                        ref={scrollContainerRef}
                        className="flex snap-x snap-mandatory gap-2.5 overflow-x-auto px-1 pb-4 scrollbar-hide md:gap-3 md:px-2"
                    >
                        {localItems.map((movie, idx) => (
                            <div key={movie.id} className={cn("w-[118px] flex-none snap-start md:w-[180px]", movie.id === heroId && "lg:hidden")}>
                                <MovieCard
                                    id={movie.id}
                                    title={movie.title}
                                    title_es={movie.title_es}
                                    posterPath={movie.poster_url}
                                    year={movie.year}
                                    runtime={movie.runtime}
                                    contributors={movie.contributors}
                                    priority={priority && idx < 4}
                                    vectorbox_score={movie.vectorbox_score}
                                    onInspect={inspectById}
                                    onToggleSave={canSave && ready ? toggle : undefined}
                                    isSaved={saved.has(movie.id)}
                                    onReject={movie.contributors?.some(isUnreleased) ? undefined : handleReject}
                                    onMarkWatched={movie.contributors?.some(isUnreleased) ? undefined : handleMarkWatched}
                                    isRejecting={rejectingIds.has(movie.id)}
                                    isMarkingWatched={watchedIds.has(movie.id)}
                                />
                            </div>
                        ))}

                        {localItems.length > 0 && localItems.length < 3 && (
                            <div className="flex flex-none items-center px-4">
                                <span className="whitespace-nowrap font-mono text-xs text-fg-3">
                                    [ {t("feed_meta.section_refreshes")} ]
                                </span>
                            </div>
                        )}
                    </div>
                )}
            </m.div>
        </AnimatePresence>
    );
}
