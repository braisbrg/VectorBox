"use client";

import Link from "next/link";
import { X } from "lucide-react";
import { type FeedItem } from "@/lib/api";
import { useLanguage } from "@/components/language-provider";
import { BottomSheet } from "@/components/shell/bottom-sheet";
import { WhyThisFilm } from "@/components/why-this-film";
import { InspectorActions, InspectorMeta, InspectorPoster, InspectorProviders } from "@/components/inspector-parts";
import { localizedOverview, localizedTitle } from "@/lib/utils";
import type { InspectorAction } from "@/hooks/useInspectorActions";

interface MobileInspectorProps {
    movie: FeedItem | null;
    sectionId?: string;
    onClose: () => void;
    onMarkWatched?: (tmdbId: number) => void;
    onWatchlist?: (tmdbId: number) => void;
    onReject?: (tmdbId: number) => void;
    actionLoading?: InspectorAction;
}

export function MobileInspector({
    movie,
    sectionId,
    onClose,
    onMarkWatched,
    onWatchlist,
    onReject,
    actionLoading,
}: MobileInspectorProps) {
    const { language, t } = useLanguage();
    const title = movie ? localizedTitle(movie, language) : "";
    const overview = movie ? localizedOverview(movie, language) : undefined;

    return (
        <BottomSheet open={!!movie} onClose={onClose} ariaLabel={title || t("aria.film_details")}>
            {movie && (
                <>
                    <div className="flex items-center justify-between border-b border-border-2 px-5 pb-3">
                        <span className="text-xs font-bold uppercase tracking-widest text-primary">DATA_INSPECTOR</span>
                        <button onClick={onClose} className="-m-1 flex size-7 items-center justify-center text-fg-3 transition-colors hover:text-fg" aria-label={t("aria.close_inspector")}>
                            <X className="size-4" />
                        </button>
                    </div>
                    <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4 pb-[calc(env(safe-area-inset-bottom)+24px)] text-xs">
                        <div className="flex gap-4">
                            <InspectorPoster
                                tmdbId={movie.id}
                                title={title}
                                posterUrl={movie.poster_url}
                                vectorboxScore={movie.vectorbox_score}
                                sizes="112px"
                                className="w-28 shrink-0"
                            />
                            <div className="min-w-0 flex-1 space-y-1.5">
                                <h3 className="font-display text-lg uppercase leading-tight tracking-tight text-fg">{title}</h3>
                                <InspectorMeta year={movie.year} runtime={movie.runtime} letterboxdRating={movie.letterboxd_rating} />
                            </div>
                        </div>
                        {overview && <p className="text-[11px] leading-relaxed text-fg-2">{overview}</p>}
                        <InspectorProviders providers={movie.streaming_providers} max={6} />
                        <WhyThisFilm tmdbId={movie.id} contributors={movie.contributors} sectionId={sectionId} />
                        <Link
                            href={`/movie/${movie.id}`}
                            onClick={onClose}
                            className="block border border-border-2 px-3 py-2 text-center font-mono text-[11px] uppercase tracking-wider text-fg-2 transition-colors hover:border-primary hover:text-primary"
                        >
                            {t("ql.full_page")}
                        </Link>
                        <InspectorActions
                            tmdbId={movie.id}
                            onWatchlist={onWatchlist}
                            onMarkWatched={onMarkWatched}
                            onReject={onReject}
                            actionLoading={actionLoading}
                        />
                    </div>
                </>
            )}
        </BottomSheet>
    );
}
