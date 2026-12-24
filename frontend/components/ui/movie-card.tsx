"use client";

import Image from "next/image";
import Link from "next/link";
import { memo, useState } from "react";
import { Bookmark, Check, Loader2, X } from "lucide-react";
import type { Contributor } from "@/types/feed";
import { getLetterboxdUrl, getTMDBImageUrl } from "@/lib/api";
import { QBadge } from "@/components/film-parts";
import { useShellCountry } from "@/components/shell/shell-context";
import { cn, fmtRuntime, isUnreleased, localizedTitle, releaseText } from "@/lib/utils";
import { useLanguage } from "@/components/language-provider";

export interface MovieCardProps {
    id: number;
    title: string;
    posterPath?: string | null;
    year?: number | null;
    runtime?: number | null;
    vectorbox_score?: number | null;
    title_es?: string | null;
    onInspect?: (id: number) => void;
    onToggleSave?: (id: number) => void;
    onReject?: (id: number) => void;
    onMarkWatched?: (id: number) => void;
    priority?: boolean;
    className?: string;
    contributors?: Contributor[];
    isSaved?: boolean;
    isRejecting?: boolean;
    isMarkingWatched?: boolean;
}

/** "estreno 25 dic", "3 días en filmin": the only two things a poster is ever labelled with. */
function StatusBadge({ of, besideQ }: { of: Contributor; besideQ: boolean }) {
    const { t, language } = useLanguage();
    const country = useShellCountry();
    return (
        <span
            className={cn(
                "absolute left-0 top-0 z-10 px-1.5 py-1 font-display text-[10px] font-bold uppercase leading-tight tracking-[0.04em] text-black",
                of.type === "leaving_soon" ? "bg-warn" : "bg-accent-purple",
                besideQ ? "max-w-[calc(100%-36px)]" : "max-w-full",
            )}
        >
            {releaseText(of, t, language, country)?.badge}
        </span>
    );
}

export const MovieCard = memo(function MovieCard({
    id,
    title,
    posterPath,
    year,
    runtime,
    vectorbox_score,
    title_es,
    onInspect,
    onToggleSave,
    onReject,
    onMarkWatched,
    priority = false,
    className = "",
    isSaved = false,
    isRejecting = false,
    isMarkingWatched = false,
    contributors,
}: MovieCardProps) {
    const [imageError, setImageError] = useState(false);
    const { language, t } = useLanguage();

    const displayTitle = localizedTitle({ title, title_es }, language);
    const status = contributors?.find((c) => c.type === "upcoming" || c.type === "leaving_soon");
    const q = isUnreleased(status) ? null : vectorbox_score;

    const actions = [
        { icon: Bookmark, name: t(isSaved ? "film.unsave_aria" : "film.save_aria"), tone: "hover:text-primary", run: onToggleSave, busy: false, on: isSaved },
        { icon: Check, name: t("film.mark_watched"), tone: "hover:text-primary", run: onMarkWatched, busy: isMarkingWatched, on: false },
        { icon: X, name: t("film.reject"), tone: "hover:text-danger", run: onReject, busy: isRejecting, on: false },
    ].filter((a) => a.run);

    return (
        <article className={cn("group relative w-full", className)}>
            <div className="poster-art relative aspect-[2/3] w-full overflow-hidden border border-border-2">
                {!imageError && posterPath ? (
                    <Image
                        src={getTMDBImageUrl(posterPath)}
                        alt=""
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

                <QBadge score={q} />
                {status && <StatusBadge of={status} besideQ={!!q} />}

                {/* A sibling of the link, never inside it: no buttons within a link for the keyboard. */}
                {actions.length > 0 && (
                    /* Not on touch screens: there it never shows, but a tap still pressed it. */
                    <div className="absolute inset-x-0 bottom-0 z-20 hidden h-[33px] divide-x divide-border-2 border-t border-border-2 bg-black/85 opacity-0 transition-opacity focus-within:opacity-100 group-hover:opacity-100 [@media(hover:hover)]:flex">
                        {actions.map(({ icon: Icon, name, tone, run, busy, on }) => (
                            <button
                                key={name}
                                type="button"
                                title={name}
                                aria-label={`${name}: ${displayTitle}`}
                                disabled={busy}
                                onClick={() => run!(id)}
                                className={cn("flex flex-1 items-center justify-center transition-colors hover:bg-white/10 disabled:opacity-40", on ? "text-primary" : "text-fg", tone)}
                            >
                                {busy ? <Loader2 className="size-4 animate-spin" /> : <Icon className="size-4" fill={on ? "currentColor" : "none"} />}
                            </button>
                        ))}
                    </div>
                )}
            </div>

            <div className="flex min-h-[25px] items-center justify-between border border-t-0 border-border-2 bg-bg-3 px-[7px] py-[5px] font-display text-[10px] tracking-[0.04em] text-fg-2 md:text-[11px]">
                <span>{year}</span>
                <span>{fmtRuntime(runtime)}</span>
            </div>

            {/* Stretched link covers poster + strip + title cleanly with one tab stop */}
            <Link
                href={getLetterboxdUrl(id)}
                target="_blank"
                rel="noopener noreferrer"
                aria-haspopup={onInspect ? "dialog" : undefined}
                className="mt-1.5 line-clamp-2 min-h-[2.6em] font-mono text-[11px] leading-[1.3] text-fg transition-colors after:absolute after:inset-0 after:z-10 group-hover:text-primary md:text-[12px]"
                onClick={(e) => {
                    // Ctrl/⌘/Shift + click still opens Letterboxd in another tab.
                    if (onInspect && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
                        e.preventDefault();
                        onInspect(id);
                    }
                }}
            >
                {displayTitle}
            </Link>
        </article>
    );
});
