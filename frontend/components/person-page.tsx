"use client";

// A person's page in one of their trades: who they are, what you have seen of theirs, who they work with, and every film.
// shortcut: no paging, getPerson asks for 200 films and the longest list is 97 (2026-12-24); add it if one gets there.

import { useEffect, useRef, useState } from "react";
import Image from "next/image";
import Link from "next/link";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { isAxiosError } from "axios";
import { AcidError } from "@/components/ui/acid-error";
import { Loader2 } from "lucide-react";
import { useLanguage } from "@/components/language-provider";
import { MovieCard } from "@/components/ui/movie-card";
import { People } from "@/components/film-parts";
import { SubScreenHeader } from "@/components/shell/sub-screen-header";
import { useOpenShell } from "@/components/shell/shell-context";
import { useWatchlist } from "@/hooks/useWatchlist";
import { useContextualBack } from "@/lib/use-back";
import { cn, localizedTitle } from "@/lib/utils";
import { getPerson, getTMDBImageUrl, PERSON_ROLES, type Colleague, type PersonFilm, type PersonRole, type PersonSort } from "@/lib/api";

const LINK = "inline-flex min-h-[24px] items-center font-mono text-[11px] text-primary underline underline-offset-4 hover:text-fg";

/** Four lines, and the rest on demand: until 2026-12-24 a long one was cut with no way to read on. */
function Biography({ text, wikidataId }: { text?: string | null; wikidataId?: string | null }) {
    const { t, language } = useLanguage();
    const ref = useRef<HTMLParagraphElement>(null);
    const [open, setOpen] = useState(false);
    const [cut, setCut] = useState(false);

    useEffect(() => {
        const p = ref.current;
        if (!p || open) return;
        const watch = new ResizeObserver(() => setCut(p.scrollHeight > p.clientHeight));
        watch.observe(p);
        return () => watch.disconnect();
    }, [open, text]);

    return (
        <>
            {text && (
                <p ref={ref} className={cn("mt-2 max-w-[90ch] whitespace-pre-line font-mono text-[12px] leading-relaxed text-fg-2", !open && "line-clamp-4")}>
                    {text}
                </p>
            )}
            <div className="mt-2 flex flex-wrap gap-x-5 gap-y-2">
                {cut && (
                    <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className={LINK}>
                        {t(open ? "dir.bio_less" : "dir.bio_more")}
                    </button>
                )}
                {wikidataId && (
                    // Wikidata forwards to the article in the reader's language, or in the first of the others that has one.
                    <a
                        href={`https://www.wikidata.org/wiki/Special:GoToLinkedPage/${language}wiki,enwiki,eswiki/${wikidataId}`}
                        target="_blank"
                        rel="noopener noreferrer"
                        className={LINK}
                    >
                        Wikipedia ↗
                    </a>
                )}
            </div>
        </>
    );
}

const chip = (on: boolean) =>
    cn("inline-flex min-h-[28px] items-center border px-2.5 font-mono text-[11px] transition-colors", on ? "border-primary bg-primary font-bold text-primary-ink" : "border-border-2 text-fg-2 hover:border-primary hover:text-primary");

function Colleagues({ title, role, people }: { title: string; role: PersonRole; people: Colleague[] }) {
    const { t } = useLanguage();
    if (!people.length) return null;
    return (
        <div className="border border-border-2 p-3">
            <h2 className="eyebrow mb-2">{title}</h2>
            <ul className="font-mono text-[12px] leading-[25px]">
                {people.slice(0, 4).map((p) => (
                    <li key={p.name} className="flex justify-between gap-3">
                        <span className="truncate">
                            <People role={p.role ?? role} names={[p.name]} />
                            {p.role && <span className="text-fg-3"> {t(`dossier.${p.role}`)}</span>}
                        </span>
                        <b className="font-normal text-primary">{p.films}</b>
                    </li>
                ))}
            </ul>
        </div>
    );
}

export function PersonPage({ role, name }: { role: PersonRole; name: string }) {
    const { t, language } = useLanguage();
    const [sort, setSort] = useState<PersonSort>("popularity");
    const [show, setShow] = useState<"all" | "unseen" | PersonFilm["kind"]>("all");
    const { look } = useOpenShell();
    const { canSave, ready, saved, toggle, failedId } = useWatchlist();
    const home = canSave ? "/feed" : "/";
    const goBack = useContextualBack(home);

    const { data, isLoading, error, refetch } = useQuery({
        // The bio is language-dependent, so the locale belongs in the key —
        // otherwise switching language serves the cached English page.
        queryKey: ["person", role, name, sort, language],
        queryFn: () => getPerson(role, name, sort, language),
        placeholderData: keepPreviousData, // another order is not another page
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
                <span className="font-display text-lg text-fg">{name}</span>
                <span>{t("director.empty")}</span>
                <button onClick={goBack} className="min-h-[24px] text-primary hover:underline">{t("ui.back")}</button>
            </div>
        );
    }

    const openFilm = (f: Omit<PersonFilm, "genres" | "kind"> & { genres?: string[] }) =>
        look({
            tmdb_id: f.tmdb_id,
            title: f.title,
            title_es: f.title_es,
            year: f.year,
            runtime: f.runtime,
            poster_url: f.poster_path,
            q: f.vectorbox_score,
            genres: f.genres,
        });
    const best = data.library?.best_unseen;
    const seen = (f: PersonFilm) => Boolean(data.library?.film_states?.[f.tmdb_id]?.seen);
    const kinds = (["feature", "documentary", "short"] as const).filter((k) => data.films.some((f) => f.kind === k));
    const passes = (f: PersonFilm, filter: typeof show) => filter === "all" || (filter === "unseen" ? !seen(f) : f.kind === filter);
    const filters = (["all", ...(data.library ? (["unseen"] as const) : []), ...(kinds.length > 1 ? kinds : [])] as const)
        .map((key) => ({ key, films: data.films.filter((f) => passes(f, key)).length }))
        .filter((f) => f.films > 0);
    const life = [
        data.birthday && t("dir.born_in").replace("{x}", data.birthday.slice(0, 4)),
        data.deathday && t("dir.died_in").replace("{x}", data.deathday.slice(0, 4)),
        data.place_of_birth,
    ].filter(Boolean);
    const work = [
        data.span && (data.span.from === data.span.to ? data.span.from : `${data.span.from}–${data.span.to}`),
        data.avg_score != null && `${t("dir.avg_q")} ${data.avg_score.toLocaleString(language)}`,
    ].filter(Boolean);
    // Nobody twice: whoever directs them is in the first box.
    const besides = (people: Colleague[]) => people.filter((p) => !data.directed_by.some((d) => d.name === p.name));

    return (
        <div className="mx-auto w-full max-w-6xl pb-8 pt-4">
            <SubScreenHeader crumb="crumbs.person" fallback={home} />
            <button
                onClick={goBack}
                className="mb-4 hidden border border-border-2 px-2.5 py-1 font-mono text-[11px] uppercase tracking-[0.1em] text-fg-2 transition-colors hover:border-primary hover:text-primary lg:block"
            >
                {t("ui.back")}
            </button>
            <header className="mb-4 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-3 border-b-2 border-primary pb-4">
                {data.profile_path && (
                    <div className="relative h-[136px] w-24 overflow-hidden border border-border-2 bg-bg-2">
                        <Image src={getTMDBImageUrl(data.profile_path, "w185") || ""} alt="" fill sizes="96px" className="object-cover" />
                    </div>
                )}
                <div className={cn("min-w-0", !data.profile_path && "col-span-2")}>
                    <h1 className="text-balance break-words font-display text-2xl leading-tight text-fg md:text-3xl">{data.name}</h1>
                    <p className="mt-1 font-mono text-[11px] leading-relaxed text-fg-3">
                        {life.length > 0 && <span className="block">{life.join(" · ")}</span>}
                        {work.length > 0 && <span className="block">{work.join(" · ")}</span>}
                    </p>
                    <nav aria-label={t("dir.trades")} className="mt-3 flex flex-wrap gap-1">
                        {PERSON_ROLES.filter((r) => r === role || data.roles[r]).map((r) => (
                            <Link key={r} href={`/${r}/${encodeURIComponent(data.name)}`} aria-current={r === role ? "page" : undefined} className={chip(r === role)}>
                                {t(`dir.trade_${r}`)} {r === role ? data.total : data.roles[r]}
                            </Link>
                        ))}
                    </nav>
                </div>
                <div className="col-span-2">
                    <Biography text={data.biography} wikidataId={data.wikidata_id} />
                </div>
            </header>

            {/* Yours: the only block about the reader, and the only one with an accent. */}
            {data.library && (
                <div className="mb-3 flex flex-wrap items-center justify-between gap-x-5 gap-y-1 border border-primary p-3 font-mono text-[12px] text-fg-2">
                    <span>
                        <b className="font-display text-lg font-normal text-primary">{data.library.seen}</b> {t("dir.seen_of").replace("{n}", String(data.total))}
                        {data.library.avg_rating != null && ` · ${t("dir.your_avg").replace("{n}", `${data.library.avg_rating.toLocaleString(language, { maximumFractionDigits: 1 })}★`)}`}
                        {/* Withheld under the floor: see MIN_FILMS_TO_COMPARE. */}
                        {!!data.library.vs_your_avg &&
                            ` (${data.library.vs_your_avg.toLocaleString(language, { signDisplay: "always", maximumFractionDigits: 1 })} ${t(data.library.vs_your_avg > 0 ? "dir.above_you" : "dir.below_you")})`}
                        {data.library.watchlisted > 0 && ` · ${data.library.watchlisted} ${t("dir.in_watchlist")}`}
                    </span>
                    {best && (
                        <span>
                            <span className="text-fg-3">{t("dir.next_up")}</span>{" "}
                            <button type="button" aria-haspopup="dialog" onClick={() => openFilm(best)} className="min-h-[24px] text-left text-fg underline decoration-border-2 underline-offset-4 transition-colors hover:text-primary">
                                {localizedTitle(best, language)}
                            </button>
                        </span>
                    )}
                </div>
            )}

            {/* Over every film they have, so the filters below never change it. */}
            <div className="mb-5 grid grid-cols-[repeat(auto-fit,minmax(min(260px,100%),1fr))] gap-3">
                {role === "director" ? (
                    <Colleagues title={t("dir.also_with")} role="actor" people={data.recurring_cast} />
                ) : (
                    <Colleagues title={t(role === "actor" ? "dir.directed_by" : "dir.works_for")} role="director" people={data.directed_by} />
                )}
                {role === "actor" ? (
                    <Colleagues title={t("dir.costars")} role="actor" people={besides(data.recurring_cast)} />
                ) : (
                    <Colleagues title={t("dir.team")} role="writer" people={role === "director" ? data.team : besides(data.team)} />
                )}
            </div>

            <div className={cn("mb-4 flex flex-wrap justify-between gap-x-5 gap-y-2.5", data.films.length < 2 && "hidden")}>
                <div role="group" aria-label={t("dir.show")} className="flex flex-wrap gap-1">
                    {filters.map(({ key, films }) => (
                        <button key={key} type="button" onClick={() => setShow(key)} aria-pressed={show === key} className={chip(show === key)}>
                            {t(`dir.show_${key}`)} {films}
                        </button>
                    ))}
                </div>
                <div role="group" aria-label={t("dir.order")} className="flex flex-wrap items-center gap-1">
                    <span aria-hidden className="mr-1 font-mono text-[11px] text-fg-3">{t("dir.order")}</span>
                    {(["popularity", "year", "score", "title"] as const).map((s) => (
                        <button key={s} type="button" onClick={() => setSort(s)} aria-pressed={sort === s} className={chip(sort === s)}>
                            {t(`director.sort_${s}`)}
                        </button>
                    ))}
                </div>
            </div>

            {failedId !== null && (
                <p role="alert" className="mb-3 font-mono text-[11px] text-danger">{t("ui.action_failed")}</p>
            )}

            {/* Columns follow the room there is: the side panel takes 420 px of a wide screen. */}
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-[repeat(auto-fill,minmax(140px,1fr))]">
                {data.films.filter((f) => passes(f, show)).map((f) => {
                    const state = data.library?.film_states?.[f.tmdb_id];
                    return (
                        <div key={f.tmdb_id} className="min-w-0">
                            <MovieCard
                                id={f.tmdb_id}
                                title={f.title}
                                title_es={f.title_es}
                                posterPath={f.poster_path}
                                year={f.year}
                                runtime={f.runtime}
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
