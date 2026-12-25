// What the server needs to paint a page before the browser asks for anything. Server components only.

import { cache } from "react";
import type { Metadata } from "next";
import { cookies, headers } from "next/headers";
import type { MovieDetail, ShowcaseResponse, ShowcaseSlug } from "@/lib/api";
import { isLanguage, type Language } from "@/lib/i18n";

// NEXT_PUBLIC_API_URL is the browser's address of the backend: from inside the container it leads nowhere.
const BACKEND = (process.env.BACKEND_URL || "http://backend:8000").trim().replace(/\/api\/:path\*\/?$/, "").replace(/\/+$/, "");

/** Null on any failure: the browser asks again and it is there that errors are told. */
async function ask<T>(path: string, init: RequestInit): Promise<T | null> {
    try {
        const res = await fetch(BACKEND + path, { signal: AbortSignal.timeout(2000), ...init });
        return res.ok ? await res.json() : null;
    } catch {
        return null;
    }
}

export async function requestLanguage(): Promise<Language> {
    const locale = (await cookies()).get("NEXT_LOCALE")?.value;
    return isLanguage(locale) ? locale : "en";
}

/** Whether the visitor seems to have a session, until Clerk loads in the browser and says so. */
export async function looksSignedIn(): Promise<boolean> {
    const jar = await cookies();
    return Boolean(jar.get("__session")?.value) || (jar.get("__client_uat")?.value ?? "0") !== "0";
}

export const readShowcase = (slug: ShowcaseSlug, lang: Language) =>
    ask<ShowcaseResponse>(`/api/search/showcase?slug=${slug}&lang=${lang}`, { next: { revalidate: 3600 } });

/** Once per request, though the page and its metadata both ask. */
export const readMovie = cache(async (id: string) => {
    if (!/^\d+$/.test(id)) return null;
    const asked = await headers();
    // The backend limits by visitor. Without these every visit would count as this server's.
    const visitor = ["x-forwarded-for", "cf-connecting-ip"].flatMap((name) => (asked.has(name) ? [[name, asked.get(name)!]] : []));
    return ask<MovieDetail>(`/api/movies/${id}`, { headers: visitor as [string, string][] });
});

/** Title of the tab, and what a chat shows when the link is shared. */
export function preview(title: string, description?: string, image?: string): Metadata {
    const shared = { title, description, images: image };
    return { title, description, openGraph: { siteName: "VectorBox", ...shared }, twitter: { card: "summary_large_image", ...shared } };
}
