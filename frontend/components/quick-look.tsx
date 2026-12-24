"use client";

import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import Image from "next/image";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { m, AnimatePresence } from "framer-motion";
import { Check, Loader2, X } from "lucide-react";
import { getLetterboxdUrl, getMovieDetail, getTMDBImageUrl, markWatched, rejectMovie, type FeedItem } from "@/lib/api";
import type { Contributor } from "@/types/feed";
import { People, Providers, QBadge, Ratings, type Line } from "@/components/film-parts";
import { FilmReason } from "@/components/film-reason";
import { useShellCountry } from "@/components/shell/shell-context";
import { useLanguage } from "@/components/language-provider";
import { useDialogA11y } from "@/hooks/useDialogA11y";
import { useIsDesktop } from "@/hooks/useIsDesktop";
import { useWatchlist } from "@/hooks/useWatchlist";
import { invalidateFilm, scheduleFeedInvalidation } from "@/lib/feed-invalidation";
import { cn, fmtRuntime, genreLabel, isUnreleased, localizedOverview, localizedTitle, regionName, releaseText } from "@/lib/utils";

/** What the screen already knows of the film: it shows at once, and the rest arrives with the detail. */
export interface QuickLookFilm {
    tmdb_id: number;
    title: string;
    title_es?: string | null;
    year?: number | null;
    runtime?: number | null;
    overview?: string | null;
    overview_es?: string | null;
    poster_url?: string | null;
    backdrop_url?: string | null;
    genres?: string[];
    directors?: string[];
    q?: number | null;
    letterboxd_rating?: number | null;
    imdb_rating?: number | null;
    metacritic_rating?: number | null;
    /** Feed row or list it was opened from. */
    sectionId?: string;
    contributors?: Contributor[];
    /** Why the screen it was opened from shows it, when that is not a feed row. */
    reason?: Line;
}

export const feedItemToQuickLook = (item: FeedItem, sectionId = "feed"): QuickLookFilm => ({
    ...item,
    tmdb_id: item.id,
    q: item.vectorbox_score,
    sectionId,
});

const BTN =
    "flex min-h-[40px] items-center justify-center gap-2 border border-border-2 px-3 py-2 text-center font-mono text-[11px] uppercase tracking-[0.05em] transition-colors disabled:opacity-50";

function Film({ film, titleId, onClose }: { film: QuickLookFilm; titleId: string; onClose: () => void }) {
    const { language, t } = useLanguage();
    const country = useShellCountry();
    const queryClient = useQueryClient();
    const { canSave, ready, saved, toggle, failedId } = useWatchlist();
    const [sending, setSending] = useState<"watched" | "rejected" | null>(null);
    const [sendFailed, setSendFailed] = useState(false);
    const alive = useRef(true);
    useEffect(() => {
        alive.current = true;
        return () => { alive.current = false; };
    }, []);

    const id = film.tmdb_id;
    const { data: detail, isLoading } = useQuery({
        queryKey: ["movie", id, country],
        queryFn: () => getMovieDetail(id, country),
        staleTime: 10 * 60 * 1000,
    });

    const decide = async (kind: "watched" | "rejected") => {
        if (sending) return;
        setSending(kind);
        setSendFailed(false);
        try {
            await (kind === "watched" ? markWatched(id) : rejectMovie(id));
            scheduleFeedInvalidation(queryClient);
            invalidateFilm(queryClient, id);
            // Another film may be open by now: closing would take that one away.
            if (alive.current) onClose();
        } catch (e) {
            console.error(`${kind} failed`, e);
            if (alive.current) {
                setSendFailed(true);
                setSending(null);
            }
        }
    };

    const title = localizedTitle({ title: film.title, title_es: film.title_es ?? detail?.title_es }, language);
    const overview = localizedOverview(
        { overview: film.overview ?? detail?.overview, overview_es: film.overview_es ?? detail?.overview_es },
        language,
    );
    const directors = film.directors?.length ? film.directors : (detail?.directors ?? []);
    const [directedBefore, directedAfter] = t("film.by").split("{x}");
    const [castBefore, castAfter] = t("film.with").split("{x}");
    const genres = film.genres?.length ? film.genres : (detail?.genres ?? []);
    const meta = [film.year ?? detail?.year, fmtRuntime(film.runtime || detail?.runtime), genres.slice(0, 2).map((g) => genreLabel(g, t)).join(", ")].filter(Boolean);
    const backdrop = film.backdrop_url ?? detail?.backdrop_path;
    const poster = film.poster_url ?? detail?.poster_url;
    const release = film.contributors?.find((c) => c.type === "upcoming") ?? detail?.release;
    const leaving = film.contributors?.find((c) => c.type === "leaving_soon");
    const unreleased = isUnreleased(release);
    const q = unreleased ? null : (film.q ?? detail?.vectorbox_score);
    const state = detail?.user_state;
    const onList = saved.has(id);
    // A visitor has no profile to teach; in the feed even a guest does.
    const canDecide = (!!state || !!film.sectionId) && !unreleased && !state?.is_watched;

    return (
        <>
            {/* Only this scrolls: the actions stay in reach however long the film's data is. */}
            <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
                <div className="relative h-[150px] bg-bg-3 lg:h-[190px]">
                    {backdrop && <Image src={getTMDBImageUrl(backdrop, "w780")} alt="" fill className="object-cover" sizes="(min-width: 1024px) 420px, 100vw" />}
                    <div aria-hidden className="absolute inset-0 bg-gradient-to-t from-bg-2 to-transparent" />
                    <button
                        onClick={onClose}
                        aria-label={t("ui.close")}
                        className="absolute right-3 top-3 flex size-9 items-center justify-center border border-border-2 bg-bg text-fg transition-colors hover:border-primary hover:text-primary"
                    >
                        <X size={16} />
                    </button>
                </div>

                <div className="relative -mt-12 grid gap-3.5 px-4 pb-4 text-xs leading-relaxed text-fg-2">
                    <div className="flex items-end gap-3.5">
                        <div className="poster-art relative aspect-[2/3] w-24 shrink-0">
                            {poster && <Image src={getTMDBImageUrl(poster)} alt="" fill className="object-cover" sizes="96px" />}
                            <QBadge score={q} />
                        </div>
                        <div className="min-w-0 flex-1">
                            <h2 id={titleId} className="text-balance break-words font-display text-lg uppercase leading-tight tracking-tight text-fg">{title}</h2>
                            {meta.length > 0 && <p className="mt-1">{meta.join(" · ")}</p>}
                            {directors.length > 0 && (
                                <p>{directedBefore}<b className="font-semibold text-fg"><People role="director" names={directors} linked={canSave} onNavigate={onClose} /></b>{directedAfter}</p>
                            )}
                            {state?.is_watched && (
                                <p className="mt-1 inline-flex items-center gap-1 text-primary">
                                    <Check size={12} /> {t("film.seen")}
                                    {state.rating != null ? ` · ${state.rating.toLocaleString(language)}★` : ""}
                                </p>
                            )}
                        </div>
                    </div>

                    {release && (
                        <p className="border border-border-2 bg-bg-3 px-3 py-2.5 text-accent-purple">{releaseText(release, t, language, country)?.note}</p>
                    )}
                    {!unreleased && (
                        <Ratings
                            q={q}
                            letterboxd={film.letterboxd_rating ?? detail?.letterboxd_rating}
                            imdb={film.imdb_rating ?? detail?.imdb_rating}
                            metacritic={film.metacritic_rating ?? detail?.metacritic_rating}
                        />
                    )}

                    {isLoading ? (
                        <div aria-hidden className="h-6 w-40 animate-pulse bg-bg-3" />
                    ) : detail?.streaming_providers?.length ? (
                        <Providers names={detail.streaming_providers} />
                    ) : (
                        detail?.streaming_providers && !release && <p className="text-fg-3">{t("film.nowhere").replace("{x}", regionName(country, language))}</p>
                    )}
                    {leaving && <p className="text-warn">{releaseText(leaving, t, language, country)?.note}</p>}

                    {(film.sectionId || film.reason) && (
                        <p className="border border-border-2 bg-bg-3 px-3 py-2.5 text-fg-2">
                            <FilmReason tmdbId={id} contributors={film.contributors} sectionId={film.sectionId} line={film.reason} />
                            {canSave && (
                                <>
                                    {" "}
                                    <Link href={`/why/${id}`} onClick={onClose} className="whitespace-nowrap text-primary underline underline-offset-2 hover:no-underline">
                                        {t("film.breakdown")}
                                    </Link>
                                </>
                            )}
                        </p>
                    )}

                    {overview && <p>{overview}</p>}
                    {!!detail?.cast?.length && (
                        <p className="text-fg-3">{castBefore}<People role="actor" names={detail.cast.slice(0, 3)} linked={canSave} onNavigate={onClose} />{castAfter}</p>
                    )}
                    {state?.review?.trim() && (
                        <div className="border border-border-2 bg-bg-3 px-3 py-2.5">
                            <p className="mb-1 text-[11px] text-primary">{t("ql.your_review")}</p>
                            <p className="line-clamp-4">{state.review.trim()}</p>
                        </div>
                    )}
                </div>
            </div>

            <div className="grid shrink-0 grid-cols-2 gap-2 border-t border-border-2 p-4 pb-[calc(env(safe-area-inset-bottom)+16px)] lg:pb-4">
                {(sendFailed || failedId === id) && <p role="alert" className="col-span-2 font-mono text-[11px] text-danger">{t("ui.action_failed")}</p>}
                {canSave ? (
                    <button
                        onClick={() => void toggle(id)}
                        disabled={!ready}
                        className={cn(
                            BTN,
                            "col-span-2 border-primary font-bold",
                            onList ? "text-primary hover:border-danger hover:text-danger" : "bg-primary text-primary-ink hover:bg-transparent hover:text-primary",
                        )}
                    >
                        {onList && <Check size={12} />}
                        {t(onList ? "film.unsave" : "film.save")}
                    </button>
                ) : (
                    <Link href="/register" onClick={onClose} className={cn(BTN, "col-span-2 border-primary bg-primary font-bold text-primary-ink")}>
                        {t("film.sign_up")}
                    </Link>
                )}
                {canDecide && (
                    <>
                        <button onClick={() => decide("watched")} disabled={!!sending} className={cn(BTN, "text-fg hover:border-primary hover:text-primary")}>
                            {sending === "watched" ? <Loader2 size={12} className="animate-spin" /> : <Check size={12} />}
                            {t("film.mark_watched")}
                        </button>
                        <button onClick={() => decide("rejected")} disabled={!!sending} className={cn(BTN, "text-fg hover:border-danger hover:text-danger")}>
                            {sending === "rejected" ? <Loader2 size={12} className="animate-spin" /> : <X size={12} />}
                            {t("film.reject")}
                        </button>
                    </>
                )}
                <div className="col-span-2 flex justify-between gap-4 pt-1 font-mono text-[11px] text-fg-2">
                    {/* The film's page asks for an account: a visitor would land on the sign-in screen. */}
                    {canSave && (
                        <Link href={`/movie/${id}`} onClick={onClose} className="py-1 transition-colors hover:text-primary">{t("film.page")}</Link>
                    )}
                    <a href={getLetterboxdUrl(id)} target="_blank" rel="noopener noreferrer" className="py-1 transition-colors hover:text-primary">letterboxd ↗</a>
                </div>
            </div>
        </>
    );
}

/** One film, without leaving the page: a panel beside it on a wide screen, a sheet over it on a phone. */
export function QuickLook({ film, onClose }: { film: QuickLookFilm | null; onClose: () => void }) {
    const panelRef = useRef<HTMLDivElement>(null);
    // Two can be open at once: the page's and the Magic Box's.
    const titleId = useId();
    const isDesktop = useIsDesktop();
    useDialogA11y({ open: !!film, onClose, containerRef: panelRef, modal: !isDesktop, contentKey: film?.tmdb_id });

    if (typeof document === "undefined") return null;

    const away = isDesktop ? { opacity: 0, x: 24 } : { opacity: 0, y: 24 };
    return createPortal(
        <AnimatePresence>
            {film && (
                <>
                    {!isDesktop && (
                        <m.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} onClick={onClose} className="fixed inset-0 z-[80] bg-black/70" />
                    )}
                    <m.div
                        ref={panelRef}
                        initial={away}
                        animate={{ opacity: 1, x: 0, y: 0 }}
                        exit={away}
                        transition={{ duration: 0.18 }}
                        role="dialog"
                        aria-modal={!isDesktop}
                        aria-labelledby={titleId}
                        className="quick-look fixed inset-x-0 bottom-0 z-[80] flex max-h-[85dvh] flex-col border-t border-border-2 bg-bg-2 font-mono lg:left-auto lg:top-0 lg:max-h-none lg:w-[420px] lg:border-l lg:border-t-0"
                    >
                        <Film key={film.tmdb_id} film={film} titleId={titleId} onClose={onClose} />
                    </m.div>
                </>
            )}
        </AnimatePresence>,
        document.body,
    );
}
