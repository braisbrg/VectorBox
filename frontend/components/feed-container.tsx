"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { SlidersHorizontal, X, RotateCw } from "lucide-react";
import { MovieCarousel } from "./movie-carousel";
import { FeedHero } from "@/components/feed-hero";
import { FeedInlineInspector } from "@/components/feed-inline-inspector";
import { AcidError } from "@/components/ui/acid-error";
import { InfoTooltip } from "./info-tooltip";
import { BracketToggle } from "@/components/ui/bracket-toggle";
import { useLanguage } from "@/components/language-provider";
import { getFeed, type FeedResponse, type VectorboxUser, type FeedItem } from "@/lib/api";
import { cn } from "@/lib/utils";

interface FeedContainerProps {
    userId: number;
    scope: "global" | "watchlist";
    countryCode?: string;
    streamingProviders?: number[];
    initialData?: FeedResponse | null;
    registeredUsers?: VectorboxUser[];
    onInspect?: (movie: FeedItem, sectionId?: string) => void;
    inspected?: { movie: FeedItem; sectionId?: string } | null;
    onCloseInspect?: () => void;
    filteredResults?: FeedResponse | null;
    isFiltering?: boolean;
    onRetryFilter?: (() => void) | null;
    onClearFilterResults?: () => void;
}

const RATING_GATED_SECTIONS = ["picked_for_you", "because_you_watched", "auteur", "cult_actor", "remember"];

const SECTION_DESCRIPTIONS: Record<string, string> = {
    picked_for_you: "sec_info.picked_for_you",
    because_you_watched: "sec_info.because_you_watched",
    niche_picks: "sec_info.niche_picks",
    wildcard: "sec_info.wildcard",
    hidden_gems: "sec_info.hidden_gems",
    available_now: "sec_info.available_now",
    popular_letterboxd: "sec_info.popular_letterboxd",
    auteur: "sec_info.auteur",
    cult_actor: "sec_info.cult_actor",
    remember: "sec_info.remember",
    leaving_soon: "sec_info.leaving_soon",
    upcoming: "sec_info.upcoming",
    group_vibe: "sec_info.group_vibe",
};

const TITLE_MAP: Record<string, string> = {
    hidden_gems: "sections.hidden_gems",
    wildcard: "sections.wildcard",
    available_now: "sections.available_now",
};

const NICHE_THEME_TITLES: Record<string, string> = {
    "sleep optional": "sections.sleep_optional",
    "comfort watch": "sections.comfort_watch",
    "your brain called": "sections.your_brain_called",
    "your parents haven't seen either": "sections.parents_havent_seen",
    "slow burn": "sections.slow_burn",
    "beautiful chaos": "sections.beautiful_chaos",
    "bring tissues": "sections.bring_tissues",
    "subtitles required": "sections.subtitles_required",
    "based on true crime": "sections.based_on_true_crime",
};

const EMPTY_PROVIDERS: number[] = [];
const HIDDEN_KEY = "vb_hidden_sections";

function agoLabel(ts: number, t: (key: string) => string): string {
    const m = Math.max(0, Math.round((Date.now() - ts) / 60000));
    if (m < 1) return t("hero.ago_now");
    if (m < 60) return t("hero.ago_m").replace("{n}", String(m));
    const h = Math.round(m / 60);
    return h < 24 ? t("hero.ago_h").replace("{n}", String(h)) : t("hero.ago_d").replace("{n}", String(Math.round(h / 24)));
}

function ManageSections({
    sections,
    hidden,
    onToggle,
    onClose,
    t,
}: {
    sections: { id: string; title: string }[];
    hidden: Set<string>;
    onToggle: (id: string) => void;
    onClose: () => void;
    t: (key: string) => string;
}) {
    return (
        <div className="absolute right-0 top-full z-40 mt-2 w-72 border border-border-2 bg-bg p-3 shadow-acid">
            <div className="mb-2 flex items-center justify-between">
                <span className="eyebrow">{t("ui.manage_sections")}</span>
                <button onClick={onClose} aria-label={t("ui.close")} className="-m-1.5 p-1.5 text-fg-3 hover:text-fg">
                    <X className="size-4" />
                </button>
            </div>
            <ul className="max-h-72 space-y-1 overflow-y-auto scrollbar-hide">
                {sections.map((s) => (
                    <li key={s.id} className="flex items-center justify-between gap-2 py-1">
                        <span className="truncate text-xs text-fg-2">{s.title}</span>
                        <BracketToggle
                            checked={!hidden.has(s.id)}
                            onChange={() => onToggle(s.id)}
                            label={t("ui.show_section").replace("{title}", s.title)}
                            className="min-h-[32px] min-w-[52px] px-2 py-1"
                        />
                    </li>
                ))}
            </ul>
        </div>
    );
}

function FeedSectionList({
    sections,
    heroItem,
    heroSectionId,
    onSkipHero,
    sectionTitle,
    inspected,
    onInspect,
    onCloseInspect,
    showHero,
}: {
    sections: FeedResponse["feed"];
    heroItem?: FeedItem;
    heroSectionId?: string;
    onSkipHero: () => void;
    sectionTitle: (section: { id: string; title: string; type?: string }) => string;
    inspected?: { movie: FeedItem; sectionId?: string } | null;
    onInspect: (movie: FeedItem, sectionId?: string) => void;
    onCloseInspect?: () => void;
    showHero: boolean;
}) {
    const { t } = useLanguage();
    return (
        <>
            {showHero && heroItem && (
                <FeedHero item={heroItem} onSkip={onSkipHero} />
            )}
            <div className="space-y-2">
                {sections.map((section, index) => (
                    <div key={section.id}>
                        <MovieCarousel
                            title={sectionTitle(section)}
                            items={section.items}
                            heroId={section.id === heroSectionId ? heroItem?.id : undefined}
                            sectionId={section.id}
                            type={section.type}
                            priority={index === 0}
                            onInspect={onInspect}
                            titlePrefix={
                                SECTION_DESCRIPTIONS[section.id] ? (
                                    <InfoTooltip
                                        id={`feed-section-${section.id}`}
                                        title={sectionTitle(section)}
                                        description={t(SECTION_DESCRIPTIONS[section.id])}
                                    />
                                ) : undefined
                            }
                        />
                        {inspected?.sectionId === section.id && (
                            <FeedInlineInspector movie={inspected.movie} onClose={() => onCloseInspect?.()} />
                        )}
                    </div>
                ))}
            </div>
        </>
    );
}

export function FeedContainer({
    userId,
    scope,
    countryCode = "ES",
    streamingProviders = EMPTY_PROVIDERS,
    initialData,
    registeredUsers,
    onInspect,
    inspected,
    onCloseInspect,
    filteredResults,
    isFiltering,
    onRetryFilter,
    onClearFilterResults,
}: FeedContainerProps) {
    // Stable on purpose: every memoised card gets it, and opening the inspector re-renders this component.
    const inspectedRef = useRef(inspected);
    inspectedRef.current = inspected;
    const handleInspect = useCallback((movie: FeedItem, sectionId?: string) => {
        const current = inspectedRef.current;
        if (
            window.matchMedia("(max-width: 1023px)").matches &&
            current?.movie.id === movie.id &&
            current?.sectionId === sectionId
        ) {
            onCloseInspect?.();
        } else {
            onInspect?.(movie, sectionId);
        }
    }, [onInspect, onCloseInspect]);

    const { data: feedData, isLoading, error, dataUpdatedAt } = useQuery<FeedResponse>({
        queryKey: ["feed", userId, scope, countryCode, streamingProviders],
        queryFn: async () => getFeed(scope, countryCode, streamingProviders),
        staleTime: 5 * 60 * 1000,
        initialData: initialData ?? undefined,
        placeholderData: (prev) => prev,
    });
    const { language, t } = useLanguage();
    const queryClient = useQueryClient();
    const [hidden, setHidden] = useState<Set<string>>(new Set());
    const [manageOpen, setManageOpen] = useState(false);
    const [heroSkip, setHeroSkip] = useState(0);
    const [isRefreshing, setIsRefreshing] = useState(false);

    const handleForceRefresh = async () => {
        if (isRefreshing) return;
        setIsRefreshing(true);
        const feedKey = ["feed", userId, scope, countryCode, streamingProviders];
        try {
            await queryClient.cancelQueries({ queryKey: feedKey });
            const fresh = await getFeed(scope, countryCode, streamingProviders, true);
            queryClient.setQueryData(feedKey, fresh);
        } catch (err) {
            console.error("Feed refresh failed:", err);
            queryClient.invalidateQueries({ queryKey: ["feed"] });
        } finally {
            setIsRefreshing(false);
        }
    };
    const [isDesktop, setIsDesktop] = useState(false);

    useEffect(() => {
        const mq = window.matchMedia("(min-width: 1024px)");
        const sync = () => setIsDesktop(mq.matches);
        sync();
        mq.addEventListener("change", sync);
        return () => mq.removeEventListener("change", sync);
    }, []);

    useEffect(() => {
        try {
            const raw = localStorage.getItem(HIDDEN_KEY);
            if (raw) setHidden(new Set(JSON.parse(raw)));
        } catch {}
    }, []);

    const toggleHidden = (id: string) => {
        setHidden((prev) => {
            const next = new Set(prev);
            next.has(id) ? next.delete(id) : next.add(id);
            localStorage.setItem(HIDDEN_KEY, JSON.stringify([...next]));
            return next;
        });
    };

    const sectionTitle = (section: { id: string; title: string; type?: string }) => {
        if (language !== "es") return section.title;
        if (section.id.startsWith("because_you_watched")) {
            const film = section.title.replace(/^because you watched\s*/i, "");
            return film && film !== section.title ? `${t("sections.byw_prefix")} ${film}` : section.title;
        }
        const key =
            (section.id === "niche_picks" && NICHE_THEME_TITLES[section.title.toLowerCase()]) ||
            TITLE_MAP[section.id] ||
            `sections.${section.id}`;
        const v = t(key);
        return v === key ? section.title : v;
    };

    if (isFiltering) {
        return (
            <div className="flex items-center justify-center py-20 font-mono text-xs uppercase tracking-widest text-fg-3">
                {t("feed_meta.executing")}
            </div>
        );
    }

    if (onRetryFilter) {
        return (
            <div className="flex w-full flex-col items-center gap-4 pt-6">
                <AcidError message={t("ui.error_title")} onRetry={onRetryFilter} className="max-w-2xl" />
                <button onClick={onClearFilterResults} className="font-mono text-xs text-primary hover:underline">
                    {t("feed_meta.back_to_feed")}
                </button>
            </div>
        );
    }

    if (filteredResults != null) {
        const fsecs = filteredResults.feed;
        const total = fsecs.reduce((n, s) => n + s.items.length, 0);
        const fHeroSection = fsecs.find((s) => s.id === "picked_for_you") ?? fsecs[0];
        const fHeroItem = fHeroSection?.items?.length ? fHeroSection.items[heroSkip % fHeroSection.items.length] : undefined;
        return (
            <div className="space-y-8 pt-6">
                <div className="flex items-center justify-between border border-border-2 px-4 py-2 font-mono text-xs">
                    <span className="text-fg-2">
                        {t("feed_meta.filtered_view")} · {total} {t("feed_meta.results")}
                    </span>
                    <button onClick={onClearFilterResults} className="text-primary hover:underline">
                        {t("feed_meta.back_to_feed")}
                    </button>
                </div>
                {total > 0 ? (
                    <div className="space-y-8">
                        <FeedSectionList
                            sections={fsecs}
                            heroItem={fHeroItem}
                            heroSectionId={fHeroSection?.id}
                            onSkipHero={() => setHeroSkip((s) => s + 1)}
                            sectionTitle={sectionTitle}
                            inspected={inspected}
                            onInspect={handleInspect}
                            onCloseInspect={onCloseInspect}
                            showHero={isDesktop}
                        />
                    </div>
                ) : (
                    <div className="py-16 text-center font-mono text-xs uppercase tracking-widest text-fg-3">{t("feed_meta.no_results")}</div>
                )}
            </div>
        );
    }

    if (isLoading) {
        return (
            <div className="space-y-10 pt-6" role="status" aria-label={t("ui.loading_recs")} aria-live="polite">
                {[1, 2, 3, 4].map((i) => (
                    <div key={i} className="space-y-3">
                        <div className="h-5 w-40 animate-pulse bg-bg-3" />
                        <div className="flex gap-2.5 overflow-hidden md:gap-3">
                            {[1, 2, 3, 4, 5, 6].map((j) => (
                                <div key={j} className="h-[210px] w-[118px] shrink-0 animate-pulse border border-border bg-bg-2 md:h-[270px] md:w-[180px]" />
                            ))}
                        </div>
                    </div>
                ))}
            </div>
        );
    }

    if (error) {
        return (
            <div className="flex w-full justify-center pt-6">
                <AcidError
                    message={t("ui.error_title")}
                    onRetry={() => queryClient.invalidateQueries({ queryKey: ["feed"] })}
                    className="max-w-2xl"
                />
            </div>
        );
    }

    if (!feedData || feedData.feed.length === 0 || feedData.status === "incomplete") {
        const isIncomplete = feedData?.status === "incomplete";
        return (
            <div className="flex min-h-[50vh] flex-col items-center justify-center gap-8 pt-6">
                <div className="space-y-2 text-center">
                    <h2 className={cn("font-display text-2xl uppercase", isIncomplete ? "text-warn" : "text-primary")}>
                        {isIncomplete ? t("feed_meta.data_incomplete") : t("feed_meta.data_missing")}
                    </h2>
                    <p className="mx-auto max-w-md text-sm text-fg-2">
                        {isIncomplete ? t("feed_meta.data_incomplete_body") : t("feed_meta.data_missing_body")}
                    </p>
                </div>
                <div className="flex w-full max-w-md flex-col gap-3 border border-border-2 bg-bg-2 p-6 sm:flex-row">
                    <Link
                        href="/import?step=import"
                        className="flex flex-1 items-center justify-center border border-primary bg-primary px-4 py-3 font-display text-xs font-bold uppercase tracking-[0.08em] text-primary-ink transition-colors hover:bg-transparent hover:text-primary"
                    >
                        {t("feed_meta.cta_import")}
                    </Link>
                    <Link
                        href="/onboarding"
                        className="flex flex-1 items-center justify-center border border-border-2 px-4 py-3 font-display text-xs font-bold uppercase tracking-[0.08em] text-fg-2 transition-colors hover:border-primary hover:text-primary"
                    >
                        {t("feed_meta.cta_rate")}
                    </Link>
                </div>
            </div>
        );
    }

    const visible = feedData.feed.filter((s) => !hidden.has(s.id));
    const heroSection = visible.find((s) => s.id === "picked_for_you") ?? visible[0];
    const heroItem = heroSection?.items?.length ? heroSection.items[heroSkip % heroSection.items.length] : undefined;

    return (
        <div className="space-y-8 pt-6">
            <div className="relative flex items-center justify-between">
                <p className="eyebrow text-fg-3">
                    {t("feed_meta.picked")} · {visible.length} {t("feed_meta.sections")}
                </p>
                <div className="flex items-center gap-2">
                    {dataUpdatedAt > 0 && (
                        <span className="hidden font-mono text-[10px] text-fg-3 sm:inline">{t("hero.generated").replace("{ago}", agoLabel(dataUpdatedAt, t))}</span>
                    )}
                    <button
                        onClick={handleForceRefresh}
                        disabled={isRefreshing}
                        title={t("feed_meta.refresh")}
                        aria-label={t("feed_meta.refresh")}
                        className="inline-flex items-center gap-2 border border-border-2 px-2.5 py-1.5 text-[10px] uppercase tracking-wider text-fg-3 transition-colors hover:border-primary hover:text-primary disabled:opacity-50"
                    >
                        <RotateCw className={cn("size-3.5", isRefreshing && "animate-spin")} />
                    </button>
                    <button
                        onClick={() => setManageOpen((o) => !o)}
                        aria-expanded={manageOpen}
                        className="inline-flex items-center gap-2 border border-border-2 px-2.5 py-1.5 text-[10px] uppercase tracking-wider text-fg-3 transition-colors hover:border-primary hover:text-primary"
                    >
                        <SlidersHorizontal className="size-3.5" /> {t("feed_meta.manage")}
                    </button>
                </div>
                {manageOpen && (
                    <ManageSections
                        sections={feedData.feed.map((s) => ({ id: s.id, title: sectionTitle(s) }))}
                        hidden={hidden}
                        onToggle={toggleHidden}
                        onClose={() => setManageOpen(false)}
                        t={t}
                    />
                )}
            </div>

            <FeedSectionList
                sections={visible}
                heroItem={heroItem}
                heroSectionId={heroSection?.id}
                onSkipHero={() => setHeroSkip((s) => s + 1)}
                sectionTitle={sectionTitle}
                inspected={inspected}
                onInspect={handleInspect}
                onCloseInspect={onCloseInspect}
                showHero={isDesktop}
            />

            {RATING_GATED_SECTIONS.some((id) => !feedData.feed.some((s) => s.id === id)) && (
                <p className="pt-2 text-center font-mono text-[10px] lowercase tracking-wide text-fg-3">
                    {t("feed_meta.more_rows_hint")}
                </p>
            )}
        </div>
    );
}
