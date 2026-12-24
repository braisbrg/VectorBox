"use client";

// Pre-login landing: live showcase + /try search + /try/mlt handoff without personal data.

import { useCallback, useEffect, useRef, useState } from "react";
import dynamic from "next/dynamic";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useUser } from "@clerk/nextjs";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { getShowcase, searchTry, TRY_MAX_QUERY, type ShowcaseFilm, type ShowcaseSlug } from "@/lib/api";
import { MovieCard } from "@/components/ui/movie-card";
import { searchToQuickLook } from "@/components/magic-box-results";
import type { QuickLookFilm } from "@/components/quick-look";
import { Wordmark } from "@/components/ui/wordmark";
import { LanguageToggle } from "@/components/language-toggle";
import { useLanguage } from "@/components/language-provider";
import { cn } from "@/lib/utils";

const QuickLook = dynamic(() => import("@/components/quick-look").then((mod) => mod.QuickLook), { ssr: false });

// Each chip is a slug the backend already knows; a visitor cannot type one in.
// That closed set is the whole security model of the showcase endpoint.
const CHIPS: { slug: ShowcaseSlug; key: string }[] = [
    { slug: "grief", key: "land.ph_phrase" },
    { slug: "heist70", key: "land.chip_heist" },
    { slug: "loneliness", key: "land.chip_loneliness" },
];

export function Landing() {
    const router = useRouter();
    const { t, language } = useLanguage();
    const { isLoaded, isSignedIn } = useUser();

    const [slug, setSlug] = useState<ShowcaseSlug>("grief");
    const [mode, setMode] = useState<"phrase" | "title">("phrase");
    const [query, setQuery] = useState("");
    // Null until the visitor submits their own query; clearing restores the showcase.
    const [own, setOwn] = useState<{ films: ShowcaseFilm[]; lowConf: boolean; degraded: boolean } | null>(null);
    const railRef = useRef<HTMLDivElement>(null);
    const [edges, setEdges] = useState({ left: false, right: false });
    // Undefined until a film is first opened, so QuickLook is not downloaded before that.
    const [look, setLook] = useState<QuickLookFilm | null>();
    const closeLook = useCallback(() => setLook(null), []);

    useEffect(() => {
        if (isLoaded && isSignedIn) router.replace("/feed");
    }, [isLoaded, isSignedIn, router]);

    const { data, isLoading, isError } = useQuery({
        queryKey: ["showcase", slug, language],
        queryFn: () => getShowcase(slug, language),
        staleTime: 60 * 60 * 1000, // upstream caches the answer for a week
        retry: false,              // a 503 means "not warmed"; retrying will not help
        enabled: mode === "phrase",
    });

    const search = useMutation({
        mutationFn: (q: string) => searchTry(q),
        onSuccess: (d) =>
            setOwn({
                films: d.results ?? [],
                lowConf: Boolean(d.low_confidence),
                degraded: Boolean(d.degraded),
            }),
    });

    const onSubmit = (e: React.FormEvent) => {
        e.preventDefault();
        const q = query.trim();
        if (!q) return;
        // Title mode is a handoff, but it takes the words with it now.
        if (mode === "title") {
            router.push(`/try/mlt?q=${encodeURIComponent(q)}`);
            return;
        }
        search.mutate(q);
    };

    const clearOwn = () => {
        setOwn(null);
        setQuery("");
        search.reset();
    };

    // Rail edges drive the arrows. Same split as movie-carousel.tsx: arrows on
    // pointer devices, drag on phones.
    const syncEdges = () => {
        const el = railRef.current;
        if (!el) return;
        const max = el.scrollWidth - el.clientWidth;
        setEdges({ left: el.scrollLeft > 2, right: el.scrollLeft < max - 2 });
    };
    useEffect(syncEdges, [data, own, mode]);

    const scrollRail = (dir: -1 | 1) => {
        const el = railRef.current;
        if (el) el.scrollBy({ left: (dir * el.clientWidth) / 2, behavior: "smooth" });
    };

    // Only redirect/spin when a signed-in session appears client-side; middleware handles SSR.
    if (isLoaded && isSignedIn) {
        return (
            <main className="flex min-h-dvh items-center justify-center bg-bg">
                <Loader2 className="size-8 animate-spin text-primary" />
            </main>
        );
    }

    const phrase = mode === "phrase";
    const films = own ? own.films : (data?.results ?? []);
    const busy = search.isPending || (!own && isLoading);
    const rateLimited = (search.error as { response?: { status?: number } } | null)?.response?.status === 429;
    const failed = search.isError || (!own && isError);

    return (
        <main className="relative flex min-h-dvh flex-col bg-bg text-fg">
            <header className="flex h-12 shrink-0 items-center justify-between border-b border-border-2 px-5">
                <Link href="/" className="font-display text-base uppercase tracking-tight">
                    <Wordmark />
                </Link>
                <nav className="flex items-center gap-3 font-display text-[11px] uppercase tracking-[0.1em] text-fg-3">
                    {/* "How it works" pointed at /try/mlt — a second demo, not an
                        explanation. Removed until there is a page to explain on. */}
                    <LanguageToggle />
                    <Link
                        href="/login"
                        className="whitespace-nowrap border border-border-2 px-3 py-2 text-fg transition-colors hover:border-primary hover:text-primary"
                    >
                        {/* "INICIAR SESIÓN" broke onto two lines at 375 */}
                        <span className="sm:hidden">{t("land.signin_short")}</span>
                        <span className="hidden sm:inline">{t("land.signin")}</span>
                    </Link>
                </nav>
            </header>

            {/* ── the one gesture ─────────────────────────────────────────── */}
            <section className="flex flex-1 flex-col items-center justify-center px-4 py-10 text-center sm:px-6">
                <p className="font-display text-[10px] uppercase tracking-[0.22em] text-fg-3">
                    {t("land.eyebrow")}
                </p>
                <h1 className="mt-5 max-w-[19ch] text-balance font-display text-[clamp(20px,3.1vw,36px)] font-bold uppercase leading-[1.1] tracking-[-0.045em]">
                    {t("land.h1a")}{" "}
                    <mark className="bg-primary px-[7px] text-primary-ink">{t("land.h1b")}</mark>
                </h1>

                <div className="mt-7 w-full max-w-[680px] text-left">
                    <form
                        onSubmit={onSubmit}
                        className="group flex items-center gap-2.5 border-b border-border-2 px-0.5 pb-3 pt-2.5 transition-colors focus-within:border-primary focus-within:bg-bg-2/40 hover:border-fg"
                    >
                        <span aria-hidden className="font-display text-[15px] text-primary">
                            {phrase ? "◐" : "⌕"}
                        </span>
                        <input
                            value={query}
                            onChange={(e) => setQuery(e.target.value)}
                            maxLength={TRY_MAX_QUERY}
                            aria-label={phrase ? t("land.ph_phrase") : t("land.ph_title")}
                            placeholder={phrase ? t("land.ph_phrase") : t("land.ph_title")}
                            className="min-w-0 flex-1 bg-transparent font-mono text-[17px] text-fg outline-none placeholder:text-fg-3"
                        />
                        {own && (
                            <button
                                type="button"
                                onClick={clearOwn}
                                className="shrink-0 font-mono text-[11px] text-fg-3 transition-colors hover:text-primary"
                            >
                                {t("land.clear")}
                            </button>
                        )}
                        <button
                            type="submit"
                            disabled={!query.trim() || search.isPending}
                            aria-label={t("land.go")}
                            className="grid size-7 shrink-0 place-items-center border border-border-2 font-display text-[13px] text-fg-2 transition-colors hover:border-primary hover:bg-primary hover:text-primary-ink disabled:opacity-30 disabled:hover:border-border-2 disabled:hover:bg-transparent disabled:hover:text-fg-2"
                        >
                            {search.isPending ? "·" : "→"}
                        </button>
                    </form>

                    <div className="mt-3 flex flex-wrap items-center justify-center gap-1.5">
                        <button
                            onClick={() => setMode("phrase")}
                            aria-pressed={phrase}
                            className={cn(
                                "border px-2.5 py-1 font-display text-[11px] uppercase tracking-[0.05em] transition-colors",
                                phrase ? "border-primary text-primary" : "border-border-2 text-fg-2 hover:text-fg"
                            )}
                        >
                            ◐ {t("land.mode_phrase")}
                        </button>
                        <button
                            onClick={() => setMode("title")}
                            aria-pressed={!phrase}
                            className={cn(
                                "border px-2.5 py-1 font-display text-[11px] uppercase tracking-[0.05em] transition-colors",
                                !phrase ? "border-primary text-primary" : "border-border-2 text-fg-2 hover:text-fg"
                            )}
                        >
                            ⌕ {t("land.mode_title")}
                        </button>
                        <span className="ml-1 max-w-full font-mono text-[11px] text-fg-3">
                            {phrase ? t("land.hint_phrase") : t("land.hint_title")}
                        </span>
                    </div>

                    {phrase && (
                        <div className="mt-3 flex flex-wrap justify-center gap-1.5">
                            {CHIPS.map((c) => (
                                <button
                                    key={c.slug}
                                    // Fills the field so the chip reads as an example
                                    // of what to type, and shows the CACHED answer —
                                    // the closed input set that keeps this page off
                                    // Groq for the path most visitors take.
                                    onClick={() => {
                                        setSlug(c.slug);
                                        setQuery(t(c.key));
                                        setOwn(null);
                                        search.reset();
                                    }}
                                    aria-pressed={!own && slug === c.slug}
                                    className={cn(
                                        "max-w-full truncate border px-2.5 py-1 font-mono text-[11px] transition-colors",
                                        !own && slug === c.slug
                                            ? "border-primary text-primary"
                                            : "border-border-2 text-fg-3 hover:border-fg-3 hover:text-fg-2"
                                    )}
                                >
                                    {t(c.key)}
                                </button>
                            ))}
                        </div>
                    )}
                </div>
            </section>

            {/* ── what the engine actually answered ───────────────────────── */}
            {phrase && (
                <section className="shrink-0 border-t border-border-2 bg-bg-2 px-5 pb-4 pt-3.5">
                    <div className="mb-2.5 flex items-center justify-center gap-3.5 font-display text-[10px] uppercase tracking-[0.18em] text-fg-3">
                        <span>
                            {own ? t("land.results_own") : t("land.results")} ·{" "}
                            <b className="font-normal text-primary">
                                {t("land.results_n").replace("{n}", String(films.length))}
                            </b>{" "}
                            · ◌ {t("land.no_account")}
                        </span>
                        {films.length > 0 && (
                            <span className="hidden gap-1.5 md:flex">
                                <button
                                    onClick={() => scrollRail(-1)}
                                    disabled={!edges.left}
                                    aria-label={t("land.prev")}
                                    className="grid size-[26px] place-items-center border border-border-2 text-fg-3 transition-colors hover:border-primary hover:text-primary disabled:opacity-30 disabled:hover:border-border-2 disabled:hover:text-fg-3"
                                >
                                    ‹
                                </button>
                                <button
                                    onClick={() => scrollRail(1)}
                                    disabled={!edges.right}
                                    aria-label={t("land.next")}
                                    className="grid size-[26px] place-items-center border border-border-2 text-fg-3 transition-colors hover:border-primary hover:text-primary disabled:opacity-30 disabled:hover:border-border-2 disabled:hover:text-fg-3"
                                >
                                    ›
                                </button>
                            </span>
                        )}
                    </div>

                    {busy && (
                        <>
                            <div className="flex justify-center gap-2.5 overflow-hidden">
                                {Array.from({ length: 8 }).map((_, i) => (
                                    <div key={i} className="aspect-[2/3] w-[122px] shrink-0 animate-pulse border border-border bg-bg-3" />
                                ))}
                            </div>
                            <p className="mt-3 text-center font-display text-[11px] uppercase tracking-[0.16em] text-fg-3">
                                {t("land.st_load")}
                            </p>
                        </>
                    )}

                    {!busy && failed && (
                        <p className="mx-auto max-w-[46ch] py-6 text-center font-mono text-[12.5px] leading-relaxed text-fg-2">
                            {rateLimited ? t("land.st_err") : t("land.st_down")}
                        </p>
                    )}

                    {/* The engine says it could not read the sentence, which is a
                        different thing from finding nothing — and the only one of
                        the two the visitor can act on. */}
                    {!busy && own?.lowConf && (
                        <p className="mx-auto max-w-[46ch] py-6 text-center font-mono text-[12.5px] leading-relaxed text-fg-2">
                            <b className="font-normal text-fg">{t("mb.low_conf")}</b>
                            <br />
                            {t("mb.low_conf_hint")}
                        </p>
                    )}

                    {!busy && own?.degraded && films.length > 0 && (
                        <p className="mx-auto mb-3 max-w-[54ch] border border-warn/40 bg-warn/10 px-3 py-2 text-center font-mono text-[11px] leading-relaxed text-fg-2">
                            {t("mb.degraded")}
                        </p>
                    )}

                    {!busy && !failed && !own?.lowConf && films.length === 0 && (
                        <p className="mx-auto max-w-[46ch] py-6 text-center font-mono text-[12.5px] leading-relaxed text-fg-2">
                            {t("land.st_empty")}
                        </p>
                    )}

                    {films.length > 0 && (
                        <div
                            ref={railRef}
                            onScroll={syncEdges}
                            // Phones use a vertical grid so all results stay visible; desktops use a horizontal rail.
                            className="-mt-2 grid grid-cols-3 gap-2.5 pt-2 sm:grid-cols-4 md:flex md:snap-x md:snap-mandatory md:overflow-x-auto md:px-1 md:[justify-content:safe_center] scrollbar-hide"
                        >
                            {films.map((f) => (
                                <div key={f.movie_id} className="w-full md:w-[122px] md:shrink-0 md:snap-start">
                                    <MovieCard
                                        id={f.movie_id}
                                        title={f.title}
                                        title_es={f.title_es}
                                        posterPath={f.poster_path}
                                        year={f.year}
                                        runtime={f.runtime}
                                        vectorbox_score={f.vectorbox_score}
                                        onInspect={() => setLook(searchToQuickLook(f, own ? search.variables : data?.query))}
                                    />
                                </div>
                            ))}
                        </div>
                    )}
                </section>
            )}

            {/* ── the ask, after the value ────────────────────────────────── */}
            <section className="grid shrink-0 border-t border-border-2 md:grid-cols-2">
                <div className="flex flex-col items-start gap-2.5 p-5 md:border-r md:border-border-2">
                    <span className="font-display text-[10px] uppercase tracking-[0.18em] text-primary">
                        {t("land.tier_guest")}
                    </span>
                    <p className="max-w-[46ch] font-mono text-[12px] leading-relaxed text-fg-2">
                        <b className="font-normal text-fg">{t("land.conv_lead")}</b> {t("land.conv_sub")}
                    </p>
                    <div className="flex flex-wrap items-center gap-2.5">
                        {/* Guest tier → the guest flow (tags → 15 films → fork), not
                            a signup form. The account ask already lives at the end
                            of that flow; asking for it here is the old order back. */}
                        <Link
                            href="/onboarding/tags"
                            className="inline-flex min-h-[40px] items-center border border-primary bg-primary px-4 py-2 font-display text-[11px] font-bold uppercase tracking-[0.1em] text-primary-ink transition-colors hover:bg-transparent hover:text-primary"
                        >
                            {t("land.cta_profile")}
                        </Link>
                        <span className="font-mono text-[11px] text-fg-3">
                            {t("land.cta_or")}{" "}
                            <Link href="/login" className="text-fg-2 transition-colors hover:text-primary">
                                {t("land.signin")}
                            </Link>
                        </span>
                    </div>
                </div>

                <div className="flex flex-col items-start gap-2.5 border-t border-border-2 p-5 md:border-t-0">
                    <span className="font-display text-[10px] uppercase tracking-[0.18em] text-primary">
                        {t("land.tier_account")}
                    </span>
                    <p className="max-w-[46ch] font-mono text-[12px] leading-relaxed text-fg-2">
                        <b className="font-normal text-fg">{t("land.conv_lbxd")}</b> {t("land.conv_lbxd_sub")}
                    </p>
                    <div className="flex flex-wrap items-center gap-2.5">
                        <Link
                            href="/register"
                            className="inline-flex min-h-[40px] items-center border border-border-2 px-4 py-2 font-display text-[11px] font-bold uppercase tracking-[0.1em] text-fg-2 transition-colors hover:border-primary hover:text-primary"
                        >
                            {t("land.cta_import")}
                        </Link>
                        <span className="font-mono text-[11px] text-fg-3">{t("land.group")}</span>
                    </div>
                </div>
            </section>

            <footer className="flex shrink-0 flex-wrap items-center gap-4 border-t border-border-2 px-5 py-2.5 font-mono text-[11px] text-fg-3">
                <span>{t("land.foot_data")}</span>
                <nav className="ml-auto flex gap-3">
                    <Link href="/privacy" className="py-1 transition-colors hover:text-primary">
                        {t("land.privacy")}
                    </Link>
                    <Link href="/terms" className="py-1 transition-colors hover:text-primary">
                        {t("land.terms")}
                    </Link>
                </nav>
            </footer>

            {look !== undefined && <QuickLook film={look} onClose={closeLook} />}
        </main>
    );
}
