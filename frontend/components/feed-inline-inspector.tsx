"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { X, Check, Loader2 } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { setWatchlist, markWatched, type FeedItem } from "@/lib/api";
import { scheduleFeedInvalidation } from "@/lib/feed-invalidation";
import { useLanguage } from "@/components/language-provider";
import { InspectorMeta, InspectorPoster } from "@/components/inspector-parts";
import { cn, localizedOverview, localizedTitle } from "@/lib/utils";

interface FeedInlineInspectorProps {
    movie: FeedItem;
    onClose: () => void;
}

export function FeedInlineInspector({ movie, onClose }: FeedInlineInspectorProps) {
    const { language, t } = useLanguage();
    const queryClient = useQueryClient();
    const [onWatchlist, setOnWatchlist] = useState(false);
    const [busy, setBusy] = useState<"watchlist" | "seen" | null>(null);
    const [actionError, setActionError] = useState(false);

    useEffect(() => {
        setOnWatchlist(false);
        setActionError(false);
    }, [movie.id]);

    const title = localizedTitle(movie, language);
    const overview = localizedOverview(movie, language);

    const toggleWatchlist = async () => {
        setBusy("watchlist");
        setActionError(false);
        try {
            await setWatchlist(movie.id, !onWatchlist);
            setOnWatchlist((v) => !v);
        } catch {
            setActionError(true);
        } finally {
            setBusy(null);
        }
    };

    const markSeen = async () => {
        setBusy("seen");
        setActionError(false);
        try {
            await markWatched(movie.id);
            scheduleFeedInvalidation(queryClient);
            onClose();
        } catch {
            setActionError(true);
        } finally {
            setBusy(null);
        }
    };

    const btnCls =
        "flex items-center justify-center gap-1 border border-border-2 py-2 font-mono text-[10px] uppercase tracking-wide text-fg-2 transition-colors hover:border-primary hover:text-primary disabled:opacity-50";

    return (
        <div className="my-3 border border-border-2 bg-bg-2 p-3 lg:hidden">
            <div className="flex gap-3">
                <InspectorPoster
                    tmdbId={movie.id}
                    title={title}
                    posterUrl={movie.poster_url}
                    vectorboxScore={movie.vectorbox_score}
                    sizes="80px"
                    className="w-20 shrink-0"
                    badgeClassName="px-1.5 py-0.5 text-[10px]"
                />
                <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex items-start justify-between gap-2">
                        <h4 className="font-display text-lg uppercase leading-tight text-fg">{title}</h4>
                        <button onClick={onClose} aria-label={t("ui.close")} className="-m-1 flex size-7 items-center justify-center text-fg-3 hover:text-fg">
                            <X className="size-4" />
                        </button>
                    </div>
                    <InspectorMeta year={movie.year} runtime={movie.runtime} letterboxdRating={movie.letterboxd_rating} className="text-[10px]" />
                    {overview && <p className="line-clamp-3 font-mono text-[11px] leading-relaxed text-fg-2">{overview}</p>}
                    <Link href={`/why/${movie.id}`} className="inline-block font-mono text-[10px] text-primary hover:underline">
                        {t("inline.why")}
                    </Link>
                </div>
            </div>
            {actionError && (
                <p role="status" aria-live="polite" className="mt-2 font-mono text-[10px] text-danger">
                    {t("ui.action_failed")}
                </p>
            )}
            <div className="mt-3 grid grid-cols-3 gap-1.5">
                <button
                    onClick={toggleWatchlist}
                    disabled={busy !== null}
                    className={cn(btnCls, onWatchlist && "border-primary bg-primary text-primary-ink hover:text-primary-ink")}
                >
                    {busy === "watchlist" ? <Loader2 className="size-3 animate-spin" /> : onWatchlist ? <Check className="size-3" /> : null}
                    {onWatchlist ? t("inline.saved") : t("inline.watchlist")}
                </button>
                <button onClick={markSeen} disabled={busy !== null} className={btnCls}>
                    {busy === "seen" ? <Loader2 className="size-3 animate-spin" /> : <Check className="size-3" />}
                    {t("inline.seen")}
                </button>
                <Link href={`/movie/${movie.id}`} className={btnCls}>
                    {t("inline.full_page")}
                </Link>
            </div>
        </div>
    );
}
