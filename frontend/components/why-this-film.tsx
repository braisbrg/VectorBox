"use client";

import { useQuery } from "@tanstack/react-query";
import type { Contributor } from "@/types/feed";
import { getWhy } from "@/lib/api";
import { useLanguage, useLocalFields } from "@/components/language-provider";
import { contributorLabel, releaseText } from "@/lib/utils";
import {
    TridentBar,
    NeighborMiniRow,
    ClusterPill,
    BreakdownCta,
    dominantReason,
} from "@/components/why-breakdown";

const SECTION_REASONS = ["because_you_watched", "niche_picks", "picked_for_you", "available_now", "hidden_gems", "auteur", "cult_actor", "wildcard"];

function sectionReason(sectionId = ""): string {
    if (sectionId.startsWith("watchlist")) return "hero.label_watchlist";
    if (sectionId.includes("random")) return "sec_info.wildcard";
    const known = SECTION_REASONS.find((id) => sectionId.startsWith(id));
    return known ? `sec_info.${known}` : "why.no_signals";
}

const WEIGHTED = ["vibe", "auteur", "crowd", "cult_actor", "watchlist"];

/** Legacy contributor-based rendering — fallback when /why is unavailable. */
function ContributorFallback({ contributors, sectionId }: { contributors?: Contributor[]; sectionId?: string }) {
    const { t, language } = useLanguage();
    if (!contributors || contributors.length === 0) {
        return (
            <p className="mt-2 text-[11px] text-fg-2">
                <span className="mr-2 text-primary">{t("hero.why_this")}</span>
                {t(sectionReason(sectionId))}
            </p>
        );
    }
    return (
        <div className="space-y-2">
            {contributors.map((c) => (
                <div key={`${c.type}:${c.seed_title ?? ""}:${c.director ?? c.actor ?? c.cluster_name ?? ""}`} className="space-y-0.5">
                    {c.type === "anchor" && (
                        <>
                            <p className="text-xs text-primary">{t("why.similar_to")} {c.seed_title} ({c.seed_year})</p>
                            <p className="text-[11px] text-fg-3">
                                {t("why.you_rated")} {c.seed_rating}★ · {t("why.similarity")} {Math.round((c.similarity ?? 0) * 100)}%
                            </p>
                        </>
                    )}
                    {c.type === "cluster" && (
                        <>
                            <p className="text-xs text-primary">{t("why.matches_cluster")} {c.cluster_name}</p>
                            {c.medoid_title && <p className="text-[11px] text-fg-3">{t("why.anchored_to")} {c.medoid_title}</p>}
                        </>
                    )}
                    {c.type === "upcoming" && (
                        <div className="space-y-0.5">
                            <p className="text-xs uppercase text-primary">{releaseText(c, t, language)?.badge}</p>
                            <p className="text-[11px] text-fg-3">{releaseText(c, t, language)?.note}</p>
                        </div>
                    )}
                    {/* El inspector es el sitio con espacio para decir de QUÉ servicio
                        se va: en la carátula sólo cabe el nombre y los días. */}
                    {c.type === "leaving_soon" && (
                        <div className="space-y-0.5">
                            <p className="text-xs text-warn">{t("release.leaving").replace("{x}", c.service ?? "")}</p>
                            <p className="text-[11px] text-fg-3">{releaseText(c, t, language)?.note}</p>
                        </div>
                    )}
                    {WEIGHTED.includes(c.type) && (
                        <div className="flex items-center justify-between gap-2">
                            <p className="text-xs text-primary">{contributorLabel(c.label, t)}</p>
                            {contributors.filter((x) => WEIGHTED.includes(x.type)).length > 1 && (
                                <p className="shrink-0 text-[11px] text-fg-3">{Math.round((c.score ?? 0) * 100)}%</p>
                            )}
                        </div>
                    )}
                </div>
            ))}
        </div>
    );
}

interface WhyThisFilmProps {
    tmdbId: number;
    contributors?: Contributor[];
    sectionId?: string;
}

/**
 * Why-this · DENSITY 1 (compact rail) — handoff why-this.jsx Why_V1_Compact.
 * Trident bar → dominant-axis one-liner → cluster pill → nearest-neighbor
 * mini-row → "see full breakdown →". Falls back to contributor rendering
 * when the /why endpoint has no data for this user/film.
 */
export function WhyThisFilm({ tmdbId, contributors, sectionId }: WhyThisFilmProps) {
    const { t } = useLanguage();
    const localFields = useLocalFields();
    const { data: why } = useQuery({
        queryKey: ["why", tmdbId],
        queryFn: () => getWhy(tmdbId),
        select: localFields,
        staleTime: 10 * 60 * 1000,
        retry: 1,
    });

    return (
        <div className="space-y-3">
            <p className="font-display text-[11px] uppercase tracking-[0.15em] text-primary">{t("why.title")}</p>
            {why ? (
                <>
                    <TridentBar trident={why.trident} />
                    <div className="font-mono text-[11px] leading-relaxed text-fg">{dominantReason(why, t)}</div>
                    <ClusterPill cluster={why.cluster} />
                    <NeighborMiniRow neighbors={why.neighbors} />
                    <BreakdownCta tmdbId={tmdbId} />
                </>
            ) : (
                <ContributorFallback contributors={contributors} sectionId={sectionId} />
            )}
        </div>
    );
}
