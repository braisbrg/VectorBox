"use client";

// Why-this primitives — ports of handoff_items/screens-v3/why-this.jsx. The film
// page takes the anchor list and the link to the breakdown; /why/[id] composes
// the rest.

import Image from "next/image";
import Link from "next/link";
import { getTMDBImageUrl, WhyBreakdown, WhyNeighbor, WhyAnchor } from "@/lib/api";
import { useLanguage } from "@/components/language-provider";
import { useShell } from "@/components/shell/shell-context";
import { cn } from "@/lib/utils";

// ============= TRIDENT CONTRIBUTION VIZ =============
export function TridentBar({ trident }: { trident: WhyBreakdown["trident"] }) {
    return (
        <div className="flex h-4 gap-px border border-border-2 bg-bg-3">
            {trident.vibe + trident.auteur + trident.crowd > 0 && (
                <>
                    <div style={{ flex: trident.vibe }} className="bg-primary" />
                    <div style={{ flex: trident.auteur }} className="bg-accent-purple" />
                    <div style={{ flex: trident.crowd }} className="bg-fg-2" />
                </>
            )}
        </div>
    );
}

// ============= POSTER MICRO =============
function PMicro({ posterUrl, title, w = 46 }: { posterUrl?: string | null; title?: string; w?: number }) {
    return (
        <div
            className="poster-art relative shrink-0 overflow-hidden border border-border-2"
            style={{ width: w, height: w * 1.5 }}
            title={title}
        >
            {posterUrl && (
                <Image src={getTMDBImageUrl(posterUrl, "w154")} alt="" fill sizes={`${w}px`} className="object-cover" />
            )}
        </div>
    );
}

type Translate = (key: string) => string;

/** Both sentences come from the numbers: the API's own `note` and `reason` are English. */
export const auteurNote = (films: number, t: Translate) =>
    t(films === 1 ? "why2.auteur_film" : "why2.auteur_films").replace("{n}", String(films));

function anchorReason(a: WhyAnchor, language: string, t: Translate): string {
    if ((a.watch_count ?? 0) > 1) return t("why2.seen_times").replace("{n}", String(a.watch_count));
    if (a.rating == null) return t("why2.liked");
    const month = a.watched_date
        ? ` · ${new Date(a.watched_date).toLocaleDateString(language, { month: "short", year: "numeric", timeZone: "UTC" })}`
        : "";
    return t("why2.rated").replace("{n}", a.rating.toLocaleString(language)) + month;
}

// ============= ANCHOR LIST (D2/D3) =============
export function AnchorList({ anchors, posterW = 28 }: { anchors: WhyAnchor[]; posterW?: number }) {
    const { t, language } = useLanguage();
    const { look } = useShell();
    if (!anchors.length) return <div className="font-mono text-[11px] text-fg-3">{t("why2.no_anchors")}</div>;
    return (
        <div className="flex flex-col">
            {anchors.map((a, i) => (
                <button
                    key={a.tmdb_id}
                    type="button"
                    aria-haspopup="dialog"
                    onClick={() => look({ tmdb_id: a.tmdb_id, title: a.title, year: a.year, poster_url: a.poster_url })}
                    className={cn(
                        "group flex w-full items-center gap-2.5 py-2 text-left transition-colors hover:bg-bg-3",
                        i > 0 && "border-t border-dashed border-border-2"
                    )}
                >
                    <PMicro posterUrl={a.poster_url} title={a.title} w={posterW} />
                    <div className="min-w-0 flex-1">
                        <div className="truncate font-mono text-[11px] text-fg transition-colors group-hover:text-primary">
                            {a.title} {!!a.year && <span className="text-fg-3">· {a.year}</span>}
                        </div>
                        <div className="mt-px font-mono text-[11px] text-fg-3">{anchorReason(a, language, t)}</div>
                    </div>
                </button>
            ))}
        </div>
    );
}

// ============= NEIGHBOR LIST (D3, with distance bars) =============
export function NeighborList({ neighbors }: { neighbors: WhyNeighbor[] }) {
    const { t } = useLanguage();
    const { look } = useShell();
    if (!neighbors.length) return <div className="font-mono text-[11px] text-fg-3">{t("why2.no_neighbors")}</div>;
    return (
        <div className="flex flex-col">
            {neighbors.map((n, i) => (
                <button
                    key={n.tmdb_id}
                    type="button"
                    aria-haspopup="dialog"
                    onClick={() => look({ tmdb_id: n.tmdb_id, title: n.title, year: n.year, poster_url: n.poster_url })}
                    className={cn("group flex w-full items-center gap-3 py-2 text-left transition-colors hover:bg-bg-2", i > 0 && "border-t border-dashed border-border-2")}
                >
                    <div className="w-[18px] font-display text-[11px] text-fg-3">{String(i + 1).padStart(2, "0")}</div>
                    <PMicro posterUrl={n.poster_url} title={n.title} w={32} />
                    <div className="min-w-0 flex-1">
                        <div className="truncate font-mono text-xs text-fg transition-colors group-hover:text-primary">{n.title}</div>
                        <div className="font-mono text-[11px] text-fg-3">{n.year}</div>
                    </div>
                    <div className="w-20">
                        <div className="relative h-1 border border-border-2 bg-bg-3">
                            <div className="absolute inset-y-0 left-0 bg-primary" style={{ width: `${Math.max(0, 1 - n.dist) * 100}%` }} />
                        </div>
                        <div className="mt-0.5 text-right font-display text-[10px] text-fg-2">d {n.dist.toFixed(2)}</div>
                    </div>
                </button>
            ))}
        </div>
    );
}

// ============= CLUSTER CARD (D3) =============
export function ClusterCard({ cluster }: { cluster: WhyBreakdown["cluster"] }) {
    const { t, language } = useLanguage();
    if (!cluster) return null;
    return (
        <div className="border border-primary bg-bg-2 p-3.5">
            <div className="font-display text-[10px] uppercase tracking-[0.2em] text-primary">{t("why.cluster_pill")} #{cluster.id}</div>
            <div className="mt-1.5 font-display text-lg tracking-[-0.01em] text-fg">{cluster.name}</div>
            <div className="mt-3 grid grid-cols-2 gap-3">
                <div>
                    <div className="font-display text-2xl text-primary">{cluster.movie_count}</div>
                    <div className="font-mono text-[10px] uppercase tracking-[0.1em] text-fg-3">{t("why2.library_films")}</div>
                </div>
                {cluster.avg_rating != null && (
                    <div>
                        <div className="font-display text-2xl text-fg">
                            {cluster.avg_rating.toLocaleString(language, { minimumFractionDigits: 1, maximumFractionDigits: 1 })}
                        </div>
                        <div className="font-mono text-[10px] uppercase tracking-[0.1em] text-fg-3">{t("why2.avg")} ★</div>
                    </div>
                )}
            </div>
        </div>
    );
}

/** "see full breakdown →" under the film page's why panel. */
export function BreakdownCta({ tmdbId }: { tmdbId: number }) {
    const { t } = useLanguage();
    return (
        <Link
            href={`/why/${tmdbId}`}
            className="block w-full border border-border-2 bg-transparent px-2 py-1.5 text-center font-mono text-[11px] uppercase tracking-[0.1em] text-fg-2 transition-colors hover:border-primary hover:text-primary"
        >
            {t("why.full_breakdown")}
        </Link>
    );
}
