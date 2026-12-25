"use client";

// Movie dossier (handoff V2 surface): backdrop hero + poster/ratings/actions +
// synopsis + why-this panel + full-width more-like-this bottom row (each card
// opens QuickLook).

import { Fragment, useRef, useState } from "react";
import { isAxiosError } from "axios";
import { AcidError } from "@/components/ui/acid-error";
import Image from "next/image";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, X, Loader2, ChevronLeft, ChevronRight } from "lucide-react";
import {
    getMovieDetail,
    getWhy,
    getSimilarMovies,
    getTMDBImageUrl,
    getLetterboxdUrl,
    markWatched,
    rejectMovie,
    MovieDetail,
    SimilarMovie,
} from "@/lib/api";
import { useLanguage, useLocalFields } from "@/components/language-provider";
import { useOpenShell } from "@/components/shell/shell-context";
import { useContextualBack } from "@/lib/use-back";
import { SubScreenHeader } from "@/components/shell/sub-screen-header";
import { invalidateFilm, scheduleFeedInvalidation } from "@/lib/feed-invalidation";
import { AnchorList, BreakdownCta } from "@/components/why-breakdown";
import { People, Providers, QBadge, Ratings } from "@/components/film-parts";
import { FilmReason, whyReason } from "@/components/film-reason";
import { MovieCard } from "@/components/ui/movie-card";
import { useWatchlist } from "@/hooks/useWatchlist";
import { cn, fmtPct, fmtRuntime, genreLabel, isUnreleased, localizedOverview, localizedTitle, regionName, releaseText } from "@/lib/utils";

/** `film` is what the server already read, for a visitor: it shows while the browser asks. */
export function MovieDossier({ tmdbId, film }: { tmdbId: number; film: MovieDetail | null }) {
    const { language, t } = useLanguage();
    const { countryCode, look } = useOpenShell();
    const queryClient = useQueryClient();
    const { canSave, ready, saved, toggle, failedId } = useWatchlist();
    const home = canSave ? "/feed" : "/";
    const goBack = useContextualBack(home);

    const { data: movie, isLoading, error, refetch } = useQuery({
        queryKey: ["movie", tmdbId, countryCode],
        queryFn: () => getMovieDetail(tmdbId, countryCode),
        placeholderData: film ?? undefined,
        staleTime: 10 * 60 * 1000,
    });
    const localFields = useLocalFields();
    const { data: why } = useQuery({
        queryKey: ["why", tmdbId],
        queryFn: () => getWhy(tmdbId),
        enabled: canSave,
        select: localFields,
        staleTime: 10 * 60 * 1000,
        retry: 1,
    });
    const { data: similar } = useQuery({
        queryKey: ["similar", tmdbId],
        queryFn: () => getSimilarMovies(tmdbId, 12),
        staleTime: 10 * 60 * 1000,
    });

    // Decisión tomada en ESTA sesión, para que el botón desaparezca al instante.
    const [justDecided, setJustDecided] = useState<"watched" | "rejected" | null>(null);
    const [action, setAction] = useState<"watched" | "rejected" | null>(null);
    const [actionError, setActionError] = useState(false);
    // more-like-this row scroller (same arrow pattern as MovieCarousel)
    const similarRef = useRef<HTMLDivElement>(null);
    const scrollSimilar = (dir: "left" | "right") => {
        const el = similarRef.current;
        if (el) el.scrollBy({ left: dir === "left" ? -el.offsetWidth / 2 : el.offsetWidth / 2, behavior: "smooth" });
    };

    if (isLoading) {
        return (
            <div className="flex items-center justify-center py-32 font-mono text-xs uppercase tracking-widest text-fg-3">
                {t("ui.loading")}
            </div>
        );
    }
    if (!movie && error && !(isAxiosError(error) && error.response?.status === 404)) {
        return <AcidError onRetry={() => refetch()} />;
    }
    if (!movie) {
        return (
            <div className="py-32 text-center font-mono text-xs uppercase tracking-widest text-fg-3">
                {t("dossier.not_found")} ·{" "}
                <button onClick={goBack} className="text-primary hover:underline">
                    {t("ui.back")}
                </button>
            </div>
        );
    }

    const title = localizedTitle(movie, language);
    const overview = localizedOverview(movie, language);
    const userState = movie.user_state ?? null;
    const decided =
        justDecided ??
        (userState?.is_watched ? "watched" : userState?.is_rejected ? "rejected" : null);
    const rating = userState?.rating != null ? `${userState.rating.toLocaleString(language)}★` : null;
    const onList = saved.has(tmdbId);
    const release = releaseText(movie.release, t, language, countryCode);
    const unreleased = isUnreleased(movie.release);

    const directors = movie.directors ?? [];
    const facts = [
        directors.length > 0 && <People role="director" names={directors} />,
        movie.year,
        fmtRuntime(movie.runtime),
        movie.genres.length > 0 && (
            <span className="text-fg-3">{movie.genres.slice(0, 3).map((g) => genreLabel(g, t)).join(" / ").toLowerCase()}</span>
        ),
    ].filter(Boolean);

    const act = async (kind: "watched" | "rejected") => {
        if (action) return;
        setAction(kind);
        setActionError(false);
        try {
            await (kind === "watched" ? markWatched(tmdbId) : rejectMovie(tmdbId));
            setJustDecided(kind);
            scheduleFeedInvalidation(queryClient);
            invalidateFilm(queryClient, tmdbId);
        } catch (e) {
            console.error(`${kind} failed`, e);
            setActionError(true);
        } finally {
            setAction(null);
        }
    };

    const openSimilar = (s: SimilarMovie) =>
        look({
            tmdb_id: s.movie_id,
            title: s.title,
            title_es: s.title_es,
            year: s.year,
            poster_url: s.poster_path,
            q: s.vectorbox_score,
            overview: s.overview,
            overview_es: s.overview_es,
            reason:
                s.similarity_score != null
                    ? { key: "reason.similar", vars: { n: fmtPct(s.similarity_score, language), x: title } }
                    : undefined,
        });

    return (
        <div className="space-y-8 pb-8 pt-4">
            {/* back + eyebrow — full-width row on mobile (sub-screen), compact button ≥lg */}
            <SubScreenHeader crumb="crumbs.dossier" fallback={home} />
            <div className="hidden items-center justify-between lg:flex">
                <button
                    onClick={goBack}
                    className="border border-border-2 px-2.5 py-1 font-mono text-[11px] uppercase tracking-[0.1em] text-fg-2 transition-colors hover:border-primary hover:text-primary"
                >
                    {t("ui.back")}
                </button>
                <span className="eyebrow">{t("dossier.eyebrow")}</span>
            </div>

            {/* backdrop hero */}
            <div className="relative -mx-4 h-48 overflow-hidden border-y border-border-2 md:mx-0 md:h-64 md:border-x">
                {movie.backdrop_path ? (
                    <Image
                        src={getTMDBImageUrl(movie.backdrop_path, "w1280")}
                        alt=""
                        fill
                        sizes="100vw"
                        className="object-cover opacity-50"
                        priority
                    />
                ) : (
                    <div className="poster-art size-full" />
                )}
                <div className="absolute inset-0 bg-gradient-to-t from-bg via-bg/40 to-transparent" />
                <div className="absolute bottom-4 left-4 right-4">
                    <h1 className="line-clamp-2 text-balance break-words font-display text-2xl uppercase leading-tight tracking-tight text-fg md:text-5xl">{title}</h1>
                    <div className="mt-2 font-mono text-[11px] text-fg-2">
                        {facts.map((fact, i) => (
                            <Fragment key={i}>
                                {i > 0 && " · "}
                                {fact}
                            </Fragment>
                        ))}
                    </div>
                </div>
            </div>

            <div className="grid grid-cols-1 gap-8 lg:grid-cols-[240px_1fr]">
                {/* left: poster + scores + actions */}
                <div className="space-y-4">
                    <div className="poster-art relative mx-auto aspect-[2/3] w-48 border border-border-2 lg:w-full">
                        {movie.poster_url && (
                            <Image src={getTMDBImageUrl(movie.poster_url, "w500")} alt="" fill sizes="240px" className="object-cover" />
                        )}
                        {!unreleased && <QBadge score={movie.vectorbox_score} />}
                    </div>

                    {release && (
                        <p className="border border-border-2 bg-bg-2 px-3 py-2.5 font-mono text-[11px] text-accent-purple">{release.note}</p>
                    )}
                    {!unreleased && (
                        <Ratings
                            q={movie.vectorbox_score}
                            letterboxd={movie.letterboxd_rating}
                            imdb={movie.imdb_rating}
                            metacritic={movie.metacritic_rating}
                        />
                    )}

                    <div className="space-y-2">
                        {canSave ? (
                            <button
                                onClick={() => void toggle(tmdbId)}
                                disabled={!ready}
                                className={cn(
                                    "flex min-h-[42px] w-full items-center justify-center gap-2 border border-primary px-3 py-2 font-mono text-[11px] font-bold uppercase tracking-[0.05em] transition-colors disabled:opacity-50",
                                    onList ? "text-primary hover:border-danger hover:text-danger" : "bg-primary text-primary-ink hover:bg-transparent hover:text-primary",
                                )}
                            >
                                {onList && <Check size={12} />}
                                {t(onList ? "film.unsave" : "film.save")}
                            </button>
                        ) : (
                            <Link
                                href="/register"
                                className="flex min-h-[42px] w-full items-center justify-center border border-primary bg-primary px-3 py-2 text-center font-mono text-[11px] font-bold uppercase tracking-[0.05em] text-primary-ink"
                            >
                                {t("film.sign_up")}
                            </Link>
                        )}
                        <a
                            href={getLetterboxdUrl(tmdbId)}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="flex min-h-[42px] w-full items-center justify-center border border-border-2 px-3 py-2 font-mono text-[11px] uppercase tracking-[0.05em] text-fg transition-colors hover:border-primary hover:text-primary"
                        >
                            letterboxd ↗
                        </a>
                        {/* Vista o descartada: se enseña la decisión, no se vuelve a
                            pedir. Marcar como vista algo ya visto no es una acción, y
                            descartar una vista es una contradicción. El estado
                            local `decided` cubre el clic recién hecho, para que el
                            botón desaparezca sin esperar a refetch. */}
                        {decided ? (
                            <div className="flex min-h-[36px] items-center justify-center gap-1.5 border border-border-2 bg-bg-2 px-2 py-1.5 font-mono text-[11px] uppercase tracking-[0.05em] text-fg-3">
                                {decided === "watched" ? <Check size={10} className="text-primary" /> : <X size={10} />}
                                {decided === "watched" ? t("dossier.already_seen") : t("dossier.already_passed")}
                                {rating && <b className="font-display font-normal text-primary">{rating}</b>}
                            </div>
                        ) : (
                            // A visitor has no profile to teach; somebody trying it as a guest does.
                            (canSave || userState) && !unreleased && (
                                <div className="grid grid-cols-2 gap-2">
                                    <button
                                        onClick={() => act("watched")}
                                        disabled={action !== null}
                                        className="flex min-h-[36px] items-center justify-center gap-1 border border-dashed border-border-2 px-2 py-1.5 font-mono text-[11px] uppercase tracking-[0.05em] text-fg-2 transition-colors hover:border-primary hover:text-primary disabled:opacity-50"
                                    >
                                        {action === "watched" ? <Loader2 size={10} className="animate-spin" /> : <Check size={10} />} {t("film.mark_watched")}
                                    </button>
                                    <button
                                        onClick={() => act("rejected")}
                                        disabled={action !== null}
                                        className="flex min-h-[36px] items-center justify-center gap-1 border border-dashed border-border-2 px-2 py-1.5 font-mono text-[11px] uppercase tracking-[0.05em] text-fg-2 transition-colors hover:border-danger hover:text-danger disabled:opacity-50"
                                    >
                                        {action === "rejected" ? <Loader2 size={10} className="animate-spin" /> : <X size={10} />} {t("film.reject")}
                                    </button>
                                </div>
                            )
                        )}
                        {(actionError || failedId === tmdbId) && (
                            <p role="status" aria-live="polite" className="border border-danger/50 bg-danger/10 px-2.5 py-2 font-mono text-[11px] text-danger">
                                {t("ui.action_failed")}
                            </p>
                        )}
                    </div>

                    {/* availability (prototype dossier "availability · {CC}") */}
                    {movie.streaming_providers && (movie.streaming_providers.length > 0 || !movie.release) && (
                        <div className="border border-border-2 bg-bg-2 p-3">
                            <div className="eyebrow mb-2">{t("dossier.availability")} · {countryCode.toLowerCase()}</div>
                            {movie.streaming_providers.length ? (
                                <Providers names={movie.streaming_providers} max={99} />
                            ) : (
                                <p className="font-mono text-[11px] text-fg-3">{t("film.nowhere").replace("{x}", regionName(countryCode, language))}</p>
                            )}
                        </div>
                    )}

                    {/* cast */}
                    {movie.cast && movie.cast.length > 0 && (
                        <div className="border border-border-2 bg-bg-2 p-3">
                            <div className="eyebrow mb-2">{t("dossier.cast")}</div>
                            <div className="font-mono text-[11px] leading-[24px] text-fg-2">
                                {movie.cast.slice(0, 3).map((c) => (
                                    <div key={c}><People role="actor" names={[c]} /></div>
                                ))}
                            </div>
                        </div>
                    )}
                </div>

                {/* right: synopsis + why */}
                <div className="min-w-0 space-y-6">
                    {movie.tagline && <p className="font-mono text-sm text-primary">“{movie.tagline}”</p>}
                    {overview && (
                        <div>
                            <div className="eyebrow mb-2">{t("dossier.synopsis")}</div>
                            {/* 3xl: prose stays readable, but uses the space the rail freed up */}
                            <p className="max-w-3xl font-mono text-[12px] leading-relaxed text-fg-2">{overview}</p>
                        </div>
                    )}

                    {userState?.review?.trim() && (
                        <div className="border-l-2 border-primary bg-bg-2 p-4">
                            <div className="mb-2 flex items-center justify-between gap-2">
                                <span className="eyebrow text-primary">{t("dossier.your_review")}</span>
                                {rating && <span className="font-mono text-[11px] font-bold text-primary">{rating}</span>}
                            </div>
                            <p className="max-w-3xl whitespace-pre-line font-mono text-[12px] leading-relaxed text-fg-2">
                                {userState.review.trim()}
                            </p>
                        </div>
                    )}

                    {why && (
                        <div className="border border-border-2 bg-bg-2 p-5">
                            <h2 className="mb-3.5 font-display text-lg uppercase tracking-[-0.01em] text-fg">{t("dossier.why_title")}</h2>
                            {/* With no fact to tell, FilmReason's generic line says "not seen yet", on any film. */}
                            {whyReason(why, language) && (
                                <p className="mb-4 font-mono text-[12px] leading-relaxed text-fg-2">
                                    <FilmReason tmdbId={tmdbId} />
                                </p>
                            )}
                            <div className="mb-4">
                                <div className="eyebrow mb-2">{t("dossier.matched_on")}</div>
                                <AnchorList anchors={why.anchors} />
                            </div>
                            <BreakdownCta tmdbId={tmdbId} />
                        </div>
                    )}
                </div>
            </div>

            {/* MORE LIKE THIS — full-width bottom row, anchored on THIS film (user 2026-07-10).
                Same /similar/{id} data the page already fetches. */}
            {similar && similar.length > 0 && (
                <div className="border-t border-border-2 pt-6">
                    <div className="mb-3 flex items-center justify-between gap-3">
                        <div className="eyebrow">{t("dossier.more_like_this")}</div>
                        <div className="flex min-w-0 items-center gap-3">
                            <span className="truncate font-mono text-[11px] text-fg-3">{title.toLowerCase()} · {similar.length}</span>
                            {/* arrows — desktop only (mobile swipes natively); MovieCarousel pattern */}
                            <div className="hidden gap-2 md:flex">
                                <button
                                    onClick={() => scrollSimilar("left")}
                                    className="flex size-8 items-center justify-center border border-border-2 text-fg-3 transition-colors hover:border-primary hover:text-primary"
                                    aria-label={t("aria.scroll_left")}
                                >
                                    <ChevronLeft className="size-4" />
                                </button>
                                <button
                                    onClick={() => scrollSimilar("right")}
                                    className="flex size-8 items-center justify-center border border-border-2 text-fg-3 transition-colors hover:border-primary hover:text-primary"
                                    aria-label={t("aria.scroll_right")}
                                >
                                    <ChevronRight className="size-4" />
                                </button>
                            </div>
                        </div>
                    </div>
                    {/* A failure on this film is already told beside the main button. */}
                    {failedId != null && failedId !== tmdbId && (
                        <p role="alert" className="mb-2 font-mono text-[11px] text-danger">{t("ui.action_failed")}</p>
                    )}
                    <div ref={similarRef} className="flex gap-2.5 overflow-x-auto pb-2 scrollbar-hide md:gap-3">
                        {similar.map((s) => (
                            <MovieCard
                                key={s.movie_id}
                                id={s.movie_id}
                                title={s.title}
                                title_es={s.title_es}
                                posterPath={s.poster_path}
                                year={s.year}
                                vectorbox_score={s.vectorbox_score}
                                onInspect={() => openSimilar(s)}
                                onToggleSave={canSave && ready ? toggle : undefined}
                                isSaved={saved.has(s.movie_id)}
                                className="w-[118px] shrink-0 md:w-[150px]"
                            />
                        ))}
                    </div>
                </div>
            )}
        </div>
    );
}
