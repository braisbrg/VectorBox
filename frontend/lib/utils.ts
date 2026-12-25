import type { Contributor } from "@/types/feed";
import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
    return twMerge(clsx(inputs));
}

/** The one way a film's length is written. 0 means "not known", so it writes nothing. */
export function fmtRuntime(m?: number | null): string | null {
    if (!m) return null;
    return [m >= 60 && `${Math.floor(m / 60)}h`, m % 60 > 0 && `${m % 60}m`].filter(Boolean).join(" ");
}

/** An outside rating always carries its base: a 4 beside an 8 reads as the same scale. */
export function fmtScore(value: number, base: 5 | 10 | 100, language: string): string {
    const digits = base === 100 ? 0 : 1;
    return `${value.toLocaleString(language, { minimumFractionDigits: digits, maximumFractionDigits: digits })}/${base}`;
}

/** How close two films are, on the one scale the reader sees: "88 %". */
export const fmtPct = (n: number, language: string) => (n / 100).toLocaleString(language, { style: "percent" });

/** "Joel Coen y Ethan Coen": a film by two people names both. */
export const joinNames = (names: string[], language: string) => new Intl.ListFormat(language).format(names);

export function agoLabel(ts: number, t: (key: string) => string): string {
    const m = Math.max(0, Math.round((Date.now() - ts) / 60000));
    if (m < 1) return t("hero.ago_now");
    if (m < 60) return t("hero.ago_m").replace("{n}", String(m));
    const h = Math.round(m / 60);
    return h < 24 ? t("hero.ago_h").replace("{n}", String(h)) : t("hero.ago_d").replace("{n}", String(Math.round(h / 24)));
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

let regionCodes: Map<string, string> | undefined;
// Names the browser's table of countries does not have, or not under that spelling.
const OTHER_CODES: Record<string, string> = {
    "United States": "US", USA: "US", "United Kingdom": "GB", UK: "GB", "Czech Republic": "CZ", Turkey: "TR", "Bosnia and Herzegovina": "BA",
};
const GONE = new Set(["West Germany", "East Germany", "Soviet Union", "Czechoslovakia", "Yugoslavia"]);
// Second names of a country: left out where the first one is in the list too.
const SAME_COUNTRY: Record<string, string> = { USA: "United States", UK: "United Kingdom", "West Germany": "Germany", "East Germany": "Germany" };

/** The catalogue keeps countries by their English name. */
function countryLabel(name: string, language: string, t: (key: string) => string): string {
    if (GONE.has(name)) return t(`country.${name.toLowerCase().replace(" ", "_")}`);
    if (!regionCodes) {
        regionCodes = new Map();
        const english = new Intl.DisplayNames("en", { type: "region", style: "short" });
        const letters = [..."ABCDEFGHIJKLMNOPQRSTUVWXYZ"];
        for (const a of letters) for (const b of letters) {
            const region = english.of(a + b);
            if (region && region !== a + b && !regionCodes.has(region)) regionCodes.set(region, a + b);
        }
    }
    const code = OTHER_CODES[name] ?? regionCodes.get(name);
    return code ? regionName(code, language) : name;
}

export function countriesLabel(names: string[], language: string, t: (key: string) => string): string {
    const shown = names.filter((n) => !names.includes(SAME_COUNTRY[n]));
    return shown.slice(0, 3).map((n) => countryLabel(n, language, t)).join(" · ") + (shown.length > 3 ? ` +${shown.length - 3}` : "");
}

/** "Estados Unidos", or "EE. UU." on a badge: how a country code reads. */
export const regionName = (code: string, language: string, style: "long" | "short" = "long") =>
    new Intl.DisplayNames(language, { type: "region", style }).of(code) ?? code;

/** Not out anywhere yet: it has no audience to score it, and nobody can have seen it. */
export const isUnreleased = (c?: Contributor | null) => c?.type === "upcoming" && !c.out_in;

/** Badge and sentence of a film about to open or to leave a service. `country` is the reader's own. */
export function releaseText(
    c: Contributor | null | undefined,
    t: (key: string) => string,
    language: string,
    country: string,
): { badge: string; note: string } | undefined {
    if (c?.type !== "upcoming" && c?.type !== "leaving_soon") return undefined;
    const date = c.release_date ? new Date(c.release_date) : null;
    const write = (o: Intl.DateTimeFormatOptions) => date?.toLocaleDateString(language === "es" ? "es" : "en-GB", { ...o, timeZone: "UTC" }) ?? "";
    const day = write({ day: "numeric", month: "long", ...(date?.getUTCFullYear() !== new Date().getUTCFullYear() && { year: "numeric" }) });
    const say = (key: string, vars: Record<string, string>) => t(key).replace(/\{(\w+)\}/g, (_, k: string) => vars[k] ?? "");

    if (c.type === "leaving_soon") {
        const n = c.days_left ?? 0;
        const vars = { x: (c.service ?? "").toLowerCase(), n: String(n), d: day };
        return {
            badge: say(n === 0 ? "release.badge_last_day" : n === 1 ? "release.badge_one_day" : "release.badge_days", vars),
            note: say(n === 0 ? "release.leaves_today" : n === 1 ? "release.leaves_tomorrow" : "release.leaves_in", vars),
        };
    }

    const region = c.region ?? country;
    const out = c.out_in ? say("release.already_out", { x: regionName(c.out_in, language) }) : "";
    const noDateHere = say("release.no_date", { x: regionName(country, language) });
    if (!date) return out ? { badge: t("release.badge_no_date"), note: `${out} ${noDateHere}` } : { badge: t("release.soon"), note: t("release.undated") };
    // "25 Dec" next to a film a year away would read as this one.
    const far = date.getTime() - Date.now() > 300 * 24 * 60 * 60 * 1000;
    const short = write(far ? { month: "short", year: "numeric" } : { day: "numeric", month: "short" });
    const on = say("release.on", { d: day, x: regionName(region, language) });
    const abroad = region !== country;
    return {
        badge: abroad ? `${regionName(region, language, "short")} ${short}` : say("release.badge_on", { d: short }),
        note: [on, out, abroad && noDateHere].filter(Boolean).join(" "),
    };
}
