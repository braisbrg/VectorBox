"use client";

// Group rec — handoff screens-v3/group-rec.jsx full flow: 2-6 handle chips with
// coloured letter-tokens (A/B/C…) → peer cards → shared-centroid panel →
// peer-agreement matrix (token = on that member's watchlist) → quick-look (grp).
// You are always member A (the backend requires the requester in the group).

import { useEffect, useMemo, useState } from "react";
import Image from "next/image";
import { useMutation } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { getGroupVibe, getTMDBImageUrl, GroupVibeResponse, GroupRecommendation } from "@/lib/api";
import { getProvidersForCountry } from "@/lib/constants";
import { useLanguage } from "@/components/language-provider";
import { useShell } from "@/components/shell/shell-context";
import { QBadge } from "@/components/film-parts";
import { GroupCardModal, PairCardModal } from "@/components/share-cards";
import { cn, fmtPct, fmtRuntime, joinNames, localizedTitle } from "@/lib/utils";

const MAX_MEMBERS = 6;
const tokenColor = (i: number) => `hsl(${(i * 73) % 360}, 60%, 55%)`;
const tokenLetter = (i: number) => String.fromCharCode(65 + i);

type SortKey = "match" | "watchlisted" | "quality";

const SORT_LABELS: Record<SortKey, string> = { match: "grp.sort_match", watchlisted: "grp.watchlisted", quality: "wl.sort_quality" };

/** The members' mean closeness to a film, or null when nobody could be compared. */
const predicted = (r: GroupRecommendation) =>
    r.contributors.length ? r.contributors.reduce((s, c) => s + c.score, 0) / r.contributors.length : r.similarity_score;

function SegmentedOptionRow<T extends number | null>({
    label,
    value,
    onChange,
    options,
}: {
    label: string;
    value: T;
    onChange: (v: T) => void;
    options: { v: T; label: string }[];
}) {
    return (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
            <span className="w-[92px] font-mono text-[11px] uppercase tracking-[0.08em] text-fg-3">{label}</span>
            <div className="flex border border-border-2">
                {options.map((o) => (
                    <button
                        key={o.label}
                        onClick={() => onChange(o.v)}
                        aria-pressed={value === o.v}
                        className={cn(
                            "border-r border-border-2 px-2.5 py-1 font-mono text-[11px] transition-colors last:border-r-0",
                            value === o.v ? "bg-primary font-bold text-primary-ink" : "text-fg-3 hover:text-fg",
                        )}
                    >
                        {o.label}
                    </button>
                ))}
            </div>
        </div>
    );
}

export function GroupVibePicker({ currentUsername }: { currentUsername: string }) {
    const { language, t } = useLanguage();
    const { countryCode, look } = useShell();
    const [handles, setHandles] = useState<string[]>([currentUsername]);
    const [input, setInput] = useState("");
    const [sort, setSort] = useState<SortKey>("match");
    const [data, setData] = useState<GroupVibeResponse | null>(null);
    // shareables (F3): group PNG + per-peer pair PNG
    const [shareGroup, setShareGroup] = useState(false);
    const [sharePeer, setSharePeer] = useState<string | null>(null);
    // B-34: handles forced to the Letterboxd/RSS path (default = auto-detect,
    // which prefers a VectorBox account with that name).
    const [forcedLb, setForcedLb] = useState<Set<string>>(new Set());
    // "tonight favours X" — scoring leans on this member instead of the group max
    const [focus, setFocus] = useState<string | null>(null);
    // session filters: "we only have 90 min and filmin+hbo"
    const [maxRuntime, setMaxRuntime] = useState<number | null>(null);
    const [providerFilter, setProviderFilter] = useState<Set<string>>(new Set());
    const [yearMin, setYearMin] = useState<number | null>(null);
    const [minScore, setMinScore] = useState<number | null>(null);

    useEffect(() => {
        setProviderFilter(new Set());
    }, [countryCode]);

    const runMutation = useMutation({
        mutationFn: () =>
            getGroupVibe(handles, {
                sources: forcedLb.size ? Object.fromEntries([...forcedLb].map((h) => [h, "letterboxd" as const])) : undefined,
                focus: focus && handles.includes(focus) ? focus : null,
                maxRuntime,
                providers: [...providerFilter],
                yearMin,
                minScore,
                countryCode,
            }),
        onSuccess: setData,
    });

    const addHandle = () => {
        const h = input.trim().replace(/^@/, "").replace(/^https?:\/\/letterboxd\.com\//, "").replace(/\/$/, "");
        if (!h || handles.includes(h) || handles.length >= MAX_MEMBERS) return;
        setHandles((prev) => [...prev, h]);
        setInput("");
    };
    const removeHandle = (h: string) => {
        if (h === currentUsername) return; // you're always in the group
        setHandles((prev) => prev.filter((x) => x !== h));
        if (focus === h) setFocus(null);
        setForcedLb((prev) => {
            if (!prev.has(h)) return prev;
            const next = new Set(prev);
            next.delete(h);
            return next;
        });
    };
    const toggleSource = (h: string) =>
        setForcedLb((prev) => {
            const next = new Set(prev);
            if (next.has(h)) next.delete(h);
            else next.add(h);
            return next;
        });

    const sorted = useMemo(() => {
        if (!data) return [];
        const recs = [...data.recommendations];
        // orden del backend, intacto, salvo las que no se pudieron comparar: al final
        if (sort === "match") return recs.sort((a, b) => Number(predicted(a) == null) - Number(predicted(b) == null));
        if (sort === "watchlisted") recs.sort((a, b) => b.watchlisted_by.length - a.watchlisted_by.length || (predicted(b) ?? 0) - (predicted(a) ?? 0));
        else recs.sort((a, b) => (b.movie.vectorbox_score ?? 0) - (a.movie.vectorbox_score ?? 0));
        return recs;
    }, [data, sort]);

    // agreement signal: how tight the per-member scores are across the recs
    const agreement = useMemo(() => {
        if (!data) return null;
        const spreads = data.recommendations
            .filter((r) => r.contributors.length >= 2)
            .map((r) => {
                const scores = r.contributors.map((c) => c.score);
                // The scale runs from 60 (nothing in common) to 99, so 39 points apart is as far as two people get.
                return 1 - (Math.max(...scores) - Math.min(...scores)) / 39;
            });
        if (!spreads.length) return null;
        return spreads.reduce((s, v) => s + v, 0) / spreads.length;
    }, [data]);

    const canRun = handles.length >= 2 && !runMutation.isPending;

    return (
        <div className="space-y-6 pt-6">
            <div>
                <h1 className="font-display text-2xl uppercase tracking-[-0.02em] text-fg">
                    handles · {handles.length}/{MAX_MEMBERS}
                </h1>
                <p className="tiny mt-1">{t("grp.subtitle")}</p>
                <p className="tiny mt-0.5 text-fg-3">
                    {t("grp.source_hint_1")} <span className="text-fg-2">{t("grp.source_hint_auto")}</span>{" "}
                    {t("grp.source_hint_2")} <span className="text-primary">{t("grp.source_hint_lbxd")}</span>{" "}
                    {t("grp.source_hint_3")}
                </p>
            </div>

            {/* INPUT BAR — handle chips */}
            <div className="border border-border-2 bg-bg-2 p-3.5">
                <div className="flex flex-wrap items-center gap-2">
                    {handles.map((h, i) => (
                        <span key={h} className="inline-flex items-center border border-border-2 bg-bg-3 font-mono text-[11px]">
                            <span
                                className="px-[7px] py-[4px] font-display text-[11px] font-bold tracking-[0.05em] text-black"
                                style={{ background: tokenColor(i) }}
                            >
                                {tokenLetter(i)}
                            </span>
                            <span className="px-2 py-[4px] text-fg">@{h}</span>
                            {h !== currentUsername ? (
                                <>
                                    {/* B-34 source toggle: auto (vectorbox preferred) ↔ forced letterboxd RSS */}
                                    <button
                                        onClick={() => toggleSource(h)}
                                        aria-pressed={forcedLb.has(h)}
                                        title={
                                            forcedLb.has(h) ? t("grp.source_lbxd_title") : t("grp.source_auto_title")
                                        }
                                        className={cn(
                                            "border-l border-border-2 px-[7px] py-[4px] font-display text-[10px] uppercase tracking-[0.05em] transition-colors",
                                            forcedLb.has(h) ? "text-primary" : "text-fg-3 hover:text-fg-2"
                                        )}
                                    >
                                        {forcedLb.has(h) ? "lbxd" : "auto"}
                                    </button>
                                    <button
                                        onClick={() => removeHandle(h)}
                                        aria-label={t("ui.remove_item").replace("{x}", h)}
                                        className="min-w-[26px] border-l border-border-2 px-[7px] py-[4px] text-[11px] text-fg-3 transition-colors hover:text-danger"
                                    >
                                        ×
                                    </button>
                                </>
                            ) : (
                                <span className="border-l border-dashed border-border-2 px-[7px] py-[4px] text-[10px] uppercase text-fg-3">{t("ui.you_label")}</span>
                            )}
                        </span>
                    ))}
                    {handles.length < MAX_MEMBERS && (
                        <form
                            onSubmit={(e) => {
                                e.preventDefault();
                                addHandle();
                            }}
                            className="flex items-center gap-1.5 border border-dashed border-border-2 px-2 py-1 transition-colors focus-within:border-primary"
                        >
                            <input
                                value={input}
                                onChange={(e) => setInput(e.target.value)}
                                aria-label={t("grp.paste")}
                                placeholder={t("grp.paste")}
                                className="w-32 bg-transparent font-mono text-base text-fg placeholder:text-fg-3 focus:outline-none lg:text-[11px]"
                            />
                            <span className="font-display text-[10px] text-fg-3">↵</span>
                        </form>
                    )}
                    <div className="flex-1" />
                    <button
                        onClick={() => runMutation.mutate()}
                        disabled={!canRun}
                        className="flex items-center gap-2 bg-primary px-3.5 py-1.5 font-display text-[11px] font-bold tracking-[0.1em] text-primary-ink transition-opacity disabled:cursor-not-allowed disabled:opacity-40"
                    >
                        {runMutation.isPending && <Loader2 className="size-3 animate-spin" />}
                        {t("grp.run")}
                    </button>
                </div>
                {/* session options — favours · runtime · providers (re-run to apply) */}
                {handles.length >= 2 && (
                    <div className="mt-3 space-y-2 border-t border-dashed border-border-2 pt-3">
                        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                            <span className="w-[92px] font-mono text-[11px] uppercase tracking-[0.08em] text-fg-3">{t("grp.favours")}</span>
                            <div className="flex border border-border-2">
                                <button
                                    onClick={() => setFocus(null)}
                                    aria-pressed={focus === null}
                                    className={cn(
                                        "border-r border-border-2 px-2.5 py-1 font-mono text-[11px] transition-colors",
                                        focus === null ? "bg-primary font-bold text-primary-ink" : "text-fg-3 hover:text-fg"
                                    )}
                                >
                                    {t("grp.balanced")}
                                </button>
                                {handles.map((h, i) => (
                                    <button
                                        key={h}
                                        onClick={() => setFocus(h)}
                                        aria-pressed={focus === h}
                                        title={t("grp.lean_title").replace("{x}", h)}
                                        className={cn(
                                            "flex items-center gap-1.5 border-r border-border-2 px-2.5 py-1 font-mono text-[11px] transition-colors last:border-r-0",
                                            focus === h ? "bg-primary font-bold text-primary-ink" : "text-fg-2 hover:text-fg"
                                        )}
                                    >
                                        <span
                                            className="inline-block size-[9px] font-display font-bold leading-none"
                                            style={{ background: tokenColor(i) }}
                                        >
                                            <span className="sr-only">{tokenLetter(i)}</span>
                                        </span>
                                        {h}
                                    </button>
                                ))}
                            </div>
                        </div>
                        <SegmentedOptionRow
                            label={t("grp.max_runtime")}
                            value={maxRuntime}
                            onChange={setMaxRuntime}
                            options={[
                                { v: null, label: t("grp.any") },
                                { v: 90, label: "≤ 90m" },
                                { v: 120, label: "≤ 2h" },
                                { v: 150, label: "≤ 2h30" },
                            ]}
                        />
                        <SegmentedOptionRow
                            label={t("grp.from_year")}
                            value={yearMin}
                            onChange={setYearMin}
                            options={[
                                { v: null, label: t("grp.any") },
                                { v: 1980, label: "80+" },
                                { v: 1990, label: "90+" },
                                { v: 2000, label: "2000+" },
                                { v: 2010, label: "2010+" },
                            ]}
                        />
                        <SegmentedOptionRow
                            label={t("grp.min_q")}
                            value={minScore}
                            onChange={setMinScore}
                            options={[
                                { v: null, label: t("grp.any") },
                                { v: 70, label: "Q ≥ 70" },
                                { v: 80, label: "Q ≥ 80" },
                                { v: 85, label: "Q ≥ 85" },
                            ]}
                        />
                        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                            <span className="w-[92px] font-mono text-[11px] uppercase tracking-[0.08em] text-fg-3">{t("grp.providers")}</span>
                            <div className="flex flex-wrap gap-1">
                                {getProvidersForCountry(countryCode).map((p) => {
                                    const on = providerFilter.has(p.name);
                                    return (
                                        <button
                                            key={p.id}
                                            aria-pressed={on}
                                            onClick={() =>
                                                setProviderFilter((prev) => {
                                                    const next = new Set(prev);
                                                    if (next.has(p.name)) next.delete(p.name);
                                                    else next.add(p.name);
                                                    return next;
                                                })
                                            }
                                            className={cn(
                                                "border px-2 py-1 font-mono text-[11px] lowercase transition-colors",
                                                on ? "border-primary bg-primary/10 text-primary" : "border-border-2 text-fg-3 hover:border-fg-3"
                                            )}
                                        >
                                            {p.name}
                                        </button>
                                    );
                                })}
                                <span className="self-center font-mono text-[10px] text-fg-3">{t("grp.empty_rerun")}</span>
                            </div>
                        </div>
                    </div>
                )}
                {handles.length < 2 && (
                    <p className="mt-2 font-mono text-[11px] text-fg-3">{t("grp.add_more")}</p>
                )}
                {runMutation.isError && (
                    <p className="mt-2 font-mono text-[11px] text-danger">
                        {t("grp.failed")}
                    </p>
                )}
            </div>

            {runMutation.isPending && (
                <div className="border border-dashed border-border-2 bg-bg-2 p-10 text-center font-mono text-xs uppercase tracking-widest text-fg-3">
                    {t("grp.computing")}
                </div>
            )}

            {data && !runMutation.isPending && (
                <>
                    {/* PEER CARDS */}
                    <div>
                        <div className="mb-2 flex items-baseline justify-between">
                            <span className="eyebrow">{t("grp.peers")}</span>
                            <button
                                onClick={() => setShareGroup(true)}
                                className="font-mono text-[11px] uppercase tracking-[0.08em] text-primary hover:underline"
                            >
                                {t("grp.share_group")}
                            </button>
                        </div>
                        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                            {/* tokens by RESPONSE position — lookup via typed handles broke on any
                                casing/normalization mismatch and stamped every card "A" */}
                            {data.members.map((mbr, i) => {
                                return (
                                    <div key={mbr.username} className="flex gap-3 border border-border-2 bg-bg-2 p-3.5">
                                        <div
                                            className="flex size-[42px] shrink-0 items-center justify-center font-display text-[22px] font-bold text-black"
                                            style={{ background: tokenColor(i) }}
                                        >
                                            {tokenLetter(i)}
                                        </div>
                                        <div className="min-w-0 flex-1">
                                            <div className="truncate font-mono text-[13px] text-fg">@{mbr.username}</div>
                                            <div className="mt-0.5 font-mono text-[11px] text-fg-3">
                                                {mbr.status === "unavailable"
                                                    ? `${mbr.source} · ${t("grp.member_unavailable")}`
                                                    : mbr.status === "low_data"
                                                      ? `${mbr.source} · ${t("grp.member_low_data")}`
                                                      : mbr.source === "vectorbox"
                                                        ? `${mbr.films ?? 0} ${t("grp.rated")} · vectorbox`
                                                        : t("grp.guest_diary")}
                                            </div>
                                            {mbr.username !== currentUsername && (
                                                <button
                                                    onClick={() => setSharePeer(mbr.username)}
                                                    className="mt-1.5 font-mono text-[11px] uppercase tracking-[0.05em] text-fg-3 transition-colors hover:text-primary"
                                                >
                                                    {t("grp.you_x")} {tokenLetter(i)} ↗
                                                </button>
                                            )}
                                        </div>
                                    </div>
                                );
                            })}
                        </div>
                        {data.members.some((mbr) => mbr.source === "letterboxd" && mbr.status !== "unavailable") && (
                            <p className="mt-2 border border-dashed border-border-2 bg-bg-2 px-3 py-2 font-mono text-[11px] leading-relaxed text-fg-3">
                                <span className="text-primary">{t("grp.guest_tip_1")}</span> ·{" "}
                                {data.members
                                    .filter((mbr) => mbr.source === "letterboxd" && mbr.status !== "unavailable")
                                    .map((mbr) => `@${mbr.username}`)
                                    .join(" + ")}{" "}
                                {data.members.filter((mbr) => mbr.source === "letterboxd" && mbr.status !== "unavailable").length > 1
                                    ? t("grp.guest_tip_plural")
                                    : t("grp.guest_tip_single")}{" "}
                                {t("grp.guest_tip_2")}
                            </p>
                        )}
                    </div>

                    {/* CENTROID PANEL */}
                    <div className="border-2 border-primary bg-bg-2 p-4">
                        <div className="mb-2 font-display text-[11px] uppercase tracking-[0.18em] text-primary">{t("ui.group_match")}</div>
                        <div className="grid grid-cols-1 gap-4 font-mono text-[11px] text-fg-2 sm:grid-cols-3">
                            <div>
                                <div className="eyebrow mb-1">{t("ui.grp_members")}</div>
                                <div className="text-[13px] font-semibold text-fg">
                                    {data.members.length} handles · {data.members.filter((mbr) => mbr.source === "vectorbox").length} {t("grp.on_vectorbox")}
                                </div>
                            </div>
                            <div>
                                <div className="eyebrow mb-1">{t("ui.grp_pool")}</div>
                                <div className="text-[13px] font-semibold text-fg">top {data.recommendations.length} · {t("grp.unseen_by_all")}</div>
                            </div>
                            {agreement != null && (
                                <div>
                                    <div className="eyebrow mb-1">{t("ui.grp_agreement")}</div>
                                    <div className="text-[13px] font-semibold text-fg">
                                        {`${fmtPct(agreement * 100, language)} · ${agreement >= 0.8 ? t("grp.agree_strong") : agreement >= 0.6 ? t("grp.agree_moderate") : t("grp.agree_divergent")}`}
                                    </div>
                                </div>
                            )}
                        </div>
                    </div>

                    {/* MATRIX */}
                    <div>
                        <div className="mb-2 flex flex-wrap items-baseline justify-between gap-x-4">
                            <span className="eyebrow">{t("ui.grp_matrix")}</span>
                            <div className="flex items-center gap-1 font-mono text-[11px] text-fg-3">
                                <span>{t("ui.grp_sort")}</span>
                                {(["match", "watchlisted", "quality"] as SortKey[]).map((s) => (
                                    <button
                                        key={s}
                                        onClick={() => setSort(s)}
                                        aria-pressed={sort === s}
                                        className={cn(
                                            "px-1.5 py-0.5 transition-colors",
                                            sort === s ? "text-primary underline underline-offset-4" : "text-fg-2 hover:text-fg"
                                        )}
                                    >
                                        {t(SORT_LABELS[s])}
                                    </button>
                                ))}
                            </div>
                        </div>
                        <div className="border border-border-2 bg-bg-2">
                            <div className="hidden grid-cols-[26px_44px_1fr_auto_64px_50px] items-center gap-2 border-b border-border-2 bg-bg-3 px-3.5 py-2.5 sm:grid">
                                <div className="font-display text-[10px] uppercase tracking-[0.15em] text-fg-3">#</div>
                                <div />
                                <div className="font-display text-[10px] uppercase tracking-[0.15em] text-fg-3">{t("ui.grp_film")}</div>
                                <div className="text-center font-display text-[10px] uppercase tracking-[0.15em] text-fg-3">{t("grp.watchlisted")}</div>
                                <div className="text-right font-display text-[10px] uppercase tracking-[0.15em] text-fg-3">{t("ui.grp_predict")}</div>
                                <div className="text-right font-display text-[10px] uppercase tracking-[0.15em] text-fg-3">Q</div>
                            </div>
                            {sorted.map((r, i) => {
                                const pred = predicted(r);
                                const why =
                                    r.watchlisted_by.length > 0
                                        ? `${t("grp.in_watchlist_of")} ${r.watchlisted_by.map((w) => `@${w}`).join(" + ")}`
                                        : t("grp.unseen_by_all");
                                const facts = [fmtRuntime(r.movie.runtime), ...r.streaming_providers.slice(0, 2).map((p) => p.toLowerCase())]
                                    .filter(Boolean)
                                    .join(" · ");
                                return (
                                    <button
                                        key={r.movie.tmdb_id}
                                        onClick={() => {
                                            const parts = r.contributors.map((c) =>
                                                (c.username === currentUsername
                                                    ? t("reason.group_you")
                                                    : t("reason.group_member").replace("{who}", `@${c.username}`)
                                                ).replace("{n}", fmtPct(c.score, language)),
                                            );
                                            look({
                                                tmdb_id: r.movie.tmdb_id,
                                                title: r.movie.title,
                                                title_es: r.movie.title_es,
                                                year: r.movie.year,
                                                runtime: r.movie.runtime,
                                                genres: r.movie.genres,
                                                overview: r.movie.overview,
                                                overview_es: r.movie.overview_es,
                                                poster_url: r.movie.poster_path,
                                                q: r.movie.vectorbox_score,
                                                reason: parts.length ? { key: "reason.group", vars: { x: joinNames(parts, language) } } : undefined,
                                            });
                                        }}
                                        className={cn(
                                            "grid w-full grid-cols-[44px_1fr_auto] items-center gap-2 px-3.5 py-2.5 text-left transition-colors hover:bg-bg-3 sm:grid-cols-[26px_44px_1fr_auto_64px_50px]",
                                            i > 0 && "border-t border-dashed border-border-2"
                                        )}
                                    >
                                        <span className="hidden font-display text-[11px] text-fg-3 sm:block">{String(i + 1).padStart(2, "0")}</span>
                                        <div className="poster-art relative h-[54px] w-9 border border-border-2">
                                            {r.movie.poster_path && (
                                                <Image
                                                    src={getTMDBImageUrl(r.movie.poster_path, "w154")}
                                                    alt=""
                                                    fill
                                                    sizes="36px"
                                                    className="object-cover"
                                                />
                                            )}
                                        </div>
                                        <div className="min-w-0">
                                            <div className="truncate font-mono text-[13px] text-fg">
                                                {localizedTitle(r.movie, language)}
                                                {r.movie.year ? <span className="text-fg-3"> · {r.movie.year}</span> : null}
                                            </div>
                                            {facts && <div className="mt-px truncate font-mono text-[11px] text-fg-3">{facts}</div>}
                                            <div className="mt-px truncate font-mono text-[11px] text-fg-3">{why}</div>
                                        </div>
                                        <div className="hidden justify-center gap-[3px] sm:flex">
                                            {/* Only VectorBox members can light up — guest (RSS) watchlists
                                                aren't reachable, so their slot shows a dimmed token. */}
                                            {data.members.map((mbr2, j) => {
                                                const on = r.watchlisted_by.includes(mbr2.username);
                                                const guest = mbr2.source === "letterboxd";
                                                return (
                                                    <span
                                                        key={mbr2.username}
                                                        title={
                                                            guest
                                                                ? `@${mbr2.username} — ${t("grp.guest_hidden")}`
                                                                : `@${mbr2.username} ${on ? t("grp.has_it") : t("grp.lacks_it")}`
                                                        }
                                                        className="flex size-[18px] items-center justify-center font-display text-[10px] font-bold text-black"
                                                        style={{
                                                            background: on ? tokenColor(j) : "transparent",
                                                            border: on ? "1px solid transparent" : "1px dashed var(--border-2)",
                                                            color: on ? undefined : "var(--fg-3)",
                                                            opacity: guest && !on ? 0.45 : 1,
                                                        }}
                                                    >
                                                        {on ? tokenLetter(j) : guest ? "·" : ""}
                                                    </span>
                                                );
                                            })}
                                        </div>
                                        {/* one stacked column on a phone, two grid columns from sm up */}
                                        <div className="flex flex-col items-end gap-1 sm:contents">
                                            <div className="text-right">
                                                {pred != null && (
                                                    <>
                                                        <div className="font-display text-[13px] font-bold text-primary">{fmtPct(pred, language)}</div>
                                                        <div className="hidden font-mono text-[10px] text-fg-3 sm:block">{t("grp.predicted")}</div>
                                                    </>
                                                )}
                                            </div>
                                            <div className="flex justify-end">
                                                <QBadge score={r.movie.vectorbox_score} inline />
                                            </div>
                                        </div>
                                    </button>
                                );
                            })}
                        </div>
                        <p className="mt-2 font-mono text-[11px] text-fg-3">{t("insp.justwatch")}</p>
                    </div>
                </>
            )}

            {/* shareables (F3) — PNG-only per locked decision */}
            {shareGroup && data && <GroupCardModal data={data} onClose={() => setShareGroup(false)} />}
            {sharePeer && data && (
                <PairCardModal
                    data={data}
                    you={currentUsername}
                    peer={sharePeer}
                    countryCode={countryCode}
                    onClose={() => setSharePeer(null)}
                />
            )}
        </div>
    );
}
