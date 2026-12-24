"use client";

import { useAuth } from "@clerk/nextjs";
import Link from "next/link";
import Image from "next/image";
import { Check } from "lucide-react";
import { useLanguage } from "@/components/language-provider";
import { Providers, QBadge } from "@/components/film-parts";
import { FilmReason } from "@/components/film-reason";
import { useWatchlist } from "@/hooks/useWatchlist";
import { getTMDBImageUrl, type FeedItem } from "@/lib/api";
import { cn, fmtRuntime, genreLabel, joinNames, localizedOverview, localizedTitle } from "@/lib/utils";

const ACTION =
    "flex w-full items-center justify-center gap-2 border border-border-2 px-3.5 py-2 font-display text-[11px] font-bold uppercase tracking-[0.08em] text-fg transition-colors hover:border-primary hover:text-primary disabled:opacity-50";
const MAIN_ACTION = "border-primary bg-primary text-primary-ink hover:bg-transparent hover:text-primary";

export function FeedHero({
    item,
    sectionId,
    onSkip,
    onInspect,
}: {
    item: FeedItem;
    sectionId?: string;
    onSkip: () => void;
    onInspect?: () => void;
}) {
    const { language, t } = useLanguage();
    const { isLoaded } = useAuth();
    const { canSave, ready, saved, toggle, failedId } = useWatchlist();
    const onList = saved.has(item.id);

    const title = localizedTitle(item, language);
    const overview = localizedOverview(item, language);
    const meta = [
        item.year,
        fmtRuntime(item.runtime),
        item.genres?.slice(0, 2).map((g) => genreLabel(g, t)).join(", "),
        item.directors?.length ? t("film.by").replace("{x}", joinNames(item.directors, language)) : null,
    ].filter(Boolean);

    return (
        <div
            className="relative grid grid-cols-[116px_1fr] gap-5 wide:grid-cols-[116px_1fr_auto] overflow-hidden border border-border-2 p-3"
            style={{ background: "linear-gradient(135deg, var(--hero-from) 0%, var(--bg-deep) 110%)" }}
        >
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

            <button
                type="button"
                onClick={onInspect}
                aria-label={`${t("hero.details")}: ${title}`}
                className="poster-art relative aspect-[2/3] w-full self-start overflow-hidden border border-border-2 transition-colors hover:border-primary"
            >
                {item.poster_url && (
                    <Image src={getTMDBImageUrl(item.poster_url)} alt="" fill className="object-cover" sizes="116px" priority />
                )}
                <QBadge score={item.vectorbox_score} />
            </button>

            <div className="relative flex min-w-0 flex-col justify-center gap-1.5 font-mono text-xs leading-relaxed text-fg-2">
                <p className="font-display text-[11px] uppercase leading-none tracking-[0.2em] text-primary">{t("hero.tonight")}</p>
                <h2 className="line-clamp-3 break-words font-display text-3xl uppercase leading-[1.15] tracking-[-0.02em] text-fg">{title}</h2>
                {meta.length > 0 && <p className="line-clamp-2">{meta.join(" · ")}</p>}
                <p className="line-clamp-2 max-w-[75ch] text-fg">
                    <FilmReason tmdbId={item.id} contributors={item.contributors} sectionId={sectionId} />
                </p>
                {overview && <p className="line-clamp-2 max-w-[75ch]">{overview}</p>}
                {/* Over the backdrop the dimmer grey is hard to read. */}
                <Providers names={item.streaming_providers} max={3} className="[&>.text-fg-3]:text-fg-2" />
            </div>

            <div className="relative col-span-full grid grid-cols-3 gap-2 wide:col-span-1 wide:w-[215px] wide:grid-cols-1 wide:content-center">
                {canSave || !isLoaded ? (
                    <button onClick={() => void toggle(item.id)} disabled={!ready} className={cn(ACTION, onList ? "border-primary text-primary" : MAIN_ACTION)}>
                        {onList && <Check className="size-3.5" />}
                        {t(onList ? "film.saved" : "film.save")}
                    </button>
                ) : (
                    <Link href="/register" className={cn(ACTION, MAIN_ACTION)}>
                        {t("film.sign_up")}
                    </Link>
                )}
                {failedId === item.id && <p role="alert" className="col-span-full font-mono text-[11px] text-danger">{t("ui.action_failed")}</p>}
                <button onClick={onInspect} className={ACTION}>{t("hero.details")}</button>
                <button onClick={onSkip} title={t("hero.another_tip")} className={cn(ACTION, "text-fg-2")}>{t("hero.another")}</button>
            </div>
        </div>
    );
}
