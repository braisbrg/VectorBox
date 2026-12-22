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
