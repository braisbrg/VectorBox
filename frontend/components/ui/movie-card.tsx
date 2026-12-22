"use client";

import Image from "next/image";
import Link from "next/link";
import { memo, useState } from "react";
import type { Contributor } from "@/types/feed";
import { getTMDBImageUrl } from "@/lib/api";
import { cn, fmtRuntime, localizedTitle, releaseText } from "@/lib/utils";
import { useLanguage } from "@/components/language-provider";

export interface MovieCardProps {
    id: number;
    title: string;
    posterPath?: string | null;
    year?: number;
    runtime?: number;
    vectorbox_score?: number;
    title_es?: string;
    onInspect?: (id: number, contributors?: Contributor[]) => void;
    onReject?: (id: number) => void;
    onMarkWatched?: (id: number) => void;
    priority?: boolean;
    className?: string;
    contributors?: Contributor[];
    href?: string;
    isRejecting?: boolean;
    isMarkingWatched?: boolean;
    /** Override the HUD's right slot (default ★ rating) — e.g. provider name on watchlist. */
    hudRight?: string;
}

// Status badge tones (handoff: restricted to upcoming · #1 today · leaving soon)
const STATUS_TONE: Record<string, string> = {
    upcoming: "bg-accent-purple text-black",
    "top-pick": "bg-primary text-primary-ink",
    "leaving-soon": "bg-warn text-black",
};

export const MovieCard = memo(function MovieCard({
    id,
    title,
    posterPath,
    year,
    runtime,
    vectorbox_score,
    title_es,
    onInspect,
    onReject,
    onMarkWatched,
    priority = false,
    className = "",
    href,
    isRejecting = false,
    isMarkingWatched = false,
    contributors,
    hudRight,
}: MovieCardProps) {
    const [imageError, setImageError] = useState(false);
    const { language, t } = useLanguage();

    const displayTitle = localizedTitle({ title, title_es }, language);
    // Q is the VectorBox QUALITY score — never fall back to match_score
    // (similarity), so unscored films (e.g. upcoming "On Your Radar") show no Q.
    const q = vectorbox_score;

    const badged = contributors?.find((c) => c.type === "upcoming" || c.type === "leaving_soon");
    const status = badged
        ? { label: releaseText(badged, t, language)?.badge, tone: badged.type === "leaving_soon" ? "leaving-soon" : "upcoming" }
        : undefined;

    const movieLink = href || `https://letterboxd.com/tmdb/${id}/`;

    const triad = [
        { key: "×", title: t("ui.not_interested"), tone: "text-danger", onClick: () => onReject?.(id), loading: isRejecting, show: !!onReject },
        { key: "✓", title: t("ui.watched"), tone: "text-primary", onClick: () => onMarkWatched?.(id), loading: isMarkingWatched, show: !!onMarkWatched },
        { key: "i", title: t("ui.inspect"), tone: "text-fg", onClick: () => onInspect?.(id, contributors), loading: false, show: !!onInspect },
    ].filter((b) => b.show);

    return (
        <article className={cn("group relative w-full", className)}>
            {/* poster */}
            <div className="poster-art relative aspect-[2/3] w-full overflow-hidden border border-border-2">
                {!imageError && posterPath ? (
                    <Image
                        src={getTMDBImageUrl(posterPath)}
                        alt={displayTitle}
                        fill
                        className="object-cover transition-[filter] duration-150 group-hover:brightness-110"
                        sizes="(max-width: 767px) 118px, 180px"
                        priority={priority}
                        onError={() => setImageError(true)}
                    />
                ) : (
                    <div className="flex size-full items-center justify-center font-display text-3xl tracking-[0.1em] text-fg/5">
                        VBX
                    </div>
                )}

                {q != null && q > 0 && !status && (
                    <span className="absolute right-0 top-0 z-10 bg-primary px-[7px] py-[3px] font-display text-[11px] font-bold leading-none tracking-[0.04em] text-primary-ink">
                        Q{Math.round(q)}
                    </span>
                )}

                {status && (
                    <span
                        className={cn(
                            "absolute left-1.5 top-1.5 z-10 px-1.5 py-0.5 font-display text-[10px] font-bold uppercase leading-none tracking-[0.08em]",
                            STATUS_TONE[status.tone]
                        )}
                    >
                        {status.label}
                    </span>
                )}

                {/* Triad stays z-20 sibling (never nested inside <Link>) so keyboard/SR never see interactive buttons inside a link */}
                {triad.length > 0 && (
                    <div className="absolute inset-y-0 right-0 z-20 flex w-[34px] flex-col border-l border-border-2 bg-black/80 opacity-0 transition-opacity focus-within:opacity-100 group-hover:opacity-100">
                        {triad.map((b, i) => (
                            <button
                                key={b.title}
                                type="button"
                                title={b.title}
                                aria-label={`${b.title}: ${displayTitle}`}
                                disabled={b.loading}
                                onClick={(e) => {
                                    e.preventDefault();
                                    e.stopPropagation();
                                    b.onClick();
                                }}
                                className={cn(
                                    "flex min-h-[28px] flex-1 items-center justify-center font-display text-sm transition-colors hover:bg-white/10 disabled:opacity-40",
                                    i > 0 && "border-t border-border-2",
                                    b.tone
                                )}
                            >
                                {b.loading ? "·" : b.key}
                            </button>
                        ))}
                    </div>
                )}
            </div>

            {/* HUD strip — runtime · (year | ★ letterboxd on the popular row) */}
            <div className="flex items-center justify-between border border-t-0 border-border-2 bg-bg-3 px-[7px] py-[5px] font-display text-[10px] tracking-[0.04em] md:text-[11px]">
                <span className="text-fg-2">{fmtRuntime(runtime, true)}</span>
                <span className="text-fg-2">{hudRight ?? (year || "????")}</span>
            </div>

            {/* Stretched link covers poster + HUD + title cleanly with one tab stop */}
            <Link
                href={movieLink}
                target="_blank"
                rel="noopener noreferrer"
                className="mt-1.5 block truncate font-mono text-[11px] leading-tight text-fg transition-colors after:absolute after:inset-0 after:z-10 group-hover:text-primary md:text-[12px]"
                onClick={(e) => {
                    if (onInspect && typeof window !== "undefined" && window.matchMedia("(max-width: 1023px)").matches) {
                        e.preventDefault();
                        onInspect(id, contributors);
                    }
                }}
            >
                {displayTitle}
            </Link>
        </article>
    );
});
