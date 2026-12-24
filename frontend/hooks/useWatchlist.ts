"use client";

import { useCallback, useState } from "react";
import { useAuth } from "@clerk/nextjs";
import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { getWatchlistIds, setWatchlist } from "@/lib/api";
import { invalidateFilm } from "@/lib/feed-invalidation";

const KEY = ["watchlist-ids"];
const NONE: ReadonlySet<number> = new Set();
const toSet = (ids: number[]): ReadonlySet<number> => new Set(ids);

const write = (queryClient: QueryClient, id: number, on: boolean) =>
    queryClient.setQueryData<number[]>(KEY, (ids = []) => (on ? [...ids, id] : ids.filter((x) => x !== id)));

/** Module level: the same film can be on screen in the row, the hero and QuickLook. */
const inFlight = new Set<number>();

/** What is on the list, shared by every screen, so a film saved in one shows as saved in the rest. */
export function useWatchlist() {
    const { isSignedIn } = useAuth();
    const queryClient = useQueryClient();
    const [failedId, setFailedId] = useState<number | null>(null);
    const { data: saved = NONE, isSuccess } = useQuery({
        queryKey: KEY,
        queryFn: getWatchlistIds,
        select: toSet,
        enabled: Boolean(isSignedIn),
        staleTime: 5 * 60 * 1000,
    });

    const toggle = useCallback(
        async (id: number) => {
            const ids = queryClient.getQueryData<number[]>(KEY);
            // Before the list arrives nobody knows whether this saves or removes.
            if (!ids || inFlight.has(id)) return;
            const on = !ids.includes(id);
            inFlight.add(id);
            setFailedId(null);
            await queryClient.cancelQueries({ queryKey: KEY });
            write(queryClient, id, on);
            try {
                await setWatchlist(id, on);
            } catch (e) {
                console.error("watchlist change failed", e);
                write(queryClient, id, !on);
                setFailedId(id);
            } finally {
                inFlight.delete(id);
                // A refetch while another film is still being saved would undo it on screen: the last one to end asks.
                if (inFlight.size === 0) invalidateFilm(queryClient, id);
            }
        },
        [queryClient],
    );

    return { canSave: Boolean(isSignedIn), ready: isSuccess, saved, toggle, failedId };
}
