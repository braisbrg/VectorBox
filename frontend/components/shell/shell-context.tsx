"use client";

import { createContext, useContext } from "react";
import type { FeedItem, FeedResponse, UserSession, VectorboxUser } from "@/lib/api";
import type { QuickLookFilm } from "@/components/quick-look";

/**
 * Shared shell state, formerly local to dashboard.tsx. The App Router shell
 * (AppShell) owns the filters and the one inspector (QuickLook); route
 * pages read what they need through this context instead of prop-drilling.
 */
export interface ShellContextValue {
    session: UserSession;
    users: VectorboxUser[];
    scope: "watchlist" | "global";
    countryCode: string;
    streamingProviders: number[];
    /** Setters shared by the filters AND settings→providers (single source of truth). */
    setCountryCode: (code: string) => void;
    toggleProvider: (id: number) => void;
    /** Open QuickLook for a film of a feed row. */
    inspect: (movie: FeedItem, sectionId?: string) => void;
    /** Open QuickLook for any other film: at least its id and title. */
    look: (film: QuickLookFilm) => void;
    openFilters: () => void;
    activeFilterCount: number;
    /** Result of applying the filters — a sectioned filtered feed (null = none active). */
    filteredResults: FeedResponse | null;
    isFiltering: boolean;
    /** Set when the last filtered search failed: runs it again. */
    retryFilter: (() => void) | null;
    clearFilterResults: () => void;
}

/** What PublicShell has of it, for the pages that also open without an account. */
type OpenShellValue = Pick<ShellContextValue, "countryCode" | "look">;

const ShellContext = createContext<ShellContextValue | OpenShellValue | null>(null);

export function useShell(): ShellContextValue {
    const ctx = useContext(ShellContext);
    if (!ctx || !("session" in ctx)) throw new Error("useShell must be used within <AppShell>");
    return ctx;
}

export function useOpenShell(): OpenShellValue {
    const ctx = useContext(ShellContext);
    if (!ctx) throw new Error("useOpenShell must be used within <AppShell> or <PublicShell>");
    return ctx;
}

/** Country for availability; QuickLook also opens outside any shell (the landing, /explore). */
export const useShellCountry = () => useContext(ShellContext)?.countryCode ?? "ES";

export const ShellProvider = ShellContext.Provider;
