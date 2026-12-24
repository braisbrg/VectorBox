"use client";

import { useAuth } from "@clerk/nextjs";
import { useQuery } from "@tanstack/react-query";
import { useLanguage, useLocalFields } from "@/components/language-provider";
import { Sentence, type Line } from "@/components/film-parts";
import { getWhy, type WhyBreakdown } from "@/lib/api";
import type { Contributor } from "@/types/feed";
import { localizedTitle } from "@/lib/utils";

/** The row's own reason: it is the one that put the film there. */
function rowReason(contributors: Contributor[] | undefined, sectionId: string, language: string): Line | null {
    const c = contributors?.find((x) => x.seed_title || x.director || x.actor);
    if (c?.seed_title) {
        const x = localizedTitle({ title: c.seed_title, title_es: c.seed_title_es }, language);
        return c.seed_rating
            ? { key: "reason.seed_rated", vars: { x, n: `${c.seed_rating.toLocaleString(language)}★` } }
            : { key: "reason.seed_liked", vars: { x } };
    }
    if (c?.director) return { key: "reason.director", vars: { x: c.director } };
    if (c?.actor) return { key: "reason.actor", vars: { x: c.actor } };
    if (sectionId.startsWith("hidden_gems")) return { key: "reason.gems" };
    if (sectionId.startsWith("wildcard")) return { key: "reason.wildcard" };
    if (sectionId === "popular_letterboxd") return { key: "reason.popular" };
    return null;
}

/** One fact from the breakdown, the strongest signal first. `anchors` are films the reader liked; `neighbors` may not be. */
export function whyReason(why: WhyBreakdown, language: string): Line | null {
    const { trident, auteur, anchors, signals_present: present } = why;
    const like = anchors[0]?.alike ? anchors[0] : null;
    const lines: Record<keyof typeof trident, Line | null> = {
        auteur: auteur?.films_rated
            ? { key: auteur.films_rated === 1 ? "reason.auteur_one" : "reason.auteur_many", vars: { x: auteur.name, n: String(auteur.films_rated) } }
            : null,
        vibe: like
            ? {
                  key: like.rating != null ? "reason.like_rated" : "reason.like_liked",
                  vars: { x: like.title, n: like.rating != null ? `${like.rating.toLocaleString(language)}★` : "" },
              }
            : null,
        crowd: (present?.crowd ?? trident.crowd > 0) ? { key: "reason.crowd" } : null,
    };
    const strongest = (["auteur", "vibe", "crowd"] as const).toSorted((a, b) => trident[b] - trident[a]);
    return strongest.map((k) => lines[k]).find(Boolean) ?? null;
}

/** What can be said without knowing the reader: guests, or a film the breakdown has nothing on. */
function plainReason(sectionId: string, contributors: Contributor[] | undefined): Line {
    if (/watchlist|available_now/.test(sectionId)) return { key: "reason.list" };
    if (contributors?.some((c) => c.type === "genre")) return { key: "reason.genres" };
    if (sectionId === "upcoming") return { key: "reason.upcoming" };
    if (sectionId === "niche_picks") return { key: "reason.theme" };
    return { key: "reason.quality" };
}

/** Why this film, in one sentence. `line` is the reason of the screen it was opened from, when it has one. */
export function FilmReason({
    tmdbId,
    contributors,
    sectionId = "",
    line,
}: {
    tmdbId: number;
    contributors?: Contributor[];
    sectionId?: string;
    line?: Line;
}) {
    const { language } = useLanguage();
    const { isSignedIn } = useAuth();
    const localFields = useLocalFields();
    const own = line ?? rowReason(contributors, sectionId, language);
    const { data: why, isLoading } = useQuery({
        queryKey: ["why", tmdbId],
        queryFn: () => getWhy(tmdbId),
        select: localFields,
        staleTime: 10 * 60 * 1000,
        retry: 1,
        enabled: Boolean(isSignedIn) && !own,
    });
    if (isLoading) return <span aria-hidden className="inline-block h-3 w-48 max-w-full animate-pulse bg-border-2 align-middle" />;
    return <Sentence line={own ?? (why && whyReason(why, language)) ?? plainReason(sectionId, contributors)} />;
}
