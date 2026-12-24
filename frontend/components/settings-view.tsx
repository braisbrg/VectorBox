"use client";

// Settings — consolidated 4-tab layout:
// account (identity · group discoverability · privacy/GDPR · session)
// library (RSS sync + auto-sync · ZIP re-upload via ImportWizard · web-watches CSV)
// discovery (region/providers · min_vbs quality floor · shorts · rejected undo)
// appearance (themes/custom accent · language · about/credits)

import Link from "next/link";
import Image from "next/image";
import { useState, useEffect, useRef } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Loader2, RefreshCw, Undo2 } from "lucide-react";
import { useLanguage } from "@/components/language-provider";
import { LanguageToggle } from "@/components/language-toggle";
import { APP_VERSION } from "@/lib/version";
import {
    syncRSS,
    unlinkLetterboxd,
    getUsers,
    updatePreferences,
    VectorboxUser,
    UserPreferencesPatch,
    getRejectedMovies,
    unrejectMovie,
    getTMDBImageUrl,
    USER_SESSION_KEY,
    deleteAccount,
} from "@/lib/api";
import { AcidError } from "@/components/ui/acid-error";
import { ImportWizard } from "@/components/onboarding/import-wizard";
import { WebWatchesPanel } from "@/components/web-watches-panel";
import { useVectorboxLogout } from "@/hooks/useVectorboxLogout";
import { invalidateFilm } from "@/lib/feed-invalidation";
import { useShell } from "@/components/shell/shell-context";
import { BracketToggle } from "@/components/ui/bracket-toggle";
import { COUNTRIES, getProvidersForCountry } from "@/lib/constants";
import { HEX_RE, applyCustomAccent, resolveAccent } from "@/lib/accent";
import { AccentPicker } from "@/components/ui/accent-picker";
import { cn, localizedTitle } from "@/lib/utils";

type Tab = "account" | "library" | "discovery" | "appearance";

const TABS: { k: Tab; key: string }[] = [
    { k: "account", key: "set.account" },
    { k: "library", key: "set.library" },
    { k: "discovery", key: "set.discovery" },
    { k: "appearance", key: "set.appearance" },
];

// The 6 locked accent palettes (kit-acid.css). The swatch uses the SAME oklch
// value each theme sets on --primary, so the browser clamps it to the exact
// colour the live app renders (e.g. acid → #f7e800, not a stale hex).
const THEMES = [
    { k: "acid", primary: "oklch(0.9 0.4 110)" },
    { k: "cyan", primary: "oklch(0.85 0.18 200)" },
    { k: "magenta", primary: "oklch(0.7 0.3 0)" },
    { k: "orange", primary: "oklch(0.83 0.16 82)" },
    { k: "bone", primary: "oklch(0.92 0.02 80)" },
    { k: "blood", primary: "oklch(0.63 0.25 25)" },
];

const THEME_KEY = "vb_theme";
const ACCENT_KEY = "vb_accent";
const DEFAULT_MANUAL_VBS = 55;

function Section({ title, note, children }: { title: string; note?: string; children: React.ReactNode }) {
    return (
        <div className="border border-border-2 bg-bg-2 p-4">
            <h2 className="eyebrow mb-1 text-primary">{title}</h2>
            {note && <p className="mb-3 font-mono text-[11px] leading-relaxed text-fg-3">{note}</p>}
            {children}
        </div>
    );
}

export function SettingsView() {
    const { t, language } = useLanguage();
    const { session, look } = useShell();
    const [mounted, setMounted] = useState(false);
    useEffect(() => {
        setMounted(true);
    }, []);
    const [tab, setTab] = useState<Tab>("account");
    const [letterboxdUsername, setLetterboxdUsername] = useState<string | null>(null);
    const [syncMessage, setSyncMessage] = useState<{ type: "success" | "error"; text: string } | null>(null);
    const [showReupload, setShowReupload] = useState(false);
    const [theme, setThemeState] = useState("acid");
    const [custom, setCustom] = useState<string | null>(null);
    const [draft, setDraft] = useState("");
    const [seed, setSeed] = useState("#f7e800");
    const [confirmUnlink, setConfirmUnlink] = useState(false);
    const queryClient = useQueryClient();
    const handleLogout = useVectorboxLogout();

    const { data: userList } = useQuery<VectorboxUser[]>({
        queryKey: ["user-prefs"],
        queryFn: getUsers,
        staleTime: 60_000,
    });
    const userPrefs = userList?.[0] ?? null;

    const prefsMutation = useMutation({
        mutationFn: (patch: UserPreferencesPatch) => updatePreferences(patch),
        onMutate: async (patch) => {
            await queryClient.cancelQueries({ queryKey: ["user-prefs"] });
            const previous = queryClient.getQueryData<VectorboxUser[]>(["user-prefs"]);
            if (previous?.[0]) {
                queryClient.setQueryData<VectorboxUser[]>(["user-prefs"], [
                    { ...previous[0], ...patch },
                    ...previous.slice(1),
                ]);
            }
            return { previous };
        },
        onSuccess: (updated) => {
            queryClient.setQueryData<VectorboxUser[]>(["user-prefs"], [updated]);
            queryClient.invalidateQueries({ queryKey: ["feed"] });
        },
        onError: (_err, _patch, context) => {
            if (context?.previous) {
                queryClient.setQueryData(["user-prefs"], context.previous);
            }
        },
    });

    useEffect(() => {
        try {
            const user = JSON.parse(localStorage.getItem(USER_SESSION_KEY) || "{}");
            setLetterboxdUsername(user?.letterboxd_username ?? null);
        } catch {
            setLetterboxdUsername(null);
        }
        setThemeState(localStorage.getItem(THEME_KEY) || "acid");
        const saved = localStorage.getItem(ACCENT_KEY);
        const valid = saved && HEX_RE.test(saved) ? saved : null;
        setCustom(valid);
        setDraft(valid ?? "");
        setSeed(resolveAccent());
    }, []);

    const effectiveLetterboxd = userPrefs ? userPrefs.letterboxd_username ?? null : letterboxdUsername;

    const setTheme = (k: string) => {
        setThemeState(k);
        localStorage.setItem(THEME_KEY, k);
        document.documentElement.dataset.theme = k;
        clearAccent();
    };

    const clearAccent = () => {
        localStorage.removeItem(ACCENT_KEY);
        applyCustomAccent(null);
        setCustom(null);
        setDraft("");
        setSeed(resolveAccent());
    };

    const setAccent = (raw: string) => {
        const v = raw.startsWith("#") ? raw : `#${raw}`;
        if (v === "#") return clearAccent();
        setDraft(v);
        if (!HEX_RE.test(v)) return;
        localStorage.setItem(ACCENT_KEY, v);
        applyCustomAccent(v);
        setCustom(v);
    };

    const unlinkMutation = useMutation({
        mutationFn: () => unlinkLetterboxd(),
        onSuccess: () => {
            setLetterboxdUsername(null);
            setConfirmUnlink(false);
            try {
                const raw = localStorage.getItem(USER_SESSION_KEY);
                if (raw) {
                    const parsed = JSON.parse(raw);
                    localStorage.setItem(USER_SESSION_KEY, JSON.stringify({ ...parsed, letterboxd_username: null }));
                }
            } catch {
                // ignore storage errors
            }
            setSyncMessage({ type: "success", text: t("setb.unlink_lbxd_done") });
            queryClient.invalidateQueries({ queryKey: ["user-prefs"] });
            queryClient.invalidateQueries({ queryKey: ["feed"] });
            queryClient.invalidateQueries({ queryKey: ["profile"] });
        },
        onError: (error: Error) => setSyncMessage({ type: "error", text: error.message || t("setb.unlink_lbxd_failed") }),
    });

    const syncMutation = useMutation({
        mutationFn: (username: string) => syncRSS(username),
        onSuccess: (data) => {
            if (data?.status === "already_running") {
                setSyncMessage({ type: "success", text: t("setb.rss_already_running") });
                return;
            }
            setSyncMessage({ type: "success", text: t("setb.rss_started") });
        },
        onError: (error: Error) => setSyncMessage({ type: "error", text: error.message || t("setb.rss_failed") }),
    });

    const { data: rejectedMovies, isLoading: rejectedLoading, isError: rejectedError, refetch: refetchRejected } = useQuery({
        queryKey: ["rejected-movies"],
        queryFn: getRejectedMovies,
        staleTime: 60_000,
    });

    const unrejectMutation = useMutation({
        mutationFn: (tmdbId: number) => unrejectMovie(tmdbId),
        onMutate: async (tmdbId) => {
            await queryClient.cancelQueries({ queryKey: ["rejected-movies"] });
            const previous = queryClient.getQueryData(["rejected-movies"]);
            queryClient.setQueryData(["rejected-movies"], (old: typeof rejectedMovies) =>
                old?.filter((m) => m.tmdb_id !== tmdbId)
            );
            return { previous };
        },
        onError: (_err, _tmdbId, context) => {
            queryClient.setQueryData(["rejected-movies"], context?.previous);
        },
        onSettled: (_data, _err, tmdbId) => {
            invalidateFilm(queryClient, tmdbId);
            queryClient.invalidateQueries({ queryKey: ["feed"] });
        },
    });

    if (!mounted) return null;

    return (
        <div className="pt-6">
            <h1 className="mb-1 font-display text-2xl uppercase tracking-[-0.02em] text-fg">{t("settings.title")}</h1>
            <p className="tiny mb-5">{t("settings.subtitle")}</p>

            <div className="grid grid-cols-1 gap-5 lg:grid-cols-[190px_1fr]">
                {/* tab rail */}
                <nav className="flex gap-0 overflow-x-auto border border-border-2 scrollbar-hide lg:flex-col lg:self-start">
                    {TABS.map((tb) => (
                        <button
                            key={tb.k}
                            onClick={() => setTab(tb.k)}
                            aria-current={tab === tb.k ? "page" : undefined}
                            className={cn(
                                "shrink-0 border-r border-border-2 px-4 py-2.5 text-left font-mono text-[11px] uppercase tracking-[0.08em] transition-colors last:border-r-0 lg:border-b lg:border-r-0 lg:last:border-b-0",
                                tab === tb.k ? "bg-primary font-bold text-primary-ink" : "text-fg-2 hover:bg-bg-2 hover:text-fg"
                            )}
                        >
                            {t(tb.key)}
                        </button>
                    ))}
                </nav>

                {/* panel */}
                <div className="min-w-0 max-w-2xl space-y-4">
                    {tab === "account" && (
                        <>
                            <Section title={t("setb.identity")}>
                                <div className="space-y-1 font-mono text-xs text-fg-2">
                                    <div>
                                        username · <span className="text-fg">{userPrefs?.username ?? session?.username ?? "—"}</span>
                                    </div>
                                    <div>
                                        letterboxd ·{" "}
                                        <span className="text-fg">{effectiveLetterboxd ? `@${effectiveLetterboxd}` : t("ui.not_linked")}</span>
                                    </div>
                                    {effectiveLetterboxd && (
                                        <div className="pt-2">
                                            {!confirmUnlink ? (
                                                <button
                                                    onClick={() => setConfirmUnlink(true)}
                                                    className="border border-border-2 px-3 py-1.5 font-mono text-[11px] uppercase tracking-[0.06em] text-fg-2 transition-colors hover:border-danger hover:text-danger"
                                                >
                                                    {t("setb.unlink_lbxd")}
                                                </button>
                                            ) : (
                                                <div className="flex flex-wrap items-center gap-2">
                                                    <button
                                                        onClick={() => unlinkMutation.mutate()}
                                                        disabled={unlinkMutation.isPending}
                                                        className="inline-flex items-center gap-1.5 border border-danger bg-danger px-3 py-1.5 font-mono text-[11px] font-bold uppercase tracking-[0.06em] text-bg disabled:opacity-50"
                                                    >
                                                        {unlinkMutation.isPending && <Loader2 className="size-3 animate-spin" />}
                                                        {t("setb.unlink_lbxd_confirm")}
                                                    </button>
                                                    <button
                                                        onClick={() => setConfirmUnlink(false)}
                                                        disabled={unlinkMutation.isPending}
                                                        className="border border-border-2 px-3 py-1.5 font-mono text-[11px] uppercase text-fg-2 hover:text-fg"
                                                    >
                                                        {t("ui.cancel")}
                                                    </button>
                                                </div>
                                            )}
                                        </div>
                                    )}
                                </div>
                            </Section>

                            {userPrefs && (
                                <Section
                                    title={t("setb.group_discoverable")}
                                    note={t("setb.group_discoverable_note")}
                                >
                                    <div className="flex items-center justify-between gap-4">
                                        <span className="font-mono text-xs text-fg-2">{t("setb.group_discoverable_label")}</span>
                                        <BracketToggle
                                            checked={userPrefs.group_discoverable !== false}
                                            onChange={(next) => prefsMutation.mutate({ group_discoverable: next })}
                                            disabled={prefsMutation.isPending}
                                            label={t("setb.group_discoverable_label")}
                                        />
                                    </div>
                                </Section>
                            )}

                            <Section title={t("setb.your_data")} note={t("setb.your_data_note")}>
                                <div className="flex gap-3 font-mono text-[11px] uppercase tracking-[0.08em]">
                                    <Link href="/privacy" className="text-fg-2 underline underline-offset-4 hover:text-primary">
                                        {t("ui.privacy_policy")}
                                    </Link>
                                    <span className="text-border-2">·</span>
                                    <Link href="/terms" className="text-fg-2 underline underline-offset-4 hover:text-primary">
                                        {t("ui.terms_of_service")}
                                    </Link>
                                </div>
                            </Section>

                            <Section title={t("setb.session")}>
                                <button
                                    onClick={handleLogout}
                                    className="border border-danger/60 px-4 py-2 font-mono text-[11px] uppercase tracking-[0.08em] text-danger transition-colors hover:bg-danger hover:text-bg"
                                >
                                    {t("ui.logout")}
                                </button>
                            </Section>

                            <DeleteAccountSection />
                        </>
                    )}

                    {tab === "library" && (
                        <>
                            {effectiveLetterboxd && (
                                <Section
                                    title={t("setb.lb_sync")}
                                    note={`${t("setb.lb_sync_note_1")} @${effectiveLetterboxd}.`}
                                >
                                    <div className="space-y-4">
                                        <button
                                            onClick={() => syncMutation.mutate(effectiveLetterboxd)}
                                            disabled={syncMutation.isPending}
                                            className="flex items-center gap-2 border border-primary px-4 py-2 font-mono text-[11px] uppercase tracking-[0.05em] text-primary transition-colors hover:bg-primary hover:text-primary-ink disabled:cursor-not-allowed disabled:opacity-50"
                                        >
                                            {syncMutation.isPending ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
                                            {t("ui.sync_now")}
                                        </button>
                                        {userPrefs && (
                                            <div className="flex items-center justify-between gap-4 border-t border-border pt-3">
                                                <div className="min-w-0">
                                                    <span className="block font-mono text-xs text-fg-2">{t("setb.rss_auto_label")}</span>
                                                    <span className="block font-mono text-[11px] text-fg-3">{t("setb.rss_auto_note")}</span>
                                                </div>
                                                <BracketToggle
                                                    checked={userPrefs.rss_auto_sync !== false}
                                                    onChange={(next) => prefsMutation.mutate({ rss_auto_sync: next })}
                                                    disabled={prefsMutation.isPending}
                                                    label={t("setb.rss_auto_label")}
                                                />
                                            </div>
                                        )}
                                        {syncMessage && (
                                            <p className={cn("font-mono text-[11px]", syncMessage.type === "success" ? "text-primary" : "text-danger")}>
                                                {syncMessage.text}
                                            </p>
                                        )}
                                    </div>
                                </Section>
                            )}

                            <Section title={t("setb.lb_data")} note={t("setb.lb_data_note")}>
                                {!showReupload ? (
                                    <div className="flex flex-wrap gap-2">
                                        <button
                                            onClick={() => setShowReupload(true)}
                                            className="border border-border-2 px-3 py-1.5 font-mono text-[11px] uppercase text-fg-2 transition-colors hover:border-primary hover:text-primary"
                                        >
                                            {t("ui.reupload_export")}
                                        </button>
                                        <Link
                                            href="/import?step=identify"
                                            className="border border-border-2 px-3 py-1.5 font-mono text-[11px] uppercase text-fg-2 transition-colors hover:border-primary hover:text-primary"
                                        >
                                            {t("setb.relink")}
                                        </Link>
                                    </div>
                                ) : (
                                    <div className="space-y-3">
                                        <button
                                            onClick={() => setShowReupload(false)}
                                            className="font-mono text-[11px] uppercase text-fg-3 transition-colors hover:text-fg"
                                        >
                                            {t("ui.cancel")}
                                        </button>
                                        {session && (
                                            <ImportWizard
                                                session={session}
                                                initialStep="import"
                                                onComplete={() => {
                                                    setShowReupload(false);
                                                    queryClient.invalidateQueries({ queryKey: ["feed"] });
                                                    queryClient.invalidateQueries({ queryKey: ["profile"] });
                                                    queryClient.invalidateQueries({ queryKey: ["user-prefs"] });
                                                }}
                                            />
                                        )}
                                    </div>
                                )}
                            </Section>

                            <WebWatchesPanel />
                        </>
                    )}

                    {tab === "discovery" && (
                        <>
                            <ProvidersSection />

                            {userPrefs && (
                                <QualityFloorSection
                                    minVbs={userPrefs.min_vbs ?? null}
                                    saving={prefsMutation.isPending}
                                    onSave={(next) => prefsMutation.mutate({ min_vbs: next })}
                                />
                            )}

                            {userPrefs && (
                                <Section title={t("setb.shorts")} note={t("setb.shorts_note")}>
                                    <div className="flex items-center justify-between gap-4">
                                        <span className="font-mono text-xs text-fg-2">{t("setb.shorts_label")}</span>
                                        <BracketToggle
                                            checked={Boolean(userPrefs.include_shorts)}
                                            onChange={(next) => prefsMutation.mutate({ include_shorts: next })}
                                            disabled={prefsMutation.isPending}
                                            label={t("setb.shorts_label")}
                                        />
                                    </div>
                                </Section>
                            )}

                            <Section title={t("setb.not_interested")} note={t("setb.not_interested_note")}>
                                {rejectedLoading ? (
                                    <div className="flex items-center gap-2 font-mono text-xs text-fg-3">
                                        <Loader2 className="size-3 animate-spin" /> {t("ui.loading")}
                                    </div>
                                ) : rejectedError && !rejectedMovies ? (
                                    <AcidError onRetry={() => refetchRejected()} />
                                ) : !rejectedMovies || rejectedMovies.length === 0 ? (
                                    <p className="font-mono text-xs text-fg-3">{t("ui.no_rejected")}</p>
                                ) : (
                                    <div className="max-h-[320px] space-y-1.5 overflow-y-auto scrollbar-hide">
                                        {rejectedMovies.map((movie) => (
                                            <div
                                                key={movie.tmdb_id}
                                                className="group flex items-center gap-3 border border-border p-2 transition-colors hover:border-border-2"
                                            >
                                                <button
                                                    type="button"
                                                    aria-haspopup="dialog"
                                                    onClick={() => look({ tmdb_id: movie.tmdb_id, title: movie.title, title_es: movie.title_es, year: movie.year, poster_url: movie.poster_path })}
                                                    className="group/film flex min-w-0 flex-1 items-center gap-3 text-left"
                                                >
                                                    <span className="block h-12 w-8 shrink-0 overflow-hidden border border-transparent bg-bg-3 group-hover/film:border-primary">
                                                        {movie.poster_path && (
                                                            <Image
                                                                src={getTMDBImageUrl(movie.poster_path, "w92")}
                                                                alt=""
                                                                width={32}
                                                                height={48}
                                                                className="size-full object-cover"
                                                            />
                                                        )}
                                                    </span>
                                                    <span className="block min-w-0 flex-1">
                                                        <span className="block truncate font-mono text-xs text-fg transition-colors group-hover/film:text-primary">{localizedTitle(movie, language)}</span>
                                                        {movie.year && <span className="block font-mono text-[11px] text-fg-3">{movie.year}</span>}
                                                    </span>
                                                </button>
                                                <button
                                                    onClick={() => unrejectMutation.mutate(movie.tmdb_id)}
                                                    disabled={unrejectMutation.isPending}
                                                    className="flex min-h-[28px] items-center gap-1 border border-border-2 px-2 py-1 font-mono text-[11px] uppercase text-fg-2 transition-[opacity,color,border-color] hover:border-primary hover:text-primary lg:border-transparent lg:text-fg-3 lg:opacity-0 lg:focus-visible:opacity-100 lg:group-hover:opacity-100"
                                                    title={t("setb.undo_rejection")}
                                                >
                                                    <Undo2 className="size-3" /> {t("ui.undo")}
                                                </button>
                                            </div>
                                        ))}
                                    </div>
                                )}
                            </Section>
                        </>
                    )}

                    {tab === "appearance" && (
                        <>
                            <Section title={t("setb.theme")} note={t("setb.theme_note")}>
                                <div className="flex flex-wrap gap-2">
                                    {THEMES.map((th) => (
                                        <button
                                            key={th.k}
                                            onClick={() => setTheme(th.k)}
                                            className={cn(
                                                "flex items-center gap-2 border px-3 py-2 font-mono text-[11px] lowercase transition-colors",
                                                !custom && theme === th.k ? "border-primary text-fg" : "border-border-2 text-fg-2 hover:border-fg-3"
                                            )}
                                        >
                                            <span className="size-3.5 border border-black/40" style={{ background: th.primary }} />
                                            {th.k}
                                            {!custom && theme === th.k && <span className="text-primary">●</span>}
                                        </button>
                                    ))}

                                    <div
                                        className={cn(
                                            "flex items-center gap-2 border px-3 py-2 font-mono text-[11px] lowercase transition-colors focus-within:border-primary",
                                            custom ? "border-primary text-fg" : "border-dashed border-border-2 text-fg-3 hover:border-fg-3"
                                        )}
                                    >
                                        <AccentPicker
                                            label={t("setb.custom_accent")}
                                            value={HEX_RE.test(draft) ? draft : seed}
                                            onChange={setAccent}
                                            className={cn(
                                                "relative size-3.5 cursor-pointer border before:absolute before:-inset-[7px]",
                                                custom ? "border-black/40" : "border-dashed border-fg-3 opacity-60"
                                            )}
                                        />
                                        <input
                                            type="text"
                                            value={draft}
                                            onChange={(e) => setAccent(e.target.value)}
                                            spellCheck={false}
                                            aria-label={t("setb.custom_accent")}
                                            maxLength={7}
                                            placeholder={t("setb.custom_accent_short")}
                                            className="w-[56px] bg-transparent text-inherit outline-none placeholder:text-fg-3"
                                        />
                                        {custom && <span className="text-primary">●</span>}
                                    </div>
                                </div>
                            </Section>

                            <Section title={t("setb.language")}>
                                <LanguageToggle isCollapsed={false} />
                            </Section>

                            <Section title={t("settings.about.title")} note={t("settings.about.desc")}>
                                <p className="font-mono text-[11px] text-fg-3">{`v${APP_VERSION}`}</p>
                                <div className="mt-4 space-y-2 border-t border-border-2 pt-4 font-mono text-[11px] text-fg-3">
                                    {/* eslint-disable-next-line @next/next/no-img-element */}
                                    <img src="/tmdb.svg" alt="TMDB" width={80} height={10} className="h-2.5 w-auto" />
                                    <p>{t("settings.about.credits_tmdb")}</p>
                                    <p>{t("settings.about.credits_justwatch")}</p>
                                    <p>
                                        {t("settings.about.credits_omdb")}{" "}
                                        <a href="https://creativecommons.org/licenses/by-nc/4.0/" target="_blank" rel="noreferrer" className="underline underline-offset-2 hover:text-primary">CC BY-NC 4.0</a>
                                    </p>
                                    <p>{t("settings.about.credits_letterboxd")}</p>
                                </div>
                            </Section>
                        </>
                    )}
                </div>
            </div>
        </div>
    );
}

function QualityFloorSection({
    minVbs,
    saving,
    onSave,
}: {
    minVbs: number | null;
    saving: boolean;
    onSave: (next: number | null) => void;
}) {
    const { t } = useLanguage();
    const isAuto = minVbs === null;
    const [sliderVal, setSliderVal] = useState<number>(minVbs ?? DEFAULT_MANUAL_VBS);
    const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

    useEffect(() => {
        if (minVbs !== null) setSliderVal(minVbs);
    }, [minVbs]);

    useEffect(() => {
        return () => {
            if (debounceRef.current) clearTimeout(debounceRef.current);
        };
    }, []);

    const scheduleSave = (val: number) => {
        if (debounceRef.current) clearTimeout(debounceRef.current);
        debounceRef.current = setTimeout(() => onSave(val), 350);
    };

    const handleSliderChange = (val: number) => {
        setSliderVal(val);
        scheduleSave(val);
    };

    const commitSlider = () => {
        if (debounceRef.current) {
            clearTimeout(debounceRef.current);
            debounceRef.current = null;
        }
        if (minVbs !== sliderVal) onSave(sliderVal);
    };

    return (
        <Section title={t("setb.min_vbs_title")} note={t("setb.min_vbs_note")}>
            <div className="space-y-3">
                <div className="flex w-fit border border-border-2 bg-bg">
                    <button
                        type="button"
                        onClick={() => {
                            if (debounceRef.current) clearTimeout(debounceRef.current);
                            onSave(null);
                        }}
                        disabled={saving}
                        aria-pressed={isAuto}
                        className={cn(
                            "border-r border-border-2 px-3 py-1.5 font-mono text-[11px] uppercase tracking-[0.06em] transition-colors",
                            isAuto ? "bg-primary font-bold text-primary-ink" : "text-fg-2 hover:bg-bg-3 hover:text-fg"
                        )}
                    >
                        {t("setb.min_vbs_auto")}
                    </button>
                    <button
                        type="button"
                        onClick={() => onSave(sliderVal)}
                        disabled={saving}
                        aria-pressed={!isAuto}
                        className={cn(
                            "px-3 py-1.5 font-mono text-[11px] uppercase tracking-[0.06em] transition-colors",
                            !isAuto ? "bg-primary font-bold text-primary-ink" : "text-fg-2 hover:bg-bg-3 hover:text-fg"
                        )}
                    >
                        {t("setb.min_vbs_manual")}
                    </button>
                </div>

                {isAuto ? (
                    <p className="font-mono text-[11px] text-fg-3">{t("setb.min_vbs_auto_desc")}</p>
                ) : (
                    <div className="space-y-2">
                        <div className="flex items-center gap-3">
                            <input
                                type="range"
                                min={0}
                                max={85}
                                step={1}
                                value={sliderVal}
                                aria-label={t("setb.min_vbs_title")}
                                onChange={(e) => handleSliderChange(Number(e.target.value))}
                                onPointerUp={commitSlider}
                                onBlur={commitSlider}
                                className="h-2 flex-1 cursor-pointer appearance-none border border-border-2 bg-bg-3 accent-primary"
                            />
                            <span className="w-12 border border-primary bg-bg px-2 py-1 text-center font-display text-sm text-primary">
                                {`Q${sliderVal}`}
                            </span>
                        </div>
                        <div className="flex justify-between font-mono text-[10px] uppercase text-fg-3">
                            <span>{t("setb.min_vbs_low")}</span>
                            <span>{t("setb.min_vbs_high")}</span>
                        </div>
                    </div>
                )}
            </div>
        </Section>
    );
}

function ProvidersSection() {
    const { t } = useLanguage();
    const { countryCode, streamingProviders, setCountryCode, toggleProvider } = useShell();
    const providers = getProvidersForCountry(countryCode);
    const activeCount = streamingProviders.length;

    return (
        <>
            <Section title={t("setb.region")} note={t("setb.region_note")}>
                <div className="flex flex-wrap gap-1">
                    {COUNTRIES.map((c) => (
                        <button
                            key={c.code}
                            onClick={() => setCountryCode(c.code)}
                            className={cn(
                                "border px-2.5 py-1.5 font-mono text-[11px] uppercase tracking-wide transition-colors",
                                countryCode === c.code
                                    ? "border-primary bg-primary font-bold text-primary-ink"
                                    : "border-border-2 text-fg-3 hover:border-fg-3"
                            )}
                        >
                            {c.code}
                        </button>
                    ))}
                </div>
            </Section>
            <Section title={t("setb.active_providers")} note={t("setb.active_providers_note")}>
                <div className="grid max-w-[560px] grid-cols-1 gap-2 sm:grid-cols-2">
                    {providers.map((p) => {
                        const on = streamingProviders.includes(p.id);
                        return (
                            <div
                                key={p.id}
                                className={cn(
                                    "flex items-center gap-2.5 border border-border-2 px-3 py-2.5",
                                    on ? "border-l-[3px] border-l-primary bg-bg-2" : "bg-transparent"
                                )}
                            >
                                <BracketToggle checked={on} onChange={() => toggleProvider(p.id)} label={p.name} />
                                <div className="min-w-0 flex-1">
                                    <div className={cn("font-mono text-xs lowercase", on ? "text-fg" : "text-fg-3")}>{p.name}</div>
                                    <div className="font-mono text-[11px] text-fg-3">{countryCode}</div>
                                </div>
                            </div>
                        );
                    })}
                </div>
                <p className="mt-3 font-mono text-[11px] text-fg-3">
                    {activeCount === 0
                        ? t("setb.providers_none")
                        : t("setb.providers_active").replace("{n}", String(activeCount))}
                </p>
            </Section>
        </>
    );
}

function DeleteAccountSection() {
    const { t } = useLanguage();
    const handleLogout = useVectorboxLogout();
    const [confirming, setConfirming] = useState(false);
    const [deleting, setDeleting] = useState(false);
    const [error, setError] = useState(false);

    const onConfirm = async () => {
        setDeleting(true);
        setError(false);
        try {
            await deleteAccount();
        } catch (e) {
            console.error("Failed to delete account:", e);
            setError(true);
            setDeleting(false);
            return;
        }
        try {
            await handleLogout();
        } catch {
            window.location.href = "/";
        }
    };

    return (
        <Section title={t("setb.delete_title")} note={t("setb.delete_note")}>
            {!confirming ? (
                <button
                    onClick={() => setConfirming(true)}
                    className="border border-danger/60 px-3 py-2 font-mono text-[11px] uppercase tracking-[0.08em] text-danger transition-colors hover:bg-danger/10"
                >
                    {t("setb.delete_cta")}
                </button>
            ) : (
                <div className="flex flex-wrap items-center gap-2">
                    <button
                        onClick={onConfirm}
                        disabled={deleting}
                        className="inline-flex items-center gap-2 border border-danger bg-danger px-3 py-2 font-mono text-[11px] font-bold uppercase tracking-[0.08em] text-bg disabled:opacity-50"
                    >
                        {deleting && <Loader2 className="size-3 animate-spin" />}
                        {t("setb.delete_confirm")}
                    </button>
                    <button
                        onClick={() => setConfirming(false)}
                        disabled={deleting}
                        className="border border-border-2 px-3 py-2 font-mono text-[11px] uppercase tracking-[0.08em] text-fg-2 hover:border-fg-3"
                    >
                        {t("ui.cancel")}
                    </button>
                </div>
            )}
            {error && <p className="mt-2 font-mono text-[11px] text-danger">{t("ui.action_failed")}</p>}
        </Section>
    );
}
