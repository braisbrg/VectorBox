"use client";

import { useState } from "react";
import Image from "next/image";
import Link from "next/link";
import { Bookmark, Check, Loader2, X } from "lucide-react";
import { getLetterboxdUrl, getTMDBImageUrl } from "@/lib/api";
import { cn, fmtRuntime, roundedQ } from "@/lib/utils";
import type { InspectorAction } from "@/hooks/useInspectorActions";
import { useLanguage } from "@/components/language-provider";

interface InspectorPosterProps {
    tmdbId: number;
    title: string;
    posterUrl?: string | null;
    vectorboxScore?: number | null;
    sizes?: string;
    priority?: boolean;
    className?: string;
    badgeClassName?: string;
}

export function InspectorPoster({
    tmdbId,
    title,
    posterUrl,
    vectorboxScore,
    sizes = "192px",
    priority = false,
    className,
    badgeClassName,
}: InspectorPosterProps) {
    const q = roundedQ(vectorboxScore);
    return (
        <Link
            href={getLetterboxdUrl(tmdbId)}
            target="_blank"
            rel="noopener noreferrer"
            className={cn("poster-art relative block aspect-[2/3] overflow-hidden border border-border-2 bg-bg-3", className)}
        >
            {posterUrl ? (
                <Image src={getTMDBImageUrl(posterUrl)} alt={title} fill className="object-cover" sizes={sizes} priority={priority} />
            ) : (
                <div className="flex size-full items-center justify-center font-display text-2xl text-fg/10">VBX</div>
            )}
            {q !== null && (
                <span
                    className={cn(
                        "absolute right-0 top-0 bg-primary px-2 py-0.5 font-display text-xs font-bold tracking-[0.04em] text-primary-ink",
                        badgeClassName,
                    )}
                >
                    Q{q}
                </span>
            )}
        </Link>
    );
}

interface InspectorMetaProps {
    year?: number | null;
    runtime?: number | null;
    letterboxdRating?: number | null;
    className?: string;
}

export function InspectorMeta({ year, runtime, letterboxdRating, className }: InspectorMetaProps) {
    const parts = [
        year ? String(year) : null,
        fmtRuntime(runtime, false),
        letterboxdRating != null ? `★ ${letterboxdRating.toFixed(1)}` : null,
    ].filter((x): x is string => Boolean(x));

    if (!parts.length) return null;
    return (
        <div className={cn("flex flex-wrap items-center gap-1.5 font-mono text-[11px] text-fg-3", className)}>
            {parts.map((part, idx) => (
                <span key={idx} className="inline-flex items-center gap-1.5">
                    {idx > 0 && <span>·</span>}
                    <span>{part}</span>
                </span>
            ))}
        </div>
    );
}

interface InspectorProvidersProps {
    providers?: string[] | null;
    countryCode?: string;
    max?: number;
    showHeader?: boolean;
    showJustWatch?: boolean;
    className?: string;
}

export function InspectorProviders({
    providers,
    countryCode,
    max = 5,
    showHeader = true,
    showJustWatch = true,
    className,
}: InspectorProvidersProps) {
    const { t } = useLanguage();
    if (!providers?.length) return null;
    return (
        <div className={cn("space-y-1.5", className)}>
            {showHeader && (
                <div className="text-[11px] font-bold uppercase tracking-widest text-fg-3">
                    {">"} {t("insp.available_on")}
                    {countryCode ? ` · ${countryCode}` : ""}
                </div>
            )}
            <div className="flex flex-wrap gap-1">
                {providers.slice(0, max).map((p) => (
                    <span key={p} className="border border-border-2 bg-bg-2 px-1.5 py-0.5 font-mono text-[11px] lowercase text-fg-2">
                        {p}
                    </span>
                ))}
            </div>
            {showJustWatch && <p className="text-[10px] normal-case text-fg-3">{t("insp.justwatch")}</p>}
        </div>
    );
}

interface InspectorActionsProps {
    tmdbId: number;
    /** Each may resolve to whether it worked (useInspectorActions does). */
    onWatchlist?: (id: number) => unknown;
    onMarkWatched?: (id: number) => unknown;
    onReject?: (id: number) => unknown;
    actionLoading?: InspectorAction;
}

export function InspectorActions({
    tmdbId,
    onWatchlist,
    onMarkWatched,
    onReject,
    actionLoading,
}: InspectorActionsProps) {
    const { t } = useLanguage();
    const busy = Boolean(actionLoading);
    const [failedId, setFailedId] = useState<number | null>(null);
    const [savedId, setSavedId] = useState<number | null>(null);
    const saved = savedId === tmdbId;
    const act = async (action: (id: number) => unknown) => {
        setFailedId(null);
        const ok = await action(tmdbId);
        if (ok === false) setFailedId(tmdbId);
        return ok;
    };
    const btnCls =
        "flex w-full items-center justify-center gap-2 border border-border-2 bg-bg-2 px-3 py-2 text-fg transition-colors disabled:opacity-50";

    return (
        <div className="space-y-2">
            {onWatchlist && (
                <button
                    onClick={async () => { if (await act(onWatchlist)) setSavedId(tmdbId); }}
                    disabled={busy || saved}
                    className={cn(btnCls, "hover:border-primary hover:text-primary")}
                >
                    {actionLoading === "watchlist" ? <Loader2 className="size-3.5 animate-spin" /> : saved ? <Check className="size-3.5" /> : <Bookmark className="size-3.5" />}
                    <span className="text-[11px] font-bold uppercase tracking-widest">
                        {">"} {t(saved ? "ql.on_watchlist" : "insp.watchlist")}
                    </span>
                </button>
            )}
            {onMarkWatched && (
                <button
                    onClick={() => act(onMarkWatched)}
                    disabled={busy}
                    className={cn(btnCls, "hover:border-primary hover:text-primary")}
                >
                    {actionLoading === "watched" ? <Loader2 className="size-3.5 animate-spin" /> : <Check className="size-3.5" />}
                    <span className="text-[11px] font-bold uppercase tracking-widest">
                        {">"} {t("insp.mark_watched")}
                    </span>
                </button>
            )}
            {onReject && (
                <button
                    onClick={() => act(onReject)}
                    disabled={busy}
                    className={cn(btnCls, "hover:border-danger hover:text-danger")}
                >
                    {actionLoading === "rejected" ? <Loader2 className="size-3.5 animate-spin" /> : <X className="size-3.5" />}
                    <span className="text-[11px] font-bold uppercase tracking-widest">
                        {">"} {t("insp.not_interested")}
                    </span>
                </button>
            )}
            {failedId === tmdbId && <p role="alert" className="text-[11px] text-danger">{t("ui.action_failed")}</p>}
        </div>
    );
}
