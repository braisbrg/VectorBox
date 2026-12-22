"use client";

import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAuth } from "@clerk/nextjs";
import Link from "next/link";
import Image from "next/image";
import { Check, Loader2 } from "lucide-react";
import { dominantReason } from "@/components/why-breakdown";
import { useLanguage, useLocalFields } from "@/components/language-provider";
import { getWhy, setWatchlist, getTMDBImageUrl, getLetterboxdUrl, type FeedItem } from "@/lib/api";
import type { Contributor } from "@/types/feed";
import { cn, contributorLabel, fmtRuntime, localizedOverview, localizedTitle, roundedQ } from "@/lib/utils";

type Translate = (key: string) => string;

function contributorReason(c: Contributor | undefined, t: Translate): string | undefined {
    if (!c) return undefined;
    if (c.seed_title) return t("hero.reason_seed").replace("{x}", c.seed_title);
    if (c.director) return t("hero.reason_director").replace("{x}", c.director);
    if (c.actor) return t("hero.reason_actor").replace("{x}", c.actor);
    if (c.cluster_name) return t("hero.reason_cluster").replace("{x}", c.cluster_name);
    return contributorLabel(c.label, t);
}

function HeroLeg({ label, value, valueCls }: { label: string; value: string; valueCls?: string }) {
    return (
        <div className="flex flex-col gap-0.5">
            <span className="font-display text-[10px] uppercase tracking-[0.18em] text-fg-3">{label}</span>
            <span className={cn("font-semibold text-fg", valueCls)}>{value}</span>
        </div>
    );
}

export function FeedHero({ item, onSkip }: { item: FeedItem; onSkip: () => void }) {
    const { language, t } = useLanguage();
    const { isSignedIn } = useAuth();
    const [onWatchlist, setOnWatchlist] = useState(false);
    const [saving, setSaving] = useState(false);
    const [saveFailed, setSaveFailed] = useState(false);

    useEffect(() => {
        setOnWatchlist(false);
        setSaveFailed(false);
    }, [item.id]);

    const q = roundedQ(item.vectorbox_score);
    const fallbackReason = contributorReason(item.contributors?.[0], t);
    const displayTitle = localizedTitle(item, language);
    const displayOverview = localizedOverview(item, language);
    const rt = fmtRuntime(item.runtime, false);

    const localFields = useLocalFields();
    const { data: why } = useQuery({
        queryKey: ["why", item.id],
        queryFn: () => getWhy(item.id),
        select: localFields,
        staleTime: 10 * 60 * 1000,
        retry: 1,
        enabled: Boolean(isSignedIn),
    });

    const toggleWatchlist = async () => {
        if (saving) return;
        setSaving(true);
        setSaveFailed(false);
        try {
            await setWatchlist(item.id, !onWatchlist);
            setOnWatchlist((v) => !v);
        } catch (e) {
            console.error("watchlist toggle failed", e);
            setSaveFailed(true);
        } finally {
            setSaving(false);
        }
    };

    const actionCls =
        "flex w-full items-center gap-2.5 border border-border-2 px-3.5 py-2.5 text-left font-display text-[11px] font-bold uppercase tracking-[0.1em] text-fg transition-colors hover:border-primary hover:text-primary disabled:opacity-50";

    const metaParts = [
        item.year ? String(item.year) : null,
        rt,
        item.letterboxd_rating != null ? `★ ${item.letterboxd_rating.toFixed(1)}` : null,
        item.streaming_providers?.length ? item.streaming_providers.slice(0, 2).join(" · ").toLowerCase() : null,
    ].filter((x): x is string => Boolean(x));

    return (
        <div
            className="relative grid grid-cols-[220px_1fr_auto] gap-6 overflow-hidden border border-border-2 p-5"
            style={{ background: "linear-gradient(135deg, var(--hero-from) 0%, var(--bg-deep) 110%)" }}
        >
            <span aria-hidden className="absolute inset-y-0 left-0 w-[3px] bg-primary" />
            {(item.backdrop_url || item.poster_url) && (
                <div
                    aria-hidden
                    className={cn("pointer-events-none absolute inset-0", item.backdrop_url ? "opacity-[0.22]" : "opacity-[0.08]")}
                    style={{
                        backgroundImage: `url(${getTMDBImageUrl(item.backdrop_url || item.poster_url!, "w780")})`,
                        backgroundSize: "cover",
                        backgroundPosition: "center 25%",
                        maskImage: "linear-gradient(90deg, transparent 5%, black 45%)",
                    }}
                />
            )}

            <Link
                href={getLetterboxdUrl(item.id)}
                target="_blank"
                rel="noopener noreferrer"
                className="poster-art relative aspect-[2/3] min-h-[280px] overflow-hidden border border-border-2"
            >
                {item.poster_url && (
                    <Image src={getTMDBImageUrl(item.poster_url)} alt={item.title} fill className="object-cover" sizes="220px" priority />
                )}
                {q !== null && (
                    <span className="absolute right-0 top-0 bg-primary px-2.5 py-[5px] font-display text-sm font-bold tracking-[0.04em] text-primary-ink">
                        Q{q}
                    </span>
                )}
            </Link>

            <div className="relative flex min-w-0 flex-col gap-2.5 py-1.5">
                <div className="flex items-center gap-2 font-display text-[11px] uppercase tracking-[0.2em] text-primary">
                    {why?.rank != null && <span className="bg-primary px-1.5 py-0.5 font-bold text-primary-ink">#{why.rank}</span>}
                    {t("hero.tonight")}
                </div>

                <h2 className="font-display text-5xl uppercase leading-[0.95] tracking-[-0.02em] text-fg">{displayTitle}</h2>

                {metaParts.length > 0 && (
                    <div className="flex flex-wrap items-baseline gap-2 font-mono text-[13px] text-fg-2">
                        {metaParts.map((part, idx) => (
                            <span key={idx} className="inline-flex items-baseline gap-2">
                                {idx > 0 && <span className="text-fg-3">·</span>}
                                <span>{part}</span>
                            </span>
                        ))}
                    </div>
                )}

                {displayOverview && (
                    <p className="line-clamp-3 max-w-[520px] font-mono text-xs leading-relaxed text-fg-2">{displayOverview}</p>
                )}

                {(why || fallbackReason) && (
                    <div className="mt-1.5 max-w-[520px] border border-border-2 bg-black/40 px-3 py-2.5 font-mono text-xs leading-[1.55] text-fg-2">
                        <b className="font-semibold text-primary">{t("hero.why_this")}</b>{" "}
                        {why ? dominantReason(why, t) : fallbackReason}
                        {why?.cluster ? <> {t("hero.cluster")} {why.cluster.name.toLowerCase()}.</> : null}
                    </div>
                )}

                <div className="mt-auto flex gap-4 pt-2 font-mono text-[11px]">
                    {why && (
                        <>
                            <HeroLeg label="vibe" value={why.trident.vibe.toFixed(2)} valueCls="text-primary" />
                            <HeroLeg label="auteur" value={why.trident.auteur.toFixed(2)} valueCls="text-accent-purple" />
                            <HeroLeg label="crowd" value={why.trident.crowd.toFixed(2)} />
                            {why.neighbors?.[0] && <HeroLeg label="d" value={why.neighbors[0].dist.toFixed(2)} />}
                        </>
                    )}
                </div>
            </div>

            <div className="relative flex min-w-[170px] flex-col justify-end gap-2">
                {isSignedIn ? (
                    <>
                        <button
                            onClick={toggleWatchlist}
                            disabled={saving}
                            className={cn(
                                actionCls,
                                !onWatchlist && "border-primary bg-primary text-primary-ink hover:bg-transparent hover:text-primary",
                            )}
                        >
                            {saving ? <Loader2 className="size-3.5 animate-spin" /> : onWatchlist ? <Check className="size-3.5" /> : null}
                            {onWatchlist ? t("hero.on_watchlist") : t("hero.add_watchlist")}
                        </button>
                        {saveFailed && <p role="alert" className="max-w-[200px] font-mono text-[11px] text-danger">{t("ui.action_failed")}</p>}
                        <Link href={`/why/${item.id}`} className={actionCls}>
                            {t("hero.why_link")}
                        </Link>
                        <Link href={`/movie/${item.id}`} className={actionCls}>
                            {t("hero.full_page")}
                        </Link>
                    </>
                ) : (
                    <Link
                        href="/register"
                        className={cn(actionCls, "border-primary bg-primary text-primary-ink hover:bg-transparent hover:text-primary")}
                    >
                        {t("explore.save_profile")}
                    </Link>
                )}
                <Link href={getLetterboxdUrl(item.id)} target="_blank" rel="noopener noreferrer" className={actionCls}>
                    letterboxd ↗
                </Link>
                <button onClick={onSkip} title={t("hero.not_tonight_tip")} className={cn(actionCls, "text-fg-3")}>
                    {t("hero.not_tonight")}
                </button>
            </div>
        </div>
    );
}
