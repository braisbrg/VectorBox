"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Wordmark } from "@/components/ui/wordmark";
import dynamic from "next/dynamic";
import { useRouter, usePathname } from "next/navigation";
import { Loader2, LogOut } from "lucide-react";
import { useUser } from "@clerk/nextjs";
import { useQueryClient } from "@tanstack/react-query";

import { getProvidersForCountry } from "@/lib/constants";
import {
    api,
    VectorboxUser,
    UserSession,
    getCurrentUser,
    getUsers,
    updatePreferences,
    FeedItem,
    FeedResponse,
    FilterSearchParams,
    getFilteredFeed,
    USER_SESSION_KEY,
} from "@/lib/api";
import { useInspectorActions } from "@/hooks/useInspectorActions";
import { useVectorboxLogout } from "@/hooks/useVectorboxLogout";
import { cn } from "@/lib/utils";
import { useLanguage } from "@/components/language-provider";
import { scheduleFeedInvalidation, cancelPendingFeedInvalidation } from "@/lib/feed-invalidation";

import { Sidebar } from "@/components/sidebar";
import { ShellTopbar } from "@/components/shell/topbar";
import { MobileTabBar } from "@/components/shell/mobile-tab-bar";
import { RightConsole } from "@/components/right-console";
import { MagicBoxModal } from "@/components/magic-box-modal";
import { MobileInspector } from "@/components/shell/mobile-inspector";
import { FeedFilterSheet } from "@/components/shell/feed-filter-sheet";
import { ShellProvider } from "@/components/shell/shell-context";
import { useSliderFilters } from "@/hooks/useSliderFilters";

// Only accounts without data ever see it.
const ImportWizard = dynamic(() => import("@/components/onboarding/import-wizard").then((mod) => mod.ImportWizard));

export function AppShell({ children }: { children: React.ReactNode }) {
    const router = useRouter();
    const pathname = usePathname();
    const { user: clerkUser, isLoaded: isClerkLoaded } = useUser();
    const handleLogout = useVectorboxLogout();
    const { t } = useLanguage();
    const queryClient = useQueryClient();

    const [currentUserSession, setCurrentUserSession] = useState<UserSession | null>(null);
    const [users, setUsers] = useState<VectorboxUser[]>([]);
    const [isLoadingAuth, setIsLoadingAuth] = useState(true);

    // Shared shell state (formerly dashboard.tsx)
    const [scope, setScope] = useState<"watchlist" | "global">("global");
    const [countryCode, setCountryCode] = useState("ES");
    const [streamingProviders, setStreamingProviders] = useState<number[]>([]);
    const [sidebarCollapsed, setSidebarCollapsed] = useState(false);

    // Sidebar V2: persist collapse + auto-collapse below 1200px (handoff).
    useEffect(() => {
        const stored = localStorage.getItem("vb_sidebar_collapsed");
        const mq = window.matchMedia("(max-width: 1199px)");
        const apply = () => setSidebarCollapsed(mq.matches ? true : stored === "true");
        apply();
        mq.addEventListener("change", apply);
        return () => mq.removeEventListener("change", apply);
    }, []);
    const toggleSidebar = () =>
        setSidebarCollapsed((c) => {
            const next = !c;
            localStorage.setItem("vb_sidebar_collapsed", String(next));
            return next;
        });
    const [inspectedMovie, setInspectedMovie] = useState<{ movie: FeedItem; sectionId?: string } | null>(null);
    // Rail: persistent filter console on /feed; on /watch it's inspector-only —
    // shown when a card's info is pressed, hidden on close (the watchlist owns its
    // own filters, so the SYS_CONSOLE filter panel is redundant there).
    const showRail = pathname === "/feed" || (pathname === "/watch" && !!inspectedMovie);
    const isImport = pathname === "/import";
    // F8: the rail now returns a SECTIONED filtered feed, not a flat item list.
    const [filteredResults, setFilteredResults] = useState<FeedResponse | null>(null);
    const [isFiltering, setIsFiltering] = useState(false);
    const [filterRetry, setFilterRetry] = useState<FilterSearchParams | null>(null);
    const sliders = useSliderFilters();
    const usersFetchedRef = useRef(false);
    const onboardingClearedRef = useRef(false);
    const filteredCount = filteredResults
        ? filteredResults.feed.reduce((n, s) => n + s.items.length, 0)
        : null;
    const {
        loading: inspectorActionLoading,
        handleMarkWatched: handleInspectorMarkWatched,
        handleWatchlist: handleInspectorWatchlist,
        handleReject: handleInspectorReject,
    } = useInspectorActions(useCallback(() => setInspectedMovie(null), []));

    // ?onboarding_complete=true → welcome refresh (read from location to avoid a
    // useSearchParams Suspense boundary around the whole shell).
    useEffect(() => {
        const params = new URLSearchParams(window.location.search);
        if (params.get("onboarding_complete") === "true") {
            scheduleFeedInvalidation(queryClient, 0);
            const url = new URL(window.location.href);
            url.searchParams.delete("onboarding_complete");
            window.history.replaceState({}, "", url.pathname);
        }
    }, [queryClient]);

    useEffect(() => () => cancelPendingFeedInvalidation(), []);

    // Auth check + session hydration (ported from dashboard.tsx)
    useEffect(() => {
        if (!isClerkLoaded) return;
        if (!clerkUser) {
            localStorage.removeItem(USER_SESSION_KEY);
            router.push("/login");
            return;
        }

        const storedUser = localStorage.getItem(USER_SESSION_KEY);
        if (storedUser) {
            try {
                const parsed = JSON.parse(storedUser);
                const validId = Number(parsed.id || parsed.user_id);
                if (validId && !isNaN(validId)) {
                    setCurrentUserSession({
                        ...parsed,
                        id: validId,
                        username: parsed.username,
                        letterboxd_username: parsed.letterboxd_username,
                    });
                    setIsLoadingAuth(false);
                }
            } catch (e) {
                console.warn("Corrupt local session", e);
                localStorage.removeItem(USER_SESSION_KEY);
            }
        }

        getCurrentUser()
            .then((verifiedUser) => {
                const fullSession: UserSession = {
                    id: verifiedUser.user_id,
                    username: verifiedUser.username,
                    letterboxd_username: verifiedUser.letterboxd_username,
                    has_data: verifiedUser.has_data,
                };
                setCurrentUserSession(fullSession);
                localStorage.setItem(USER_SESSION_KEY, JSON.stringify(fullSession));
            })
            .catch(async (err) => {
                console.error("Session verification failed:", err);
                if (err.response && err.response.status === 401) await handleLogout();
            })
            .finally(() => setIsLoadingAuth(false));

        if (!usersFetchedRef.current) {
            usersFetchedRef.current = true;
            getUsers()
                .then((list) => {
                    setUsers(list);
                    const me = list[0];
                    if (me?.country_code) setCountryCode(me.country_code.toUpperCase());
                    if (Array.isArray(me?.streaming_providers)) {
                        setStreamingProviders(me.streaming_providers);
                    }
                })
                .catch((err) => console.error("Failed to fetch users", err));
        }
    }, [isClerkLoaded, clerkUser, router, handleLogout]);

    // Onboarding jail redirect (ported from dashboard.tsx)
    useEffect(() => {
        if (!currentUserSession || onboardingClearedRef.current) return;
        // Sin datos manda el jail de RENDER (abajo): monta el ImportWizard, que es
        // la ÚNICA vía a Letterboxd. Redirigir aquí lo tapaba a los ~200 ms y
        // dejaba a todo usuario recién registrado en el carrusel, sin import.
        if (!currentUserSession.has_data) return;
        // /import ES la otra salida del cold-start: expulsar de ahí al carrusel deja
        // el ZIP de Letterboxd inalcanzable para todo el que tenga 1-14 valoraciones.
        if (isImport) return;
        api.get("/api/onboarding/status")
            .then(({ data }) => {
                const { ratings_count, completed } = data;
                const skipped = typeof window !== "undefined" && localStorage.getItem("vb_skip_onboarding") === "true";

                if (!completed && ratings_count < 15) {
                    if (!skipped) {
                        router.replace("/onboarding");
                        return;
                    }
                } else {
                    onboardingClearedRef.current = true;
                    if (ratings_count >= 15 && typeof window !== "undefined") {
                        localStorage.removeItem("vb_skip_onboarding");
                    }
                }
            })
            .catch(() => {});
    }, [currentUserSession?.has_data, isImport, pathname, router]);

    // Clear invalid providers when country changes
    useEffect(() => {
        const validProviderIds = getProvidersForCountry(countryCode).map((p) => p.id as number);
        const filtered = streamingProviders.filter((id) => validProviderIds.includes(id));
        if (filtered.length !== streamingProviders.length) setStreamingProviders(filtered);
    }, [countryCode, streamingProviders]);

    const streamingProvidersRef = useRef<number[]>(streamingProviders);
    useEffect(() => {
        streamingProvidersRef.current = streamingProviders;
    }, [streamingProviders]);

    const handleCountryChange = useCallback((code: string) => {
        const nextCode = code.toUpperCase();
        const validProviderIds = getProvidersForCountry(nextCode).map((p) => p.id as number);
        const nextProvs = streamingProvidersRef.current.filter((id) => validProviderIds.includes(id));
        setCountryCode(nextCode);
        setStreamingProviders(nextProvs);
        streamingProvidersRef.current = nextProvs;
        updatePreferences({ country_code: nextCode, streaming_providers: nextProvs }).catch(() => {});
    }, []);
    const toggleProvider = useCallback((providerId: number) => {
        const prev = streamingProvidersRef.current;
        const next = prev.includes(providerId) ? prev.filter((id) => id !== providerId) : [...prev, providerId];
        setStreamingProviders(next);
        streamingProvidersRef.current = next;
        updatePreferences({ streaming_providers: next }).catch(() => {});
    }, []);
    // Only the latest search may write: a slow older one used to overwrite it.
    const filterRunRef = useRef(0);
    const handleFilterSearch = useCallback(async (params: FilterSearchParams) => {
        const run = ++filterRunRef.current;
        setIsFiltering(true);
        setFilterRetry(null);
        try {
            const feed = await getFilteredFeed({ ...params, countryCode, providers: streamingProviders });
            if (run === filterRunRef.current) setFilteredResults(feed);
        } catch (err) {
            console.error("Filtered feed failed:", err);
            if (run === filterRunRef.current) setFilterRetry(params);
        } finally {
            if (run === filterRunRef.current) setIsFiltering(false);
        }
    }, [countryCode, streamingProviders]);
    const clearFilterResults = useCallback(() => {
        filterRunRef.current++;
        setIsFiltering(false);
        setFilterRetry(null);
        setFilteredResults(null);
    }, []);
    const clearFilters = useCallback(() => {
        setStreamingProviders([]);
        streamingProvidersRef.current = [];
        setCountryCode("ES");
        clearFilterResults();
        updatePreferences({ country_code: "ES", streaming_providers: [] }).catch(() => {});
    }, [clearFilterResults]);
    const retryFilter = useMemo(
        () => (filterRetry ? () => { void handleFilterSearch(filterRetry); } : null),
        [filterRetry, handleFilterSearch]
    );

    const inspect = useCallback((movie: FeedItem, sectionId?: string) => setInspectedMovie({ movie, sectionId }), []);
    const closeInspector = useCallback(() => setInspectedMovie(null), []);

    const shellValue = useMemo(() => {
        if (!currentUserSession) return null;
        return {
            session: currentUserSession,
            users,
            scope,
            countryCode,
            streamingProviders,
            setCountryCode: handleCountryChange,
            toggleProvider,
            inspect,
            inspected: inspectedMovie,
            closeInspector,
            filteredResults,
            isFiltering,
            retryFilter,
            clearFilterResults,
        };
    }, [
        currentUserSession,
        users,
        scope,
        countryCode,
        streamingProviders,
        handleCountryChange,
        toggleProvider,
        inspect,
        inspectedMovie,
        closeInspector,
        filteredResults,
        isFiltering,
        retryFilter,
        clearFilterResults,
    ]);

    if (isLoadingAuth) {
        return (
            <div className="flex min-h-screen items-center justify-center bg-bg">
                <Loader2 className="size-8 animate-spin text-primary" />
            </div>
        );
    }
    if (!currentUserSession) return null;

    // ONBOARDING JAIL — lock sub-threshold users in the 5-step import wizard
    // unless they skipped (handoff onb flow replaces the old UploadZone card).
    const skippedOnboarding =
        typeof window !== "undefined" && localStorage.getItem("vb_skip_onboarding") === "true";
    if (!currentUserSession.has_data && !skippedOnboarding) {
        return (
            <div className="relative flex min-h-screen flex-col items-center bg-bg p-4 pt-10 text-fg lg:pt-16">
                <div className="z-10 flex w-full max-w-2xl flex-col items-center space-y-6">
                    <div className="w-full">
                        <h1 className="font-display text-3xl uppercase tracking-tight md:text-4xl">
                            <Wordmark />
                        </h1>
                        <p className="mt-2 font-mono text-xs uppercase tracking-widest text-fg-3">
                            {t("onboarding.welcome_agent")}{" "}
                            <span className="text-primary">
                                {clerkUser?.username || clerkUser?.firstName || currentUserSession.username}
                            </span>{" "}
                            · {t("onboarding.init_required")}
                        </p>
                    </div>

                    <ImportWizard
                        session={currentUserSession}
                        onComplete={() => window.location.reload()}
                        onSkip={() => {
                            localStorage.setItem("vb_skip_onboarding", "true");
                            window.location.reload();
                        }}
                    />

                    <button
                        onClick={handleLogout}
                        className="mx-auto flex items-center justify-center gap-1 text-xs text-danger transition-colors hover:opacity-80"
                    >
                        <LogOut className="size-3" /> {t("onboarding.abort")}
                    </button>
                </div>
            </div>
        );
    }

    return (
        <ShellProvider value={shellValue!}>
            <div className="min-h-screen bg-bg text-fg">
                <a
                    href="#main-content"
                    className="sr-only focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:z-[100] focus:border focus:border-primary focus:bg-bg focus:px-3 focus:py-2 focus:font-mono focus:text-xs focus:text-primary"
                >
                    {t("ui.skip_to_main")}
                </a>
                {/* /import es el wizard de arranque: sin sidebar, como ya se hace en
                    móvil (va en MOBILE_SUBSCREENS). La salida es el back del
                    SubScreenHeader + el topbar. */}
                {!isImport && (
                    <Sidebar
                        collapsed={sidebarCollapsed}
                        onToggleCollapse={toggleSidebar}
                        letterboxdUsername={currentUserSession.letterboxd_username}
                    />
                )}
                <div
                    className={cn(
                        "flex min-h-screen flex-col transition-[padding] duration-200 ease-out",
                        !isImport && (sidebarCollapsed ? "lg:pl-[56px]" : "lg:pl-[184px]"),
                        showRail && "lg:pr-80"
                    )}
                >
                    <ShellTopbar />
                    <main id="main-content" tabIndex={-1} className="container mx-auto px-4 pb-24 focus:outline-none lg:pb-12">{children}</main>
                </div>

                {showRail && (
                    <RightConsole
                        sliders={sliders}
                        selectedMovie={inspectedMovie?.movie ?? null}
                        selectedSectionId={inspectedMovie?.sectionId}
                        onCloseInspector={() => setInspectedMovie(null)}
                        scope={scope}
                        onScopeChange={setScope}
                        countryCode={countryCode}
                        onCountryChange={handleCountryChange}
                        streamingProviders={streamingProviders}
                        onToggleProvider={toggleProvider}
                        onClearFilters={clearFilters}
                        onFilterSearch={handleFilterSearch}
                        onMarkWatched={handleInspectorMarkWatched}
                        onWatchlist={handleInspectorWatchlist}
                        onReject={handleInspectorReject}
                        inspectorActionLoading={inspectorActionLoading}
                        filteredCount={filteredCount}
                    />
                )}

                <MagicBoxModal />

                {/* Mobile filters FAB + sheet — feed only (watchlist owns its own sheet). */}
                {pathname === "/feed" && (
                    <FeedFilterSheet
                        sliders={sliders}
                        scope={scope}
                        onScopeChange={setScope}
                        countryCode={countryCode}
                        onCountryChange={handleCountryChange}
                        streamingProviders={streamingProviders}
                        onToggleProvider={toggleProvider}
                        onClearFilters={clearFilters}
                        onFilterSearch={handleFilterSearch}
                        filteredCount={filteredCount}
                    />
                )}

                {/* Feed uses the inline accordion inspector (handoff 1C); the sheet stays elsewhere. */}
                {pathname !== "/feed" && (
                    <MobileInspector
                        movie={inspectedMovie?.movie ?? null}
                        sectionId={inspectedMovie?.sectionId}
                        onClose={() => setInspectedMovie(null)}
                        onMarkWatched={handleInspectorMarkWatched}
                        onWatchlist={handleInspectorWatchlist}
                        onReject={handleInspectorReject}
                        actionLoading={inspectorActionLoading}
                    />
                )}

                <MobileTabBar />
            </div>
        </ShellProvider>
    );
}
