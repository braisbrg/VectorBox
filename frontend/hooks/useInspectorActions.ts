"use client";

import { useState, useCallback } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { markWatched, setWatchlist, rejectMovie } from "@/lib/api";
import { scheduleFeedInvalidation } from "@/lib/feed-invalidation";

export type InspectorAction = "watched" | "rejected" | "watchlist" | null;

export function useInspectorActions(onDone?: () => void) {
    const queryClient = useQueryClient();
    const [loading, setLoading] = useState<InspectorAction>(null);

    const run = useCallback(
        async (kind: Exclude<InspectorAction, null>, fn: () => Promise<unknown>, keepOpen = false) => {
            setLoading(kind);
            try {
                await fn();
                if (!keepOpen) {
                    scheduleFeedInvalidation(queryClient);
                    onDone?.();
                }
                return true;
            } catch (e) {
                console.error(`inspector ${kind} failed:`, e);
                return false;
            } finally {
                setLoading(null);
            }
        },
        [queryClient, onDone],
    );

    const handleMarkWatched = useCallback((tmdbId: number) => run("watched", () => markWatched(tmdbId)), [run]);
    const handleReject = useCallback((tmdbId: number) => run("rejected", () => rejectMovie(tmdbId)), [run]);
    const handleWatchlist = useCallback((tmdbId: number) => run("watchlist", () => setWatchlist(tmdbId, true), true), [run]);

    return { loading, handleMarkWatched, handleReject, handleWatchlist };
}
