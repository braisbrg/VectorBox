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
import { useShell } from "@/components/shell/shell-context";
import { useLanguage, useLocalFields } from "@/components/language-provider";
import { TridentBar, auteurNote, AnchorList, NeighborList, ClusterCard } from "@/components/why-breakdown";
import { cn, fmtRuntime, fmtScore, roundedQ } from "@/lib/utils";

export default function WhyPage({ params }: { params: Promise<{ id: string }> }) {
    const { id } = use(params);
    const tmdbId = Number(id);
    const goBack = useContextualBack();
    const { language, t } = useLanguage();
    const { look } = useShell();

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

    const q = roundedQ(why.q);
    const qb = why.quality_breakdown;
    const warning = why.anti_vector_warning;
    const vibeActive = why.signals_present?.vibe ?? why.trident.vibe > 0;
    const crowdActive = why.signals_present?.crowd ?? why.trident.crowd > 0;
    const rows = [
        {
            k: "vibe",
            cls: "border-l-primary",
            text: "text-primary",
            v: why.trident.vibe,
            active: vibeActive,
            label: t(vibeActive ? "why2.vibe_row" : "why2.no_vibe"),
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
            active: crowdActive,
            label: t(crowdActive ? "why2.crowd_row" : "why2.no_crowd"),
        },
    ];
    const sources = qb
        ? (
              [
                  ["Letterboxd", qb.sources.letterboxd, 5],
                  ["IMDb", qb.sources.imdb, 10],
                  ["Metacritic", qb.sources.metacritic, 100],
                  ["TMDB", qb.sources.tmdb, 10],
              ] as const
          ).filter(([, source]) => source.rating)
        : [];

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
                <div className="min-w-0">
                    <div className="font-display text-[10px] uppercase tracking-[0.2em] text-primary">{t("why2.breakdown")}</div>
                    <h1 className="mt-1.5 break-words font-display text-4xl uppercase tracking-[-0.02em] text-fg md:text-5xl">
                        <Link href={`/movie/${tmdbId}`} className="transition-colors hover:text-primary hover:underline">
                            {why.title}
                        </Link>
                    </h1>
                    <div className="mt-1 font-mono text-[11px] text-fg-3">
                        {[why.director, why.year, fmtRuntime(why.runtime)].filter(Boolean).join(" · ")}
                    </div>
                </div>
                <div className="text-right">
                    {q != null && (
                        <div className="font-display text-5xl font-bold leading-none tracking-[-0.04em] text-primary md:text-6xl">
                            Q{q}
                        </div>
                    )}
                    {why.rank != null && why.rank_pool != null && (
                        <div className="mt-1 font-mono text-[11px] tracking-[0.1em] text-fg-3">
                            {t("why2.rank").replace("{n}", String(why.rank)).replace("{m}", String(why.rank_pool))}
                        </div>
                    )}
                </div>
            </div>

            {warning && (
                <div className="border border-danger/60 bg-danger/10 px-4 py-3 font-mono text-[11px] text-danger">
                    {t("why2.anti_vector_warn")}{" "}
                    <button
                        type="button"
                        aria-haspopup="dialog"
                        onClick={() => look({ tmdb_id: warning.closest_tmdb_id, title: warning.closest_title })}
                        className="underline hover:text-fg"
                    >
                        {warning.closest_title}
                    </button>{" "}
                    (cos {warning.cosine.toFixed(2)}).
                </div>
            )}

            <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
                <div className="min-w-0">
                    <h2 className="mb-2.5 font-display text-[11px] uppercase tracking-[0.2em] text-fg-3">{t("why2.s1_weighed")}</h2>
                    <TridentBar trident={why.trident} />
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

                <div className="min-w-0">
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
                                    {sources.map(([name, source, base]) => (
                                        <div key={name}>
                                            {name} ({Math.round(source.weight * 100)}%):{" "}
                                            <b className="text-fg">{fmtScore(source.rating!, base, language)}</b>
                                        </div>
                                    ))}
                                </div>
                            </div>
                        </>
                    )}
                </div>
            </div>
        </div>
    );
}
