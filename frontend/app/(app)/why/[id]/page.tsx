"use client";

// Why-this · DENSITY 3 — real Trident v4 + VBS v3-B recommendation breakdown.

import { use } from "react";
import { isAxiosError } from "axios";
import { AcidError } from "@/components/ui/acid-error";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { getWhy } from "@/lib/api";
import { useContextualBack } from "@/lib/use-back";
import { SubScreenHeader } from "@/components/shell/sub-screen-header";
import { useLanguage, useLocalFields } from "@/components/language-provider";
import { TridentBar, auteurNote, AnchorList, NeighborList, ClusterCard } from "@/components/why-breakdown";
import { cn } from "@/lib/utils";

const fmtDur = (m?: number) => (m ? `${m}min` : "");

export default function WhyPage({ params }: { params: Promise<{ id: string }> }) {
    const { id } = use(params);
    const tmdbId = Number(id);
    const goBack = useContextualBack();
    const { t } = useLanguage();

    const localFields = useLocalFields();
    const { data: why, isLoading, error, refetch } = useQuery({
        queryKey: ["why", tmdbId],
        queryFn: () => getWhy(tmdbId),
        select: localFields,
        staleTime: 10 * 60 * 1000,
    });

    if (isLoading) {
        return (
            <div className="flex items-center justify-center py-32 font-mono text-xs uppercase tracking-widest text-fg-3">
                {t("why2.computing")}
            </div>
        );
    }
    if (!why && error && !(isAxiosError(error) && error.response?.status === 404)) {
        return <AcidError onRetry={() => refetch()} />;
    }
    if (!why) {
        return (
            <div className="py-32 text-center font-mono text-xs uppercase tracking-widest text-fg-3">
                {t("why2.none")} ·{" "}
                <button onClick={goBack} className="text-primary hover:underline">
                    {t("why2.back")}
                </button>
            </div>
        );
    }

    const q = why.q ?? 0;
    const qb = why.quality_breakdown;
    const rows = [
        {
            k: "vibe",
            cls: "border-l-primary",
            text: "text-primary",
            v: why.trident.vibe,
            active: why.signals_present?.vibe ?? why.trident.vibe > 0,
            label: t("why2.vibe_row"),
        },
        {
            k: "auteur",
            cls: "border-l-accent-purple",
            text: "text-accent-purple",
            v: why.trident.auteur,
            active: why.signals_present?.auteur ?? why.trident.auteur > 0,
            label: why.auteur ? `${why.auteur.name.toLowerCase()} · ${auteurNote(why.auteur.films_rated, t)}` : t("why2.no_auteur"),
        },
        {
            k: "crowd",
            cls: "border-l-fg-2",
            text: "text-fg-2",
            v: why.trident.crowd,
            active: why.signals_present?.crowd ?? why.trident.crowd > 0,
            label: (why.signals_present?.crowd ?? why.trident.crowd > 0) ? t("why2.crowd_row") : t("why2.no_crowd"),
        },
    ];

    return (
        <div className="space-y-6 pb-10 pt-4">
            <SubScreenHeader crumb="crumbs.why" fallback="/feed" />
            <button
                onClick={goBack}
                className="hidden border border-border-2 px-2.5 py-1 font-mono text-[11px] uppercase tracking-[0.1em] text-fg-2 transition-colors hover:border-primary hover:text-primary lg:inline-block"
            >
                {t("ui.back")}
            </button>

            <div className="flex flex-wrap items-end justify-between gap-4 border-b-2 border-primary pb-4">
                <div>
                    <div className="font-display text-[10px] uppercase tracking-[0.2em] text-primary">{t("why2.breakdown")}</div>
                    <h1 className="mt-1.5 font-display text-4xl uppercase tracking-[-0.02em] text-fg md:text-5xl">{why.title}</h1>
                    <div className="mt-1 font-mono text-[11px] text-fg-3">
                        {[why.director, why.year, fmtDur(why.runtime)].filter(Boolean).join(" · ")}
                    </div>
                </div>
                <div className="text-right">
                    <div className="font-display text-5xl font-bold leading-none tracking-[-0.04em] text-primary md:text-6xl">
                        Q{q ? Math.round(q) : "—"}
                    </div>
                    {why.rank != null && why.rank_pool != null && (
                        <div className="mt-1 font-mono text-[11px] tracking-[0.1em] text-fg-3">
                            RANK {why.rank}/{why.rank_pool}
                        </div>
                    )}
                </div>
            </div>

            {why.anti_vector_warning && (
                <div className="border border-danger/60 bg-danger/10 px-4 py-3 font-mono text-[11px] text-danger">
                    {t("why2.anti_vector_warn")}{" "}
                    <Link href={`/movie/${why.anti_vector_warning.closest_tmdb_id}`} className="underline hover:text-fg">
                        {why.anti_vector_warning.closest_title}
                    </Link>{" "}
                    (cos {why.anti_vector_warning.cosine.toFixed(2)}).
                </div>
            )}

            <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
                <div>
                    <h2 className="mb-2.5 font-display text-[11px] uppercase tracking-[0.2em] text-fg-3">{t("why2.s1")}</h2>
                    <TridentBar trident={why.trident} height={16} showLabels={false} />
                    <div className="mt-3.5 flex flex-col gap-2">
                        {rows.map((r) => (
                            <div key={r.k} className={cn("border-l-[3px] bg-bg-2 px-3 py-2.5", r.cls)}>
                                <div className="mb-1 flex items-baseline justify-between">
                                    <span className={cn("font-display text-[11px] uppercase tracking-[0.15em]", r.text)}>
                                        {r.k} · {r.active ? t("why2.signal_active") : t("why2.signal_off")}
                                    </span>
                                    <span className={cn("font-display text-[11px] font-bold", r.text)}>
                                        {Math.round(r.v * 100)}%
                                    </span>
                                </div>
                                <div className="font-mono text-[11px] leading-snug text-fg-2">{r.label}</div>
                            </div>
                        ))}
                    </div>

                    <h2 className="mb-2.5 mt-6 font-display text-[11px] uppercase tracking-[0.2em] text-fg-3">{t("why2.s2")}</h2>
                    <AnchorList anchors={why.anchors} posterW={36} />
                </div>

                <div>
                    <h2 className="mb-2.5 font-display text-[11px] uppercase tracking-[0.2em] text-fg-3">{t("why2.s3")}</h2>
                    {why.cluster ? (
                        <ClusterCard cluster={why.cluster} />
                    ) : (
                        <div className="border border-dashed border-border-2 p-3.5 font-mono text-[11px] text-fg-3">
                            {t("why2.no_cluster")}
                        </div>
                    )}

                    <h2 className="mb-2.5 mt-6 font-display text-[11px] uppercase tracking-[0.2em] text-fg-3">{t("why2.s4")}</h2>
                    <NeighborList neighbors={why.neighbors} />

                    {qb && (
                        <>
                            <h2 className="mb-2.5 mt-6 font-display text-[11px] uppercase tracking-[0.2em] text-fg-3">
                                {t("why2.vbs_title")}
                            </h2>
                            <div className="border border-border-2 bg-bg-2 p-3.5 font-mono text-[11px] space-y-2">
                                <div className="flex items-center justify-between border-b border-dashed border-border-2 pb-2">
                                    <span className="text-fg-2">
                                        {t("why2.min_vbs_label")} · Q≥{qb.min_vbs}
                                    </span>
                                    <span className={qb.passes_min_vbs ? "text-primary font-bold" : "text-danger font-bold"}>
                                        {qb.passes_min_vbs ? t("why2.passes") : t("why2.below_floor")}
                                    </span>
                                </div>
                                <div className="grid grid-cols-2 gap-2 text-[11px] text-fg-2">
                                    <div>
                                        Letterboxd ({Math.round(qb.sources.letterboxd.weight * 100)}%):{" "}
                                        <b className="text-fg">{qb.sources.letterboxd.rating != null ? `${qb.sources.letterboxd.rating.toFixed(2)}★` : "—"}</b>
                                    </div>
                                    <div>
                                        IMDb ({Math.round(qb.sources.imdb.weight * 100)}%):{" "}
                                        <b className="text-fg">{qb.sources.imdb.rating != null ? qb.sources.imdb.rating.toFixed(1) : "—"}</b>
                                    </div>
                                    <div>
                                        Metacritic ({Math.round(qb.sources.metacritic.weight * 100)}%):{" "}
                                        <b className="text-fg">{qb.sources.metacritic.rating != null ? qb.sources.metacritic.rating : "—"}</b>
                                    </div>
                                    <div>
                                        TMDB ({Math.round(qb.sources.tmdb.weight * 100)}%):{" "}
                                        <b className="text-fg">{qb.sources.tmdb.rating != null ? qb.sources.tmdb.rating.toFixed(1) : "—"}</b>
                                    </div>
                                </div>
                            </div>
                        </>
                    )}
                </div>
            </div>
        </div>
    );
}
