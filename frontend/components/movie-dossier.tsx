"use client";

// A film's page: what it is, where to see it, what you thought of it, who made it, and what to see next.
// Below `lg` both columns dissolve (`contents`) and `order` interleaves their blocks.

import { Fragment, useRef, useState, type ReactNode } from "react";
import { isAxiosError } from "axios";
import { AcidError } from "@/components/ui/acid-error";
import Image from "next/image";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, X, ChevronLeft, ChevronRight } from "lucide-react";
import {
    getMovieDetail,
    getWhy,
    getSimilarMovies,
    getTMDBImageUrl,
    getLetterboxdUrl,
    markWatched,
    rateFilm,
    rejectMovie,
    unrejectMovie,
    unwatchFilm,
    MovieDetail,
    MovieUserState,
    SimilarMovie,
} from "@/lib/api";
import { useLanguage, useLocalFields } from "@/components/language-provider";
import { useOpenShell } from "@/components/shell/shell-context";
import { useContextualBack } from "@/lib/use-back";
import { SubScreenHeader } from "@/components/shell/sub-screen-header";
import { invalidateFilm, scheduleFeedInvalidation } from "@/lib/feed-invalidation";
import { AnchorList } from "@/components/why-breakdown";
import { People, Providers, QBadge, Ratings } from "@/components/film-parts";
import { FilmReason, whyReason } from "@/components/film-reason";
import { StarRating } from "@/components/star-rating";
import { MovieCard } from "@/components/ui/movie-card";
import { useWatchlist } from "@/hooks/useWatchlist";
import { cn, countriesLabel, fmtPct, fmtRuntime, genreLabel, isUnreleased, localizedOverview, localizedTitle, regionName, releaseText, roundedQ } from "@/lib/utils";

const SIDE_BUTTON = "flex min-h-[38px] flex-1 items-center justify-center gap-1 border border-border-2 px-2 py-1.5 font-mono text-[11px] text-fg transition-colors hover:border-primary hover:text-primary";

function Eyebrow({ children }: { children: ReactNode }) {
    return <h2 className="eyebrow mb-2">{children}</h2>;
}

/** "3 Óscar: mejor película, actor y guion · Globo de Oro · BAFTA" */
function Awards({ film }: { film: MovieDetail }) {
    const { t, language } = useLanguage();
    const name = (award: string) => t(`award.${award.replace(/\W+/g, "_")}`);
    const oscars = (film.awards ?? []).filter((a) => a.startsWith("oscar "));
    const others = (film.awards ?? []).filter((a) => !a.startsWith("oscar ")).map(name);
    const wins = Math.max(film.oscar_wins ?? 0, oscars.length);
    if (!wins && !others.length) return null;
    return (
        <p className="mt-3 font-mono text-[12px] leading-relaxed text-fg-2">
            {wins > 0 && <b className="font-semibold text-primary">{t(wins === 1 ? "award.oscar" : "award.oscars").replace("{n}", String(wins))}</b>}
            {/* Not every category is on record: a short list must not read as the whole one. */}
            {oscars.length > 0 && `${oscars.length < wins ? `, ${t("award.among")}` : ":"} ${new Intl.ListFormat(language).format(oscars.map(name))}`}
            {wins > 0 && others.length > 0 && " · "}
            {others.join(" · ")}
        </p>
    );
}

function Credits({ film, title }: { film: MovieDetail; title: string }) {
    const { t, language } = useLanguage();
    const rows = [
        ...(["writer", "composer", "cinematographer"] as const).map((role) => {
            const names = film[`${role}s`]?.slice(0, 3);
            return [role, names?.length ? <People key={role} role={role} names={names} /> : null] as const;
        }),
        ["studio", film.production_companies?.[0]] as const,
        ["country", film.countries?.length ? countriesLabel(film.countries, language, t) : null] as const,
        ["original_title", film.original_title !== title ? film.original_title : null] as const,
    ].filter(([, value]) => value);
    if (!rows.length) return null;
    return (
        <div>
            <Eyebrow>{t("dossier.crew")}</Eyebrow>
            <dl className="grid grid-cols-[auto_1fr] gap-x-3.5 font-mono text-[12px] leading-[24px] text-fg-2">
                {rows.map(([key, value]) => (
                    <Fragment key={key}>
                        <dt className="text-fg-3">{t(`dossier.${key}`)}</dt>
                        <dd className="min-w-0 break-words">{value}</dd>
                    </Fragment>
                ))}
            </dl>
        </div>
    );
}

/** The collection in one row, opened at this film: James Bond's has 27. */
function Saga({ film }: { film: MovieDetail }) {
    const { t, language } = useLanguage();
    if (!film.saga?.length) return null;
    return (
        <div className="order-8 min-w-0">
            <Eyebrow>{t("dossier.saga")}</Eyebrow>
            <ul className="relative flex gap-2 overflow-x-auto pb-2">
                {film.saga.map((f) => {
                    const here = f.tmdb_id === film.tmdb_id;
                    return (
                        <li
                            key={f.tmdb_id}
                            // The edge of the one before stays in view: it tells there are more on that side.
                            ref={(li) => { if (here && li) li.parentElement!.scrollLeft = li.offsetLeft - 48; }}
                            className="min-w-[190px] flex-1"
                        >
                            <Link
                                href={`/movie/${f.tmdb_id}`}
                                aria-current={here ? "page" : undefined}
                                className={cn("group flex h-full items-center gap-2.5 border p-1.5 font-mono text-[11px] transition-colors hover:border-primary", here ? "border-primary" : "border-border-2")}
                            >
                                <span className="poster-art relative h-[45px] w-[30px] shrink-0">
                                    {f.poster_path && <Image src={getTMDBImageUrl(f.poster_path, "w154")} alt="" fill sizes="30px" className="object-cover" />}
                                </span>
                                <span className="min-w-0">
                                    <span className="line-clamp-2 text-fg group-hover:text-primary">{localizedTitle(f, language)}</span>
                                    <span className="text-fg-3">{[f.year, roundedQ(f.vectorbox_score) && `Q${roundedQ(f.vectorbox_score)}`].filter(Boolean).join(" · ")}</span>
                                </span>
                            </Link>
                        </li>
                    );
                })}
            </ul>
        </div>
    );
}

/** `film` is what the server already read, for a visitor: it shows while the browser asks. */
export function MovieDossier({ tmdbId, film }: { tmdbId: number; film: MovieDetail | null }) {
    const { language, t } = useLanguage();
    const { countryCode, look } = useOpenShell();
    const queryClient = useQueryClient();
    const { canSave, ready, saved, toggle, failedId } = useWatchlist();
    const home = canSave ? "/feed" : "/";
    const goBack = useContextualBack(home);

    const movieKey = ["movie", tmdbId, countryCode];
    const { data: movie, isLoading, error, refetch } = useQuery({
        queryKey: movieKey,
        queryFn: () => getMovieDetail(tmdbId, countryCode),
        placeholderData: film ?? undefined,
        staleTime: 10 * 60 * 1000,
    });
    const localFields = useLocalFields();
    const seen = Boolean(movie?.user_state?.is_watched);
    const { data: why } = useQuery({
        queryKey: ["why", tmdbId],
        queryFn: () => getWhy(tmdbId),
        // Only before seeing it: afterwards there is nothing to recommend.
        enabled: canSave && Boolean(movie) && !seen,
        select: localFields,
        staleTime: 10 * 60 * 1000,
        retry: 1,
    });
    const { data: similar } = useQuery({
        queryKey: ["similar", tmdbId],
        queryFn: () => getSimilarMovies(tmdbId, 12),
        staleTime: 10 * 60 * 1000,
    });

    const [busy, setBusy] = useState(false);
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
    const tagline = language === "es" ? movie.tagline_es : movie.tagline;
    const userState = movie.user_state ?? null;
    const rating = userState?.rating != null ? `${userState.rating.toLocaleString(language)}★` : null;
    const passed = !seen && Boolean(userState?.is_rejected);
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

    /** On screen at once; what the server says afterwards is the truth. */
    const act = async (send: () => Promise<unknown>, change: Partial<MovieUserState>) => {
        if (busy) return;
        const before = queryClient.getQueryData<MovieDetail>(movieKey);
        setBusy(true);
        setActionError(false);
        queryClient.setQueryData<MovieDetail>(movieKey, (m) => (m?.user_state ? { ...m, user_state: { ...m.user_state, ...change } } : m));
        try {
            await send();
            scheduleFeedInvalidation(queryClient);
            invalidateFilm(queryClient, tmdbId);
        } catch (e) {
            console.error("film mark failed", e);
            queryClient.setQueryData(movieKey, before);
            setActionError(true);
        } finally {
            setBusy(false);
        }
    };
    const undo = (send: (id: number) => Promise<unknown>) => (
        <button
            type="button"
            onClick={() => act(() => send(tmdbId), { is_watched: false, is_rejected: false, rating: null })}
            className="min-h-[24px] text-fg underline decoration-border-2 underline-offset-4 transition-colors hover:text-primary"
        >
            {t("dossier.undo")}
        </button>
    );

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

            <div className="flex flex-col gap-5 lg:grid lg:grid-cols-[240px_minmax(0,1fr)] lg:gap-7">
                <div className="contents lg:block lg:space-y-3">
                    <div className="order-1 flex gap-3 lg:block lg:space-y-3">
                        <div className="poster-art relative aspect-[2/3] w-[120px] shrink-0 self-start border border-border-2 lg:w-full">
                            {movie.poster_url && (
                                <Image src={getTMDBImageUrl(movie.poster_url, "w500")} alt="" fill sizes="240px" className="object-cover" />
                            )}
                            {!unreleased && <QBadge score={movie.vectorbox_score} />}
                        </div>
                        <div className="min-w-0 flex-1 space-y-3">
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
                        </div>
                    </div>

                    {!canSave ? (
                        <Link
                            href="/register"
                            className="order-2 flex min-h-[42px] w-full items-center justify-center border border-primary bg-primary px-3 py-2 text-center font-mono text-[11px] font-bold uppercase tracking-[0.05em] text-primary-ink"
                        >
                            {t("film.sign_up")}
                        </Link>
                    ) : (!seen || onList) && (
                        <button
                            onClick={() => void toggle(tmdbId)}
                            disabled={!ready}
                            className={cn(
                                "order-2 flex min-h-[42px] w-full items-center justify-center gap-2 border border-primary px-3 py-2 font-mono text-[11px] font-bold uppercase tracking-[0.05em] transition-colors disabled:opacity-50",
                                onList ? "text-primary hover:border-danger hover:text-danger" : "bg-primary text-primary-ink hover:bg-transparent hover:text-primary",
                            )}
                        >
                            {onList && <Check size={12} />}
                            {t(onList ? "film.unsave" : "film.save")}
                        </button>
                    )}

                    {/* A visitor has no profile to teach. */}
                    {userState && !unreleased && (
                        <div className="order-5 border border-border-2 p-3 font-mono text-[11px] text-fg-3">
                            <Eyebrow>{t(seen ? "dossier.your_rating" : "dossier.seen_ask")}</Eyebrow>
                            <StarRating
                                value={userState.rating}
                                onRate={(n) => act(() => rateFilm(tmdbId, n), { rating: n, is_watched: true, is_rejected: false })}
                            />
                            {seen ? (
                                <p className="mt-1.5">
                                    {userState.watched_date
                                        ? t("dossier.seen_on").replace("{x}", new Date(userState.watched_date).toLocaleDateString(language, { dateStyle: "medium", timeZone: "UTC" }))
                                        : t("dossier.seen")}
                                    {userState.from_app && <> · {undo(unwatchFilm)}</>}
                                </p>
                            ) : passed ? (
                                <p className="mt-1.5">{t("dossier.already_passed")} · {undo(unrejectMovie)}</p>
                            ) : (
                                <div className="mt-2 flex gap-1.5">
                                    <button onClick={() => act(() => markWatched(tmdbId), { is_watched: true })} className={cn(SIDE_BUTTON, "flex-auto")}>
                                        <Check size={10} /> {t("dossier.seen")}
                                    </button>
                                    <button onClick={() => act(() => rejectMovie(tmdbId), { is_rejected: true })} className={cn(SIDE_BUTTON, "flex-auto hover:border-danger hover:text-danger")}>
                                        <X size={10} /> {t("film.reject")}
                                    </button>
                                </div>
                            )}
                        </div>
                    )}
                    {(actionError || failedId === tmdbId) && (
                        <p role="alert" className="order-5 border border-danger/50 bg-danger/10 px-2.5 py-2 font-mono text-[11px] text-danger">
                            {t("ui.action_failed")}
                        </p>
                    )}

                    <div className="order-6 flex gap-1.5">
                        {movie.trailer_key && (
                            <a href={`https://www.youtube.com/watch?v=${movie.trailer_key}`} target="_blank" rel="noopener noreferrer" className={cn(SIDE_BUTTON, "uppercase")}>
                                {t("dossier.trailer")} ↗
                            </a>
                        )}
                        <a href={getLetterboxdUrl(tmdbId)} target="_blank" rel="noopener noreferrer" className={cn(SIDE_BUTTON, "uppercase")}>
                            letterboxd ↗
                        </a>
                    </div>
                </div>

                <div className="contents lg:block lg:min-w-0 lg:space-y-6">
                    <div className="order-3">
                        {tagline && <p className="mb-3 font-mono text-sm text-primary">“{tagline}”</p>}
                        {overview && (
                            <>
                                <Eyebrow>{t("dossier.synopsis")}</Eyebrow>
                                <p className="max-w-[75ch] font-mono text-[12px] leading-relaxed text-fg-2">{overview}</p>
                            </>
                        )}
                        <Awards film={movie} />
                    </div>

                    {movie.streaming_providers && (movie.streaming_providers.length > 0 || !movie.release) && (
                        <div className="order-4 border border-border-2 p-3">
                            <Eyebrow>{t("dossier.availability")} · {regionName(countryCode, language)}</Eyebrow>
                            {movie.streaming_providers.length ? (
                                <Providers names={movie.streaming_providers} max={99} />
                            ) : (
                                <p className="font-mono text-[11px] text-fg-3">{t("film.nowhere").replace("{x}", regionName(countryCode, language))}</p>
                            )}
                        </div>
                    )}

                    {userState?.review?.trim() && (
                        <div className="order-5 border-l-2 border-primary bg-bg-2 p-4">
                            <div className="mb-2 flex items-center justify-between gap-2">
                                <span className="eyebrow text-primary">{t("dossier.your_review")}</span>
                                {rating && <span className="font-mono text-[11px] font-bold text-primary">{rating}</span>}
                            </div>
                            <p className="max-w-[75ch] whitespace-pre-line font-mono text-[12px] leading-relaxed text-fg-2">
                                {userState.review.trim()}
                            </p>
                        </div>
                    )}

                    {why && !seen && (
                        <div className="order-6 border border-border-2 p-3">
                            <h2 className="eyebrow mb-2 text-fg">{t("dossier.why_title")}</h2>
                            <p className="mb-1 font-mono text-[12px] leading-relaxed text-fg-2">
                                {why.anchors.length > 0 ? t("dossier.matched_on") : whyReason(why, language) ? <FilmReason tmdbId={tmdbId} /> : t("why2.no_anchors")}{" "}
                                <Link href={`/why/${tmdbId}`} className="whitespace-nowrap text-fg underline decoration-border-2 underline-offset-4 transition-colors hover:text-primary">
                                    {t("film.breakdown")} →
                                </Link>
                            </p>
                            {why.anchors.length > 0 && <AnchorList anchors={why.anchors} posterW={30} row />}
                        </div>
                    )}

                    <div className="order-7 grid grid-cols-[repeat(auto-fit,minmax(min(260px,100%),1fr))] gap-x-6 gap-y-5">
                        {movie.cast && movie.cast.length > 0 && (
                            <div>
                                <Eyebrow>{t("dossier.cast")}</Eyebrow>
                                <ul className="columns-2 gap-3.5 font-mono text-[12px] leading-[26px]">
                                    {movie.cast.map((c) => (
                                        <li key={c} className="truncate"><People role="actor" names={[c]} /></li>
                                    ))}
                                </ul>
                            </div>
                        )}
                        <Credits film={movie} title={title} />
                    </div>

                    <Saga film={movie} />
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
                                runtime={s.runtime}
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
