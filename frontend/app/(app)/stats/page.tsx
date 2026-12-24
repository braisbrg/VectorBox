"use client";

// Stats sub-screen — the distributions behind /you's headline numbers.
// ponytail: bars are CSS, no chart dependency. ACID is already rectangles;
// recharts would ship ~90kb to draw a div with a width.

import { useQuery } from "@tanstack/react-query";
import { AcidError } from "@/components/ui/acid-error";
import { getMyStats, StatsFilm, StatsResponse } from "@/lib/api";
import { YouHubTabs } from "@/components/you-hub-tabs";
import { useLanguage, useLocalFields } from "@/components/language-provider";
import { useShell } from "@/components/shell/shell-context";
import { cn, genreLabel } from "@/lib/utils";

function Panel({ label, note, children }: { label: string; note?: string; children: React.ReactNode }) {
    return (
        <div className="border border-border-2 bg-bg-2">
            <div className="flex items-baseline justify-between gap-3 border-b border-border-2 bg-bg-3 px-3 py-1.5">
                <span className="font-display text-[10px] uppercase tracking-[0.15em] text-fg-3">{label}</span>
                {note && <span className="font-mono text-[10px] text-fg-3">{note}</span>}
            </div>
            <div className="p-4">{children}</div>
        </div>
    );
}

/** Horizontal ranked bars — genres, languages, directors, decades. */
function Bars({ rows }: { rows: { name: string; films: number }[] }) {
    const { language } = useLanguage();
    const max = Math.max(...rows.map((r) => r.films), 1);
    return (
        <div className="space-y-1.5">
            {rows.map((r) => (
                <div key={r.name} className="flex items-center gap-2.5 font-mono text-xs text-fg-3">
                    <span className="w-[92px] truncate lowercase" title={r.name}>{r.name}</span>
                    <span className="relative h-[7px] flex-1 border border-border-2 bg-bg-3">
                        <i className="absolute inset-y-0 left-0 bg-primary" style={{ width: `${(r.films / max) * 100}%` }} />
                    </span>
                    <b className="w-8 text-right font-display font-normal text-fg">{r.films.toLocaleString(language)}</b>
                </div>
            ))}
        </div>
    );
}

/** Vertical columns — star histogram and films per calendar year. */
function Columns({ rows }: { rows: { label: string; films: number }[] }) {
    const max = Math.max(...rows.map((r) => r.films), 1);
    return (
        <div className="flex h-[150px] items-end gap-[3px]">
            {rows.map((r) => (
                <div key={r.label} className="flex h-full flex-1 flex-col justify-end gap-1" title={`${r.label} · ${r.films}`}>
                    {/* A zero stays empty; anything non-zero keeps a visible stub. */}
                    <span
                        className="w-full bg-primary opacity-80"
                        style={{ height: r.films ? `${Math.max(2, (r.films / max) * 100)}%` : 0 }}
                    />
                    <span className="text-center font-mono text-[10px] text-fg-3">{r.label}</span>
                </div>
            ))}
        </div>
    );
}

/** Ranked film list — the divergence and rewatch panels. */
function FilmRows({ rows }: { rows: (StatsFilm & { value: string })[] }) {
    const { look } = useShell();
    return (
        <div className="space-y-1">
            {rows.map((f) => (
                <button
                    key={f.tmdb_id}
                    type="button"
                    onClick={() => look({ tmdb_id: f.tmdb_id, title: f.title, title_es: f.title_es, year: f.year })}
                    className="group flex w-full items-baseline gap-2 text-left font-mono text-[11px]"
                >
                    <span className="flex-1 truncate text-fg-2 group-hover:text-primary" title={f.title}>{f.title}</span>
                    {f.year && <span className="text-fg-3">{f.year}</span>}
                    <b className="w-10 shrink-0 text-right font-display font-normal text-primary">{f.value}</b>
                </button>
            ))}
        </div>
    );
}

/** Average ★ per decade. Zero-based on purpose: an axis cropped to the spread
 *  would turn a 0.7★ drift into a cliff. The numbers carry the detail. */
function RatingBars({ rows }: { rows: { decade: number; avg: number; films: number }[] }) {
    const { language } = useLanguage();
    return (
        <div className="space-y-1.5">
            {rows.map((r) => (
                <div key={r.decade} className="flex items-center gap-2.5 font-mono text-xs text-fg-3">
                    <span className="w-[52px]">{r.decade}s</span>
                    <span className="relative h-[7px] flex-1 border border-border-2 bg-bg-3">
                        <i className="absolute inset-y-0 left-0 bg-primary" style={{ width: `${(r.avg / 5) * 100}%` }} />
                    </span>
                    <b className="min-w-8 text-right font-display font-normal text-fg">{r.avg.toLocaleString(language, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</b>
                </div>
            ))}
        </div>
    );
}

/** Plano de los dos ejes con el centro de masa del gusto. Es lo único que se
 *  puede dibujar honestamente con dos dimensiones ortogonales: un mapa, no
 *  cuatro barras — cuatro barras sugerirían que los cuadrantes suman el total,
 *  y dejan fuera la banda muerta del centro. */
function MoodPlane({ mood }: { mood: StatsResponse["mood"] }) {
    const { t, language } = useLanguage();
    const say = (n: number) => n.toLocaleString(language);
    const cells = Object.fromEntries(mood.quadrants.map((q) => [q.name, q.films]));
    const max = Math.max(...mood.quadrants.map((q) => q.films), 1);
    // 0-100 → porcentaje del lado. La humanidad va en X, la gravedad en Y invertida
    // (densa arriba), que es como se leyó siempre en las tablas.
    const x = mood.humanidad ?? 50;
    const y = 100 - (mood.gravedad ?? 50);

    const Cell = ({ q, cls }: { q: string; cls: string }) => (
        <div className={cn("flex flex-col justify-between p-2", cls)}>
            <span className="font-mono text-[10px] uppercase tracking-wide text-fg-3">{t(`mood.${q}`)}</span>
            <span className="font-display text-lg text-fg">{say(cells[q] ?? 0)}</span>
        </div>
    );

    return (
        <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
            <div className="relative aspect-square w-full max-w-[220px] border border-border-2">
                <div className="grid h-full grid-cols-2 grid-rows-2">
                    {/* opacidad por peso relativo: dónde vive de verdad tu gusto */}
                    <Cell q="dark" cls="border-b border-r border-border-2" />
                    <Cell q="moving" cls="border-b border-border-2" />
                    <Cell q="popcorn" cls="border-r border-border-2" />
                    <Cell q="comforting" cls="" />
                </div>
                {mood.gravedad !== null && (
                    <span
                        className="absolute size-2.5 -translate-x-1/2 -translate-y-1/2 rotate-45 bg-primary ring-2 ring-bg"
                        style={{ left: `${x}%`, top: `${y}%` }}
                        title={`${t("stats.mood_centre")}: ${[mood.gravedad, mood.humanidad].flatMap((n) => (n === null ? [] : say(n))).join(" / ")}`}
                    />
                )}
            </div>
            <div className="font-mono text-[11px] text-fg-3">
                <div className="eyebrow mb-1">{t("stats.mood_centre")}</div>
                {mood.gravedad !== null && (
                    <p>
                        {t("stats.mood_gravedad")} <b className="font-display font-normal text-primary">{say(mood.gravedad)}</b>
                    </p>
                )}
                {mood.humanidad !== null && (
                    <p>
                        {t("stats.mood_humanidad")} <b className="font-display font-normal text-primary">{say(mood.humanidad)}</b>
                    </p>
                )}
                <p className="tiny mt-2">
                    {max > 0 ? t("stats.mood_note") : ""}
                </p>
            </div>
        </div>
    );
}

export default function StatsPage() {
    const { t, language } = useLanguage();
    const localFields = useLocalFields();
    const { data, isLoading, isError, refetch } = useQuery<StatsResponse>({
        queryKey: ["stats"],
        queryFn: getMyStats,
        select: localFields,
        staleTime: 5 * 60 * 1000,
    });

    if (isError && !data) {
        return (
            <div className="space-y-5 pt-6">
                <YouHubTabs />
                <AcidError onRetry={() => refetch()} />
            </div>
        );
    }

    if (isLoading || !data) {
        return (
            <div className="space-y-5 pt-6">
                <YouHubTabs />
                <div className="flex items-center justify-center py-24 font-mono text-xs uppercase tracking-widest text-fg-3">
                    {t("stats.loading")}
                </div>
            </div>
        );
    }

    if (!data.films) {
        return (
            <div className="space-y-5 pt-6">
                <YouHubTabs />
                <div className="border border-dashed border-border-2 p-8 text-center">
                    <p className="font-display text-3xl text-primary">◫</p>
                    <p className="mt-3 font-display text-lg uppercase text-fg">{t("stats.empty")}</p>
                    <p className="tiny mt-1.5">{t("stats.empty_note")}</p>
                </div>
            </div>
        );
    }

    // ponytail: Intl already knows every weekday name — no 14 new locale keys.
    const dow = new Intl.DateTimeFormat(language, { weekday: "short" });
    const languages = new Intl.DisplayNames(language, { type: "language" });

    const say = (n: number) => n.toLocaleString(language);
    // Your stars doubled minus IMDb's score: points out of 10, always signed.
    const points = (n: number) => n.toLocaleString(language, { maximumFractionDigits: 2, signDisplay: "exceptZero" });

    const headline: [string, string][] = [
        [say(data.films), t("stats.films")],
        [say(data.runtime.total_hours), t("stats.hours")],
        // 0 means no film has a known length.
        ...(data.runtime.avg_minutes ? [[say(data.runtime.avg_minutes), t("stats.avg_runtime")] as [string, string]] : []),
        [say(data.rated_films), t("stats.rated")],
    ];

    return (
        <div className="space-y-5 pt-6">
            <YouHubTabs />

            <div>
                <h1 className="font-display text-2xl uppercase tracking-[-0.02em] text-fg">{t("stats.title")}</h1>
                <p className="tiny mt-1">{t("stats.subtitle")}</p>
            </div>

            <div className="grid grid-cols-2 gap-2.5 lg:grid-cols-4">
                {headline.map(([v, l]) => (
                    <div key={l} className="border border-border p-2.5 font-mono text-[10px] uppercase tracking-[0.06em] text-fg-3">
                        <span className="mb-0.5 block font-display text-2xl normal-case text-primary">{v}</span>
                        {l}
                    </div>
                ))}
            </div>

            {/* Divergence — the one number here you cannot get from Letterboxd. */}
            {data.vs_crowd.delta !== null && (
                <Panel
                    label={t("stats.vs_crowd")}
                    note={`${data.vs_crowd.films}/${data.films} ${t("stats.with_both")}`}
                >
                    <p className="tiny mb-3">{t("stats.points_of_10")}</p>
                    <div className="grid grid-cols-1 gap-5 lg:grid-cols-[160px_minmax(0,1fr)_minmax(0,1fr)]">
                        <div>
                            <span className="block font-display text-3xl text-primary">
                                {points(data.vs_crowd.delta)}
                            </span>
                            <p className="tiny mt-1">
                                {data.vs_crowd.delta >= 0 ? t("stats.kinder") : t("stats.harsher")}
                            </p>
                        </div>
                        {/* Whoever rates everything high has none in the second list: its lowest gaps still favour them. */}
                        {([["stats.you_higher", data.vs_crowd.above.filter((f) => f.delta > 0)], ["stats.crowd_higher", data.vs_crowd.below.filter((f) => f.delta < 0)]] as const).map(
                            ([label, films]) =>
                                films.length > 0 && (
                                    <div key={label}>
                                        <div className="eyebrow mb-1.5">{t(label)}</div>
                                        <FilmRows rows={films.map((f) => ({ ...f, value: points(f.delta) }))} />
                                    </div>
                                ),
                        )}
                    </div>
                </Panel>
            )}

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                <Panel label={t("stats.ratings")} note={`${data.rated_films}/${data.films}`}>
                    <Columns rows={data.rating_histogram.map((r) => ({ label: say(r.stars), films: r.films }))} />
                </Panel>

                {/* Two things are missing here, and the note names both: films with
                    no date at all, and films whose only date is a bulk-log day.
                    A short bar means "not measurable", never "a quiet year". */}
                <Panel label={t("stats.per_year")} note={`${data.diary_films}/${data.films} ${t("stats.dated")}`}>
                    {data.per_year.length ? (
                        <Columns rows={data.per_year.map((r) => ({ label: `${r.year}`.slice(2), films: r.films }))} />
                    ) : (
                        <p className="tiny">{t("stats.no_dates")}</p>
                    )}
                </Panel>

                {/* La nota lleva `mood.films`, no `films`: los cuadrantes dejan
                    fuera la banda muerta y las pelis sin ejes. */}
                <Panel label={t("stats.mood")} note={`${data.mood.films}/${data.films}`}>
                    {data.mood.gravedad !== null ? (
                        <MoodPlane mood={data.mood} />
                    ) : (
                        <p className="tiny">{t("stats.not_enough")}</p>
                    )}
                </Panel>

                {[
                    { key: "decades", rows: data.decades.map((d) => ({ name: `${d.decade}s`, films: d.films })) },
                    { key: "genres", rows: data.genres.map((g) => ({ ...g, name: genreLabel(g.name, t) })) },
                    { key: "directors", rows: data.directors },
                    { key: "actors", rows: data.actors, note: t("stats.leads_only") },
                    { key: "languages", rows: data.languages.map((l) => ({ ...l, name: languages.of(l.name) ?? l.name })) },
                    { key: "countries", rows: data.countries },
                ].map((panel) => (
                    <Panel key={panel.key} label={t(`stats.${panel.key}`)} note={panel.note}>
                        <Bars rows={panel.rows} />
                    </Panel>
                ))}

                <Panel label={t("stats.decade_ratings")} note={t("stats.scale_0_5")}>
                    {data.decade_ratings.length ? (
                        <RatingBars rows={data.decade_ratings} />
                    ) : (
                        <p className="tiny">{t("stats.not_enough")}</p>
                    )}
                </Panel>

                <Panel label={t("stats.runtime_bands")}>
                    <Bars rows={data.runtime_bands} />
                </Panel>

                <Panel label={t("stats.obscurity")} note={`${data.obscurity.films}/${data.films}`}>
                    {data.obscurity.median_votes !== null ? (
                        <div className="flex items-baseline gap-6">
                            <div>
                                <span className="block font-display text-2xl text-primary">
                                    {data.obscurity.median_votes.toLocaleString(language)}
                                </span>
                                <p className="tiny mt-1">{t("stats.median_votes")}</p>
                            </div>
                            <div>
                                <span className="block font-display text-2xl text-primary">
                                    {(data.obscurity.obscure_share ?? 0).toLocaleString(language, { style: "percent" })}
                                </span>
                                <p className="tiny mt-1">{t("stats.obscure_share")}</p>
                            </div>
                        </div>
                    ) : (
                        <p className="tiny">{t("stats.not_enough")}</p>
                    )}
                </Panel>

                <Panel
                    label={t("stats.rewatches")}
                    note={`${data.rewatches.films} · +${data.rewatches.extra_plays}`}
                >
                    {data.rewatches.top.length ? (
                        <FilmRows
                            rows={data.rewatches.top.map((f) => ({ ...f, value: `×${f.plays}` }))}
                        />
                    ) : (
                        <p className="tiny">{t("stats.no_rewatches")}</p>
                    )}
                </Panel>

                {/* Hidden entirely without a diary — seven zeroes would read as a
                    finding ("you never watch on Sundays") instead of no data. */}
                {data.weekday.length > 0 && (
                    <Panel label={t("stats.weekday")} note={`${data.diary_films}/${data.films} ${t("stats.dated")}`}>
                        <Columns
                            rows={data.weekday.map((w) => ({
                                // 2024-01-01 was a Monday, so +day lands on the right name.
                                label: dow.format(new Date(Date.UTC(2024, 0, 1 + w.day))),
                                films: w.films,
                            }))}
                        />
                    </Panel>
                )}
            </div>
        </div>
    );
}
