"use client";

// How a film's facts are written, once: every card, panel and page takes them from here.

import Link from "next/link";
import { useLanguage } from "@/components/language-provider";
import type { PersonRole } from "@/lib/api";
import { cn, fmtScore, roundedQ } from "@/lib/utils";

/** "Joel Coen y Ethan Coen", each name leading to its page. That page asks for an account: a visitor gets plain names. */
export function People({ role, names, linked, onNavigate }: { role: PersonRole; names: string[]; linked: boolean; onNavigate?: () => void }) {
    const { language } = useLanguage();
    return new Intl.ListFormat(language).formatToParts(names).map((part, i) =>
        part.type === "element" && linked ? (
            <Link key={i} href={`/${role}/${encodeURIComponent(part.value)}`} onClick={onNavigate} className="text-fg underline decoration-border-2 underline-offset-4 transition-colors hover:text-primary hover:decoration-primary">
                {part.value}
            </Link>
        ) : (
            part.value
        ),
    );
}

/** Our own quality score on a poster. Yellow is kept for the best (90 and up). */
export function QBadge({ score, inline }: { score?: number | null; /** In a list, off the poster. */ inline?: boolean }) {
    const q = roundedQ(score);
    if (q === null) return null;
    return (
        <span
            className={cn(
                "px-[7px] py-[3px] font-display text-[11px] font-bold leading-none tracking-[0.04em]",
                inline ? "border" : "absolute right-0 top-0 z-10 border-b border-l",
                q >= 90 ? "border-primary bg-primary text-primary-ink" : "border-border-2 bg-black/80 text-fg",
            )}
        >
            Q{q}
        </span>
    );
}

interface Scores {
    q?: number | null;
    letterboxd?: number | null;
    imdb?: number | null;
    metacritic?: number | null;
}

/** The four scores, each with its base: one row, or two by two in a narrow column. A missing one leaves no gap. */
export function Ratings({ q, letterboxd, imdb, metacritic, className }: Scores & { className?: string }) {
    const { t, language } = useLanguage();
    const cells = [
        { name: t("film.q"), value: roundedQ(q), base: 100 as const },
        { name: "Letterboxd", value: letterboxd, base: 5 as const },
        { name: "IMDb", value: imdb, base: 10 as const },
        { name: "Metacritic", value: metacritic, base: 100 as const },
    ].filter((c) => c.value);
    if (cells.length === 0) return null;
    return (
        <dl className={cn("flex flex-wrap gap-px border border-border-2 bg-border-2", className)}>
            {cells.map((c) => {
                const [score, base] = fmtScore(c.value!, c.base, language).split("/");
                return (
                    <div key={c.name} className="flex min-w-0 flex-1 basis-[80px] flex-col-reverse justify-end bg-bg-3 px-1 py-2 text-center">
                        <dt className="mt-1 truncate text-[10px] text-fg-3">{c.name}</dt>
                        <dd className="font-display text-base leading-none text-fg">
                            {score}
                            <span className="text-[11px] text-fg-3">/{base}</span>
                        </dd>
                    </div>
                );
            })}
        </dl>
    );
}

/** Where it streams. JustWatch asks to be credited wherever its data shows. */
export function Providers({ names, max = 4, className }: { names?: string[] | null; max?: number; className?: string }) {
    const { t } = useLanguage();
    if (!names?.length) return null;
    return (
        <div className={cn("flex flex-wrap items-center gap-1.5 font-mono text-[11px]", className)}>
            {names.slice(0, max).map((name) => (
                <span key={name} className="border border-primary bg-bg px-1.5 py-0.5 lowercase text-primary">{name}</span>
            ))}
            {names.length > max && <span className="text-fg-3">+{names.length - max}</span>}
            <span className="text-fg-3">{t("film.justwatch")}</span>
        </div>
    );
}

/** A translated sentence whose `{x}` facts stand out from the words around them. */
export interface Line {
    key: string;
    vars?: Record<string, string>;
}

export function Sentence({ line }: { line: Line }) {
    const { t } = useLanguage();
    return (
        <>
            {t(line.key).split(/(\{\w+\})/).map((part, i) => {
                const name = /^\{(\w+)\}$/.exec(part)?.[1];
                return name ? <b key={i} className="font-semibold text-fg">{line.vars?.[name]}</b> : part;
            })}
        </>
    );
}
