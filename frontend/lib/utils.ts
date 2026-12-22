import type { Contributor } from "@/types/feed";
import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
    return twMerge(clsx(inputs));
}

export function fmtRuntime(m?: number | null, compact = false): string | null {
    if (!m) return compact ? "TBA" : null;
    if (compact) return m >= 60 ? `${Math.floor(m / 60)}H${String(m % 60).padStart(2, "0")}` : `${m}M`;
    return m >= 60 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${m}m`;
}

export function localizedTitle(item: { title: string; title_es?: string | null }, language: string): string {
    return language === "es" && item.title_es ? item.title_es : item.title;
}

export function localizedOverview(
    item: { overview?: string | null; overview_es?: string | null },
    language: string,
): string | undefined {
    return (language === "es" && item.overview_es ? item.overview_es : item.overview) || undefined;
}

export function roundedQ(score?: number | null): number | null {
    return score != null && score > 0 ? Math.round(score) : null;
}

const CONTRIBUTOR_LABELS: Record<string, string> = {
    "Semantic Match": "hero.label_semantic",
    "Director/Actor You Follow": "hero.label_auteur",
    "Crowd Signal": "hero.label_crowd",
    "Critically acclaimed, under the radar": "hero.label_gems",
    "In your watchlist": "hero.label_watchlist",
    "Outside your comfort zone": "hero.label_wildcard",
    "High quality discovery": "hero.label_quality",
};

/** The API labels its signals in English; a label with a name in it ("Leaving Netflix") passes through. */
export function contributorLabel(label: string | undefined, t: (key: string) => string): string | undefined {
    const key = label && CONTRIBUTOR_LABELS[label];
    return key ? t(key) : label;
}

/** TMDB's genre name is the value the filters use; this is how it reads. */
export function genreLabel(genre: string, t: (key: string) => string): string {
    const key = `genre_names.${genre}`;
    const name = t(key);
    return name === key ? genre : name;
}

/** Every `x` that comes with an `x_es` becomes it when the app is in Spanish, at any depth. */
export function localizeFields<T>(data: T, language: string): T {
    if (language !== "es" || data === null || typeof data !== "object") return data;
    if (Array.isArray(data)) return data.map((d) => localizeFields(d, language)) as T;
    const row = data as Record<string, unknown>;
    return Object.fromEntries(
        Object.entries(row).map(([k, v]) => [k, row[`${k}_es`] || localizeFields(v, language)])
    ) as T;
}

/** Poster badge and detail line of a film about to open or to leave a service. */
export function releaseText(c: Contributor, t: (key: string) => string, language: string): { badge: string; note?: string } | undefined {
    if (c.type !== "upcoming" && c.type !== "leaving_soon") return undefined;
    const day = c.release_date
        ? new Date(c.release_date).toLocaleDateString(language === "es" ? "es" : "en-GB", { day: "numeric", month: "short", timeZone: "UTC" })
        : undefined;
    if (c.type === "leaving_soon") {
        const n = c.days_left ?? 0;
        const when = n === 0 ? t("release.leaves_today") : n === 1 ? t("release.leaves_tomorrow") : t("release.days_left").replace("{n}", String(n));
        return { badge: `${c.service} · ${n === 0 ? t("release.today") : `${n}D`}`, note: `${when} · ${day}` };
    }
    const region = c.region ?? "";
    if (day) return { badge: `${region} · ${day}`, note: c.original_out ? t("release.original_out") : undefined };
    if (c.original_out) return { badge: t("release.no_date").replace("{x}", region), note: t("release.unconfirmed").replace("{x}", region) };
    return { badge: t("release.soon") };
}
