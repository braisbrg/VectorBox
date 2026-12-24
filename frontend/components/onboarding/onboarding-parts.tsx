"use client";

import { useRef } from "react";
import Image from "next/image";
import { m, AnimatePresence } from "framer-motion";
import { X } from "lucide-react";
import { useLanguage } from "@/components/language-provider";
import { getTMDBImageUrl } from "@/lib/api";
import { useDialogA11y } from "@/hooks/useDialogA11y";
import { cn, genreLabel, localizedTitle } from "@/lib/utils";

export interface OnboardingMovie {
    tmdb_id: number;
    title: string;
    title_es?: string | null;
    year?: number;
    poster_path?: string;
    overview?: string;
    overview_es?: string | null;
    genres?: string[];
    vote_average?: number;
    vote_count?: number;
    runtime?: number;
    original_language?: string;
    vectorbox_score?: number;
}

export type Signal = "favorite" | "positive" | "neutral" | "negative";

export const SIGNAL_BUTTONS: {
    signal: Signal;
    key: "1" | "2" | "3" | "4";
    icon: string;
    label: string;
    sub: string;
    border: string;
    hover: string;
    pillHover: string;
    fav?: boolean;
}[] = [
    { signal: "negative", key: "1", icon: "✕", label: "gonb.not_for_me", sub: "gonb.not_for_me_sub", border: "border-l-danger", hover: "hover:border-danger hover:bg-danger/[0.08]", pillHover: "hover:border-danger hover:text-danger" },
    { signal: "neutral", key: "2", icon: "~", label: "gonb.ok", sub: "gonb.ok_sub", border: "border-l-fg-2", hover: "hover:border-fg-2 hover:bg-fg/[0.04]", pillHover: "hover:border-fg-3 hover:text-fg-2" },
    { signal: "positive", key: "3", icon: "★", label: "gonb.liked", sub: "gonb.liked_sub", border: "border-l-letterboxd", hover: "hover:border-letterboxd hover:bg-letterboxd/[0.08]", pillHover: "hover:border-letterboxd hover:text-letterboxd" },
    { signal: "favorite", key: "4", icon: "♥", label: "gonb.loved", sub: "gonb.loved_sub", border: "border-l-primary", hover: "hover:border-primary hover:bg-primary/[0.08]", pillHover: "hover:border-primary hover:text-primary", fav: true },
];

export const SIGNAL_REVEALS = [3, 5, 7, 10, 13];

type TFn = (key: string) => string;

export function OnboardingAside({
    ratings,
    movies,
    ratedCount,
    signalChips,
    coldStart,
    progress,
    t,
}: {
    ratings: Record<number, Signal>;
    movies: OnboardingMovie[];
    ratedCount: number;
    signalChips: string[];
    coldStart: boolean;
    progress: number;
    t: TFn;
}) {
    const { language } = useLanguage();
    return (
        <aside className="hidden space-y-4 lg:block lg:pt-1">
            <div className="eyebrow text-primary">{t("gonb.aside_title")}</div>

            <div className="border border-border-2 bg-bg-2 p-3">
                <div className="relative h-36 overflow-hidden">
                    {Object.entries(ratings).map(([tmdbId, signal]) => {
                        const id = parseInt(tmdbId, 10);
                        const movie = movies.find((mm) => mm.tmdb_id === id);
                        if (!movie) return null;
                        return (
                            <div
                                key={tmdbId}
                                className={cn(
                                    "absolute size-2",
                                    (signal === "positive" || signal === "favorite") && "bg-primary",
                                    signal === "negative" && "border border-danger",
                                    signal === "neutral" && "bg-fg-3"
                                )}
                                style={{ left: `${((id % 97) / 97) * 90 + 5}%`, top: `${((id % 53) / 53) * 80 + 10}%` }}
                                title={localizedTitle(movie, language)}
                            />
                        );
                    })}
                    {ratedCount === 0 && (
                        <div className="flex h-full items-center justify-center font-mono text-[11px] uppercase tracking-widest text-fg-3">
                            {t("gonb.rate_to_place")}
                        </div>
                    )}
                </div>
                <div className="mt-2 flex gap-3 border-t border-border pt-2 font-mono text-[10px] uppercase tracking-[0.08em] text-fg-3">
                    <span className="flex items-center gap-1"><span className="size-1.5 bg-primary" /> {t("gonb.legend_loved")}</span>
                    <span className="flex items-center gap-1"><span className="size-1.5 bg-fg-3" /> {t("gonb.legend_ok")}</span>
                    <span className="flex items-center gap-1"><span className="size-1.5 border border-danger" /> {t("gonb.not_for_me")}</span>
                </div>
            </div>

            <div className="border border-border-2 bg-bg-2 p-3">
                <div className="eyebrow mb-2">{t("gonb.signal_so_far")}</div>
                {signalChips.length > 0 ? (
                    <div className="flex flex-wrap gap-1.5">
                        {signalChips.map((g) => (
                            <span key={g} className="chip accent">{g}</span>
                        ))}
                    </div>
                ) : (
                    <p className="font-mono text-[11px] text-fg-3">
                        {t("gonb.reveal_pre")} {Math.max(0, SIGNAL_REVEALS[0] - ratedCount)} {t("gonb.reveal_post")}
                    </p>
                )}
            </div>

            {coldStart && (
                <div className="border border-border-2 bg-bg-2 p-3">
                    <div className="mb-1.5 flex items-baseline justify-between font-display text-[10px] uppercase tracking-[0.15em] text-fg-3">
                        <span>{t("gonb.start")}</span>
                        <span className="text-primary">{t("gonb.unlock_15")}</span>
                    </div>
                    <div className="h-1.5 border border-border-2 bg-bg-3">
                        <m.div className="h-full bg-primary" initial={{ width: 0 }} animate={{ width: `${progress}%` }} transition={{ duration: 0.3 }} />
                    </div>
                    <p className="mt-2 font-mono text-[10px] uppercase tracking-[0.08em] text-fg-3">{t("gonb.skips_note")}</p>
                </div>
            )}
        </aside>
    );
}

export function GuestForkBanner({
    ratedCount,
    onCreateAccount,
    onSignIn,
    onGuestExplore,
    onDismiss,
    t,
}: {
    ratedCount: number;
    onCreateAccount: () => void;
    onSignIn: () => void;
    onGuestExplore: () => void;
    onDismiss: () => void;
    t: TFn;
}) {
    return (
        <m.div
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -10 }}
            className="relative mt-8 border-2 border-primary bg-bg-2 p-5 shadow-acid-primary"
        >
            <button onClick={onDismiss} aria-label={t("gonb.dismiss_aria")} className="absolute right-2.5 top-2.5 flex size-7 items-center justify-center text-fg-3 transition-colors hover:text-fg">
                <X className="size-4" />
            </button>
            <p className="eyebrow mb-1 text-primary">{t("gonb.fork_eyebrow")}</p>
            <h3 className="font-display text-xl uppercase tracking-tight text-fg">{t("gonb.fork_title")}</h3>
            <p className="mt-1 font-mono text-[11px] text-fg-3">{ratedCount} {t("gonb.films_rated_choose")}</p>
            <div className="mt-4 grid grid-cols-1 gap-2 sm:grid-cols-2">
                <button onClick={onCreateAccount} className="bg-primary px-4 py-2.5 text-left font-display text-[11px] font-bold uppercase tracking-[0.06em] text-primary-ink">
                    {t("gonb.fork_create")}
                </button>
                <button onClick={onSignIn} className="border border-fg px-4 py-2.5 text-left font-display text-[11px] font-bold uppercase tracking-[0.06em] text-fg transition-colors hover:border-primary hover:text-primary">
                    {t("gonb.fork_signin")}
                </button>
                <button onClick={onGuestExplore} className="border border-border-2 px-4 py-2.5 text-left font-mono text-[11px] uppercase tracking-[0.06em] text-fg-2 transition-colors hover:border-fg-3 hover:text-fg">
                    {t("gonb.fork_guest")}
                </button>
                <button onClick={onDismiss} className="border border-dashed border-border-2 px-4 py-2.5 text-left font-mono text-[11px] uppercase tracking-[0.06em] text-fg-3 transition-colors hover:text-fg-2">
                    {t("gonb.fork_keep")}
                </button>
            </div>
            <p className="mt-3 font-mono text-[11px] text-fg-3">{t("gonb.fork_note")}</p>
        </m.div>
    );
}

export function OnboardingSearchModal({
    open,
    query,
    setQuery,
    loading,
    results,
    ratings,
    onClose,
    onRate,
    onLook,
    t,
}: {
    open: boolean;
    query: string;
    setQuery: (v: string) => void;
    loading: boolean;
    results: OnboardingMovie[];
    ratings: Record<number, Signal>;
    onClose: () => void;
    onRate: (movie: OnboardingMovie, signal: Signal) => void;
    onLook: (movie: OnboardingMovie) => void;
    t: TFn;
}) {
    const { language } = useLanguage();
    const dialogRef = useRef<HTMLDivElement>(null);
    useDialogA11y({ open, onClose, containerRef: dialogRef });

    return (
        <AnimatePresence>
            {open && (
                <m.div
                    initial={{ opacity: 0 }}
                    animate={{ opacity: 1 }}
                    exit={{ opacity: 0 }}
                    transition={{ duration: 0.15 }}
                    className="modal-layer fixed inset-0 z-50 flex items-start justify-center bg-bg/90 px-4 pt-20"
                    onClick={onClose}
                >
                    <div
                        ref={dialogRef}
                        className="w-full max-w-lg border-2 border-primary bg-bg"
                        onClick={(e) => e.stopPropagation()}
                        role="dialog"
                        aria-modal="true"
                        aria-label={t("gonb.search")}
                    >
                        <div className="flex items-center border-b border-border-2 px-4 py-3 transition-colors focus-within:border-b-primary">
                            <span className="mr-3 font-display text-xs text-primary">⌕</span>
                            <input
                                value={query}
                                onChange={(e) => setQuery(e.target.value)}
                                aria-label={t("gonb.search_ph")}
                                placeholder={t("gonb.search_ph")}
                                className="flex-1 bg-transparent font-mono text-base text-fg outline-none placeholder:text-fg-3 sm:text-sm"
                            />
                            <button onClick={onClose} aria-label={t("gonb.dismiss_aria")} className="ml-3 flex min-h-[28px] items-center border border-border-2 bg-bg-3 px-2 py-0.5 font-display text-[10px] text-fg-2">
                                esc
                            </button>
                        </div>

                        <div className="max-h-96 overflow-y-auto">
                            {loading && <div className="animate-pulse p-4 font-mono text-xs text-fg-3">{t("gonb.searching")}</div>}
                            {!loading && results.map((movie) => (
                                <div key={movie.tmdb_id} className="flex gap-3 border-b border-border p-3 last:border-0">
                                    <button type="button" aria-haspopup="dialog" onClick={() => onLook(movie)} className="group flex min-w-0 flex-1 gap-3 text-left">
                                        {movie.poster_path && (
                                            <Image src={getTMDBImageUrl(movie.poster_path, "w92")} alt="" width={40} height={56} className="h-14 w-10 flex-shrink-0 border border-border-2 object-cover transition-colors group-hover:border-primary" />
                                        )}
                                        <span className="block min-w-0 flex-1">
                                            <span className="block truncate font-mono text-xs text-fg transition-colors group-hover:text-primary">{localizedTitle(movie, language)}</span>
                                            <span className="block font-mono text-[11px] text-fg-3">
                                                {[movie.year, movie.genres?.slice(0, 2).map((g) => genreLabel(g, t)).join("/")].filter(Boolean).join(" · ")}
                                            </span>
                                        </span>
                                    </button>
                                    <div className="flex flex-shrink-0 gap-1 self-center">
                                        {SIGNAL_BUTTONS.map(({ signal, icon, label, pillHover }) => {
                                            const active = ratings[movie.tmdb_id] === signal;
                                            return (
                                                <button
                                                    key={signal}
                                                    aria-label={t(label)}
                                                    aria-pressed={active}
                                                    onClick={() => onRate(movie, signal)}
                                                    className={cn(
                                                        "flex size-7 items-center justify-center border font-mono text-xs transition-colors",
                                                        active ? "border-primary text-primary" : `border-border-2 text-fg-3 ${pillHover}`
                                                    )}
                                                >
                                                    {icon}
                                                </button>
                                            );
                                        })}
                                    </div>
                                </div>
                            ))}
                            {!loading && query.trim().length >= 2 && results.length === 0 && (
                                <div className="p-4 font-mono text-xs text-fg-3">{t("gonb.no_results_for")} &quot;{query.toUpperCase()}&quot;</div>
                            )}
                            {!loading && query.trim().length < 2 && (
                                <div className="p-4 font-mono text-[11px] uppercase tracking-wider text-fg-3">{t("gonb.min_chars")}</div>
                            )}
                        </div>
                    </div>
                </m.div>
            )}
        </AnimatePresence>
    );
}
