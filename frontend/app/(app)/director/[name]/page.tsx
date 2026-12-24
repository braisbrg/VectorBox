"use client";

// Ficha de director: nombre, cuántas películas y la rejilla completa.
//
// ponytail: sin biografía ni foto — eso es el endpoint /person de TMDB, otra
// llamada y otra caché. Y sin paginar en la UI: el backend acepta limit/offset,
// pero el director con más obra del catálogo no llega a 50, así que un botón
// "cargar más" sería código muerto desde el día uno. Se añade cuando un director
// pase de PAGE_MAX de verdad.

import { useState, use } from "react";
import Image from "next/image";
import { useQuery } from "@tanstack/react-query";
import { isAxiosError } from "axios";
import { AcidError } from "@/components/ui/acid-error";
import { Loader2 } from "lucide-react";
import { useLanguage } from "@/components/language-provider";
import { MovieCard } from "@/components/ui/movie-card";
import { useShell } from "@/components/shell/shell-context";
import { useWatchlist } from "@/hooks/useWatchlist";
import { genreLabel, localizedTitle } from "@/lib/utils";

import { getDirector, getTMDBImageUrl, DirectorFilm, DirectorSort } from "@/lib/api";

export default function DirectorPage({ params }: { params: Promise<{ name: string }> }) {
    const { name } = use(params);
    const decoded = decodeURIComponent(name);
    const { t, language } = useLanguage();
    const [sort, setSort] = useState<DirectorSort>("popularity");
    const { look } = useShell();
    const { canSave, ready, saved, toggle, failedId } = useWatchlist();

    const { data, isLoading, error, refetch } = useQuery({
        // The bio is language-dependent, so the locale belongs in the key —
        // otherwise switching language serves the cached English page.
        queryKey: ["director", decoded, sort, language],
        queryFn: () => getDirector(decoded, sort, language),
    });

    if (isLoading) {
        return (
            <div className="flex min-h-[60vh] items-center justify-center">
                <Loader2 className="size-6 animate-spin text-primary" />
            </div>
        );
    }

    if (!data && error && !(isAxiosError(error) && error.response?.status === 404)) {
        return <AcidError onRetry={() => refetch()} />;
    }

    if (!data) {
        return (
            <div className="flex min-h-[60vh] flex-col items-center justify-center gap-2 font-mono text-sm text-fg-3">
                <span className="font-display text-lg text-fg">{decoded}</span>
                <span>{t("director.empty")}</span>
            </div>
        );
    }

    const openFilm = (f: Omit<DirectorFilm, "genres" | "popularity"> & { genres?: string[] }) =>
        look({
            tmdb_id: f.tmdb_id,
            title: f.title,
            title_es: f.title_es,
            year: f.year,
            poster_url: f.poster_path,
            q: f.vectorbox_score,
            genres: f.genres,
        });
    const best = data.library?.best_unseen;

    return (
        <div className="mx-auto w-full max-w-6xl px-4 py-8">
            <header className="mb-6 flex flex-col gap-4 border-b-2 border-primary pb-5 sm:flex-row sm:items-start">
                {data.profile_path && (
                    <div className="relative h-40 w-28 shrink-0 overflow-hidden border border-border-2 bg-bg-2">
                        <Image
                            src={getTMDBImageUrl(data.profile_path, "w185") || ""}
                            alt={data.name}
                            fill
                            sizes="112px"
                            className="object-cover"
                        />
                    </div>
                )}
                <div className="min-w-0 flex-1">
                    <h1 className="font-display text-3xl text-fg">{data.name}</h1>
                    <p className="mt-1 font-mono text-[11px] uppercase tracking-[0.1em] text-fg-3">
                        {`${data.total} ${t("director.count")}`}
                        {data.birthday ? ` · ${t("director.born")} ${data.birthday}` : ""}
                        {data.place_of_birth ? ` · ${data.place_of_birth}` : ""}
                    </p>
                    {data.biography && (
                        // line-clamp en vez de un "leer más": una biografía de TMDB
                        // ronda los 2000 caracteres y aquí es contexto, no el
                        // contenido. Si alguien pide leerla entera, se añade.
                        <p className="mt-2 line-clamp-4 font-mono text-[12px] leading-relaxed text-fg-2">
                            {data.biography}
                        </p>
                    )}
                </div>
            </header>

            {/* Yours — absent when signed out. Accented because it is the only
                block on the page that is about the reader, not the director. */}
            {data.library && (
                <div className="mb-4 flex flex-col gap-4 border border-primary bg-bg-2 p-3.5 sm:flex-row sm:items-center">
                    <div className="flex items-baseline gap-1.5">
                        <span className="font-display text-2xl text-primary">{data.library.seen}</span>
                        <span className="font-mono text-[11px] text-fg-3">/ {data.total} {t("dir.seen_of")}</span>
                    </div>

                    {/* Withheld under the floor — see MIN_FILMS_TO_COMPARE. */}
                    {data.library.vs_your_avg !== null && (
                        <div className="font-mono text-[11px] text-fg-2">
                            <b className="font-display text-base font-normal text-primary">
                                {data.library.vs_your_avg > 0 ? "+" : ""}{data.library.vs_your_avg.toLocaleString(language)}★
                            </b>{" "}
                            {data.library.vs_your_avg >= 0 ? t("dir.above_you") : t("dir.below_you")}
                        </div>
                    )}

                    {data.library.watchlisted > 0 && (
                        <div className="font-mono text-[11px] text-fg-3">
                            {data.library.watchlisted} {t("dir.in_watchlist")}
                        </div>
                    )}

                    {best && (
                        <button
                            type="button"
                            onClick={() => openFilm(best)}
                            className="group ml-auto flex flex-wrap items-baseline gap-2 text-left font-mono text-[11px] text-fg-3 transition-colors hover:text-primary"
                        >
                            <span className="eyebrow">{t("dir.next_up")}</span>
                            <b className="font-display font-normal text-fg group-hover:text-primary">
                                {localizedTitle(best, language)}
                            </b>
                            {best.year && <span>{best.year}</span>}
                        </button>
                    )}
                </div>
            )}

            {/* Shape of the body of work — computed over the whole filmography,
                not the page being shown, so sorting never changes it. */}
            <div className="mb-6 grid grid-cols-1 gap-4 sm:grid-cols-3">
                <div className="border border-border-2 bg-bg-2 p-3.5">
                    <div className="eyebrow mb-2">{t("dir.also_with")}</div>
                    {data.recurring_cast.length ? (
                        <div className="space-y-1">
                            {data.recurring_cast.slice(0, 5).map((a) => (
                                <div key={a.name} className="flex items-baseline gap-2 font-mono text-[11px]">
                                    <span className="flex-1 truncate text-fg-2">{a.name}</span>
                                    <b className="font-display font-normal text-primary">{a.films}</b>
                                </div>
                            ))}
                        </div>
                    ) : (
                        <p className="tiny">—</p>
                    )}
                </div>

                <div className="border border-border-2 bg-bg-2 p-3.5">
                    <div className="eyebrow mb-2">{t("dir.signature")}</div>
                    <div className="flex flex-wrap gap-1.5">
                        {data.genres.map((g) => (
                            <span key={g.name} className="border border-border-2 px-1.5 py-0.5 font-mono text-[11px] text-fg-2">
                                {genreLabel(g.name, t)} <b className="font-display font-normal text-primary">{g.films}</b>
                            </span>
                        ))}
                    </div>
                </div>

                <div className="border border-border-2 bg-bg-2 p-3.5">
                    <div className="eyebrow mb-2">{t("dir.span")}</div>
                    {data.span && (
                        <span className="block font-display text-xl text-primary">
                            {data.span.from}–{data.span.to}
                        </span>
                    )}
                    <p className="tiny mt-1">
                        {data.total} {t("dir.films_n")}
                        {data.avg_score != null ? ` · ${data.avg_score.toLocaleString(language)} ${t("dir.avg_q")}` : ""}
                    </p>
                </div>
            </div>

            <div className="mb-4 flex flex-wrap gap-1.5">
                {(["popularity", "year", "score", "title"] as DirectorSort[]).map((s) => (
                    <button
                        key={s}
                        onClick={() => setSort(s)}
                        aria-pressed={sort === s}
                        className={
                            "border px-2.5 py-1 font-mono text-[11px] transition-colors " +
                            (sort === s
                                ? "border-primary bg-primary text-primary-ink font-bold"
                                : "border-border-2 text-fg-3 hover:text-fg")
                        }
                    >
                        {t(`director.sort_${s}`)}
                    </button>
                ))}
            </div>

            {failedId !== null && (
                <p role="alert" className="mb-3 font-mono text-[11px] text-danger">{t("ui.action_failed")}</p>
            )}

            {/* Columns follow the room there is: the side panel takes 420 px of a wide screen. */}
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-[repeat(auto-fill,minmax(140px,1fr))]">
                {data.films.map((f) => {
                    const state = data.library?.film_states?.[f.tmdb_id];
                    return (
                        <div key={f.tmdb_id} className="min-w-0">
                            <MovieCard
                                id={f.tmdb_id}
                                title={f.title}
                                title_es={f.title_es}
                                posterPath={f.poster_path}
                                year={f.year}
                                vectorbox_score={f.vectorbox_score}
                                onInspect={() => openFilm(f)}
                                onToggleSave={canSave && ready ? toggle : undefined}
                                isSaved={saved.has(f.tmdb_id)}
                            />
                            {state?.seen ? (
                                <p className="font-mono text-[11px] text-primary">
                                    {t("film.seen")}
                                    {state.rating != null ? ` · ${state.rating.toLocaleString(language)}★` : ""}
                                </p>
                            ) : state?.is_watchlist ? (
                                <p className="font-mono text-[11px] text-fg-3">{t("film.saved")}</p>
                            ) : null}
                        </div>
                    );
                })}
            </div>
        </div>
    );
}
