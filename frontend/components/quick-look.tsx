"use client";

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { m, AnimatePresence } from "framer-motion";
import { X, Check } from "lucide-react";
import { AxiosError } from "axios";
import { getLetterboxdUrl, getMovieDetail, setWatchlist } from "@/lib/api";
import { InspectorPoster } from "@/components/inspector-parts";
import { useLanguage } from "@/components/language-provider";
import { useDialogA11y } from "@/hooks/useDialogA11y";
import { cn, fmtRuntime, genreLabel, localizedOverview, localizedTitle } from "@/lib/utils";

export interface QuickLookFilm {
    tmdb_id: number;
    title: string;
    year?: number;
    runtime?: number;
    overview?: string;
    poster_url?: string | null;
    q?: number | null;
    contextLine?: string;
}

interface QuickLookProps {
    film: QuickLookFilm | null;
    context: "mlt" | "grp" | "magic" | "space";
    onClose: () => void;
}

const CONTEXT_LABEL: Record<QuickLookProps["context"], string> = {
    mlt: "similars",
    grp: "group rec",
    magic: "magic box",
    space: "vector space",
};

export function QuickLook({ film, context, onClose }: QuickLookProps) {
    const { language, t } = useLanguage();
    const [onWatchlist, setOnWatchlist] = useState(false);
    const [saving, setSaving] = useState(false);
    const [needsAuth, setNeedsAuth] = useState(false);
    const [saveFailed, setSaveFailed] = useState(false);
    const dialogRef = useRef<HTMLDivElement>(null);

    const { data: detail } = useQuery({
        queryKey: ["movie", film?.tmdb_id],
        queryFn: () => getMovieDetail(film!.tmdb_id),
        enabled: !!film,
        staleTime: 10 * 60 * 1000,
    });

    useEffect(() => {
        setNeedsAuth(false);
        setSaveFailed(false);
        setOnWatchlist(Boolean(detail?.user_state?.is_watchlist));
    }, [film?.tmdb_id, detail?.user_state?.is_watchlist]);

    useDialogA11y({ open: !!film, onClose, containerRef: dialogRef });

    const addWatchlist = async () => {
        if (!film || saving) return;
        setSaving(true);
        setSaveFailed(false);
        try {
            await setWatchlist(film.tmdb_id, !onWatchlist);
            setOnWatchlist((v) => !v);
        } catch (e) {
            if ((e as AxiosError).response?.status === 401) setNeedsAuth(true);
            else {
                console.error("watchlist toggle failed", e);
                setSaveFailed(true);
            }
        } finally {
            setSaving(false);
        }
    };

    const director = detail?.directors?.[0];
    const genres = detail?.genres ?? [];
    const displayTitle = film ? localizedTitle({ title: film.title, title_es: detail?.title_es }, language) : "";
    const displayOverview = film
        ? localizedOverview({ overview: film.overview ?? detail?.overview, overview_es: detail?.overview_es }, language)
        : undefined;
    const runtimeStr = fmtRuntime(film?.runtime);

    if (typeof document === "undefined") return null;

    return createPortal(
        <AnimatePresence>
            {film && (
                <>
                    <m.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} onClick={onClose} className="fixed inset-0 z-[80] bg-black/70" />
                    <m.div
                        ref={dialogRef}
                        initial={{ opacity: 0, y: 24 }}
                        animate={{ opacity: 1, y: 0 }}
                        exit={{ opacity: 0, y: 24 }}
                        transition={{ duration: 0.18 }}
                        role="dialog"
                        aria-modal="true"
                        aria-labelledby="quick-look-title"
                        className={cn(
                            "fixed z-[80] border border-border-2 bg-bg-2 font-mono shadow-acid",
                            "inset-x-0 bottom-0 max-h-[85vh] overflow-y-auto",
                            "lg:inset-auto lg:left-1/2 lg:top-1/2 lg:w-[560px] lg:max-w-[92vw] lg:-translate-x-1/2 lg:-translate-y-1/2"
                        )}
                    >
                        <div className="flex items-center justify-between border-b border-border-2 px-4 py-3">
                            <span className="font-display text-[11px] uppercase tracking-[0.2em] text-fg-3">
                                quick-look · <span className="text-primary">{CONTEXT_LABEL[context]}</span>
                            </span>
                            <button onClick={onClose} aria-label={t("ui.close")} className="-m-1 flex size-7 items-center justify-center text-fg-3 transition-colors hover:text-primary">
                                <X size={16} />
                            </button>
                        </div>

                        <div className="flex gap-4 p-4">
                            <InspectorPoster tmdbId={film.tmdb_id} title={displayTitle} posterUrl={film.poster_url} vectorboxScore={film.q} sizes="128px" className="w-28 shrink-0 sm:w-32" />
                            <div className="min-w-0 flex-1">
                                <h2 id="quick-look-title" className="font-display text-xl uppercase leading-tight tracking-tight text-fg">{displayTitle}</h2>
                                <div className="mt-1 font-mono text-[11px] text-fg-3">
                                    {film.year || "????"}{runtimeStr ? ` · ${runtimeStr}` : ""}
                                </div>
                                {(director || detail?.imdb_rating != null || detail?.user_state?.is_watched) && (
                                    <div className="mt-1.5 flex flex-wrap items-center gap-x-2.5 gap-y-1 font-mono text-[11px] text-fg-2">
                                        {director && <span>dir. {director}</span>}
                                        {detail?.imdb_rating != null && <span className="text-fg-3">IMDb {detail.imdb_rating}</span>}
                                        {detail?.metacritic_rating != null && <span className="text-fg-3">Meta {detail.metacritic_rating}</span>}
                                        {detail?.user_state?.is_watched && (
                                            <span className="inline-flex items-center gap-1 border border-border-2 px-1.5 py-0.5 text-[10px] uppercase text-primary">
                                                <Check size={10} /> {t("ql.already_seen")}
                                                {detail.user_state.rating != null ? ` · ${detail.user_state.rating}★` : ""}
                                            </span>
                                        )}
                                    </div>
                                )}
                                {genres.length > 0 && (
                                    <div className="mt-2 flex flex-wrap gap-1">
                                        {genres.slice(0, 4).map((g) => (
                                            <span key={g} className="border border-border-2 px-1.5 py-0.5 text-[10px] uppercase tracking-wide text-fg-3">{genreLabel(g, t)}</span>
                                        ))}
                                    </div>
                                )}
                                {detail?.streaming_providers && detail.streaming_providers.length > 0 && (
                                    <div className="mt-2 flex flex-wrap items-center gap-1">
                                        <span className="font-mono text-[10px] uppercase tracking-widest text-fg-3">{t("ql.on")}</span>
                                        {detail.streaming_providers.slice(0, 4).map((p) => (
                                            <span key={p} className="border border-primary bg-primary/10 px-1.5 py-0.5 font-mono text-[10px] lowercase text-primary">{p}</span>
                                        ))}
                                    </div>
                                )}
                                {film.contextLine && (
                                    <div className="mt-2 border border-dashed border-border-2 bg-bg-3 px-2 py-1.5 font-mono text-[11px] text-primary">
                                        {film.contextLine}
                                    </div>
                                )}
                                {displayOverview && (
                                    <p className="mt-3 line-clamp-4 font-mono text-[11px] leading-relaxed text-fg-2">{displayOverview}</p>
                                )}
                                {detail?.user_state?.review?.trim() && (
                                    <div className="mt-2.5 border-l-2 border-primary bg-bg-3 px-2.5 py-2">
                                        <div className="mb-1 font-mono text-[10px] uppercase tracking-widest text-primary">
                                            {t("ql.your_review")}
                                        </div>
                                        <p className="line-clamp-3 font-mono text-[11px] leading-relaxed text-fg-2">
                                            {detail.user_state.review.trim()}
                                        </p>
                                    </div>
                                )}
                                {detail?.tagline && <p className="mt-2 font-mono text-[11px] text-primary">“{detail.tagline}”</p>}
                            </div>
                        </div>

                        <div className="grid grid-cols-2 gap-2 border-t border-border-2 p-4">
                            {saveFailed && <p role="alert" className="col-span-2 font-mono text-[11px] text-danger">{t("ui.action_failed")}</p>}
                            {needsAuth ? (
                                <Link href="/register" onClick={onClose} className="flex min-h-[40px] items-center justify-center border border-primary bg-primary px-3 py-2 font-mono text-[11px] font-bold uppercase tracking-[0.05em] text-primary-ink">
                                    {t("ql.sign_up")}
                                </Link>
                            ) : (
                                <button
                                    onClick={addWatchlist}
                                    disabled={saving}
                                    className={cn(
                                        "flex min-h-[40px] items-center justify-center gap-2 border px-3 py-2 font-mono text-[11px] font-bold uppercase tracking-[0.05em] transition-colors disabled:opacity-50",
                                        onWatchlist ? "border-primary bg-transparent text-primary" : "border-primary bg-primary text-primary-ink hover:bg-transparent hover:text-primary"
                                    )}
                                >
                                    {onWatchlist ? <><Check size={12} /> {t("ql.on_watchlist")}</> : t("ql.add_watchlist")}
                                </button>
                            )}
                            <a href={getLetterboxdUrl(film.tmdb_id)} target="_blank" rel="noopener noreferrer" className="flex min-h-[40px] items-center justify-center border border-border-2 px-3 py-2 font-mono text-[11px] uppercase tracking-[0.05em] text-fg transition-colors hover:border-primary hover:text-primary">
                                letterboxd ↗
                            </a>
                            <Link href={`/movie/${film.tmdb_id}`} onClick={onClose} className="col-span-2 flex min-h-[40px] items-center justify-center border border-border-2 px-3 py-2 font-mono text-[11px] uppercase tracking-[0.1em] text-fg-2 transition-colors hover:border-primary hover:text-primary">
                                {t("ql.full_page")}
                            </Link>
                        </div>
                    </m.div>
                </>
            )}
        </AnimatePresence>,
        document.body
    );
}
