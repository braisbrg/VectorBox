"use client";

// Vector space — full-bleed interactive taste map (handoff: mobile-app.js
// initSpace/drawSpaceM, adapted to real PCA coords from /api/recommendations/space).
// Entrance ripple from the centroid, ambient breath/twinkle, pan / pinch / wheel
// zoom, tap → quick-look, cluster chips filter + fly-to,
// "nearest to your centroid" drawer. All motion gated on prefers-reduced-motion.

import { useEffect, useMemo, useRef, useState } from "react";
import Image from "next/image";
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import { AcidError } from "@/components/ui/acid-error";
import { getSpace, getTMDBImageUrl, SpacePoint } from "@/lib/api";
import { useShell } from "@/components/shell/shell-context";
import { YouHubTabs } from "@/components/you-hub-tabs";
import { resolveAccent, resolveDisplayFont } from "@/lib/accent";
import { useLanguage, useLocalFields } from "@/components/language-provider";
import { cn, roundedQ } from "@/lib/utils";
import { buildModel, clamp01, drawSpaceFrame, easeOutCubic, type Model, type SpaceView, type WorldPoint } from "@/lib/space-canvas";

function zoomViewAt(V: SpaceView, ax: number, ay: number, targetK: number) {
    const nk = Math.max(0.6, Math.min(4, targetK));
    const kk = nk / V.k;
    V.x = ax - (ax - V.x) * kk;
    V.y = ay - (ay - V.y) * kk;
    V.k = nk;
}

export default function SpacePage() {
    const { t, language } = useLanguage();
    const { look } = useShell();
    const localFields = useLocalFields();
    const { data, isLoading, isError, refetch } = useQuery({ queryKey: ["space"], queryFn: getSpace, select: localFields, staleTime: 10 * 60 * 1000 });

    const wrapRef = useRef<HTMLDivElement>(null);
    const canvasRef = useRef<HTMLCanvasElement>(null);
    const modelRef = useRef<Model | null>(null);
    const viewRef = useRef({ x: 0, y: 0, k: 1 });
    const selRef = useRef<number | null>(null);
    const focusRef = useRef<number | null>(null);
    const hoverRef = useRef<WorldPoint | null>(null);
    const drawNowRef = useRef<(() => void) | null>(null);
    const enteredRef = useRef(false);
    const youRef = useRef("");
    youRef.current = t("space2.you").toUpperCase();

    const [focusCluster, setFocusCluster] = useState<number | null>(null);
    focusRef.current = focusCluster;

    // Projected 2-D distance to the YOU marker — what the canvas actually
    // shows. The 768-d `dc` disagrees with the picture (PCA is lossy), which
    // made the drawer look wrong next to the map.
    const projD = (p: SpacePoint) =>
        Math.hypot(p.x - (data?.centroid?.x ?? 0.5), p.y - (data?.centroid?.y ?? 0.5));

    // Unseen only: "nearest to your centroid" is a watch-next surface,
    // not a list of films you've already rated.
    const ranked = useMemo(
        () => (data?.points ?? []).filter((p) => !p.seen).map((p) => ({ ...p, d2: projD(p) })).sort((a, b) => a.d2 - b.d2),
        // eslint-disable-next-line react-hooks/exhaustive-deps
        [data],
    );
    const nearest = useMemo(
        () => (focusCluster == null ? ranked : ranked.filter((p) => p.cluster_id === focusCluster)).slice(0, 12),
        [ranked, focusCluster],
    );

    // An unseen point is always a film on the reader's list (space_queries in explain_service.py).
    const openPoint = (p: SpacePoint) => {
        selRef.current = p.tmdb_id;
        drawNowRef.current?.();
        // Closest of the whole map, whatever cluster is in focus.
        const close = ranked.slice(0, 12).some((n) => n.tmdb_id === p.tmdb_id);
        look({
            tmdb_id: p.tmdb_id,
            title: p.title,
            year: p.year,
            poster_url: p.poster_url,
            q: p.q,
            reason: p.seen ? undefined : { key: close ? "reason.map" : "reason.list" },
        });
    };

    const flyToCluster = (id: number | null) => {
        setFocusCluster(id);
        const M = modelRef.current;
        const cv = canvasRef.current;
        if (!M || !cv) return;
        if (id == null) {
            viewRef.current = { x: 0, y: 0, k: 1 };
            drawNowRef.current?.();
            return;
        }
        const c = M.clusters.find((x) => x.id === id);
        if (!c) return;
        const k = 1.9;
        viewRef.current = { k, x: cv.clientWidth / 2 - c.x * k, y: cv.clientHeight * 0.4 - c.y * k };
        drawNowRef.current?.();
    };

    useEffect(() => {
        drawNowRef.current?.();
    }, [focusCluster]);

    // canvas lifecycle: build model, wire gestures, draw entrance on rAF and redraw on interaction (zero idle 60fps spin)
    useEffect(() => {
        const cv = canvasRef.current;
        const wrap = wrapRef.current;
        if (!cv || !wrap || !data || data.points.length === 0) return;

        const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        const ctx = cv.getContext("2d")!;
        const dpr = window.devicePixelRatio || 1;
        let w = 0;
        let h = 0;
        let M: Model;
        const fit = () => {
            w = wrap.clientWidth;
            h = wrap.clientHeight;
            cv.width = w * dpr;
            cv.height = h * dpr;
            M = buildModel(data.points, data.centroid, data.clusters, w, h);
            modelRef.current = M;
        };
        fit();
        // Saving or rejecting a film reloads the data: the reader keeps their place, and the entrance plays once.
        const firstTime = !enteredRef.current;
        enteredRef.current = true;
        if (firstTime) viewRef.current = { x: 0, y: 0, k: 1 };

        const P = resolveAccent();
        const DISPLAY_FONT = resolveDisplayFont();
        const desktopFX = window.matchMedia("(min-width: 1024px)").matches;
        let mouse: { mx: number; my: number } | null = null;
        const ENTER = desktopFX ? 1300 : 1200;
        const start = performance.now() - (firstTime ? 0 : ENTER);
        let raf = 0;

        function render(now: number) {
            if (!cv!.isConnected) return;
            const elapsed = now - start;
            const entering = !reduceMotion && elapsed < ENTER;
            const t = entering ? clamp01(elapsed / ENTER) : 1;
            drawSpaceFrame({
                ctx, model: M, view: viewRef.current, dpr, t: easeOutCubic(t), elapsed,
                you: youRef.current, accent: P, displayFont: DISPLAY_FONT, desktopFX, reduceMotion,
                focusCluster: focusRef.current, selectedId: selRef.current,
                hover: hoverRef.current, mouse,
            });
            if (entering) {
                raf = requestAnimationFrame(render);
            } else {
                raf = 0;
            }
        }
        const scheduleDraw = () => {
            if (!raf) raf = requestAnimationFrame(render);
        };
        drawNowRef.current = scheduleDraw;
        scheduleDraw();

        // The side panel narrows the page: without a refit the drawing is squeezed and taps miss.
        const resize = new ResizeObserver(() => {
            const nw = wrap.clientWidth;
            const nh = wrap.clientHeight;
            if (!nw || !nh || (nw === w && nh === h)) return;
            viewRef.current.x *= nw / w;
            viewRef.current.y *= nh / h;
            fit();
            scheduleDraw();
        });
        resize.observe(wrap);

        // ---- gestures: pan / pinch / wheel-zoom / tap / hover ----
        const pts = new Map<number, { x: number; y: number }>();
        let pinch: { d: number; k: number } | null = null;
        let moved = 0;
        let downXY: { x: number; y: number } | null = null;
        cv.style.touchAction = "none";

        const hit = (cssX: number, cssY: number, radius = 20): WorldPoint | null => {
            const V = viewRef.current;
            const wx = (cssX - V.x) / V.k;
            const wy = (cssY - V.y) / V.k;
            const R = radius / V.k;
            let best: WorldPoint | null = null;
            let bd = R * R;
            for (const p of M.pts) {
                if (focusRef.current != null && p.cluster_id !== focusRef.current) continue;
                const d = (p.wx - wx) ** 2 + (p.wy - wy) ** 2;
                if (d < bd) {
                    bd = d;
                    best = p;
                }
            }
            return best;
        };

        // A finger tap jitters — `moved` accumulates |dx|+|dy| per event, so the
        // mouse threshold (8) silently ate many mobile taps. Wider thumb radius too.
        let tapThresh = 8;
        let tapRadius = 20;

        const onDown = (e: PointerEvent) => {
            try { cv.setPointerCapture(e.pointerId); } catch {}
            pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
            moved = 0;
            tapThresh = e.pointerType === "touch" ? 18 : 8;
            tapRadius = e.pointerType === "touch" ? 28 : 20;
            downXY = { x: e.clientX, y: e.clientY };
            if (pts.size === 2) {
                const [a, b] = [...pts.values()];
                pinch = { d: Math.hypot(a.x - b.x, a.y - b.y), k: viewRef.current.k };
            }
        };
        const onMove = (e: PointerEvent) => {
            const p = pts.get(e.pointerId);
            if (!p) {
                // hover (desktop, no button held) + cursor crosshair/coords readout
                const r = cv.getBoundingClientRect();
                const mx = e.clientX - r.left;
                const my = e.clientY - r.top;
                hoverRef.current = hit(mx, my);
                if (desktopFX && e.pointerType === "mouse") mouse = { mx, my };
                scheduleDraw();
                return;
            }
            mouse = null; // dragging — hide the crosshair (prototype)
            const dx = e.clientX - p.x;
            const dy = e.clientY - p.y;
            moved += Math.abs(dx) + Math.abs(dy);
            p.x = e.clientX;
            p.y = e.clientY;
            const V = viewRef.current;
            if (pts.size === 2 && pinch) {
                const [a, b] = [...pts.values()];
                const nd = Math.hypot(a.x - b.x, a.y - b.y);
                const r = cv.getBoundingClientRect();
                zoomViewAt(V, (a.x + b.x) / 2 - r.left, (a.y + b.y) / 2 - r.top, pinch.k * (nd / pinch.d));
            } else if (pts.size === 1) {
                V.x += dx;
                V.y += dy;
            }
            scheduleDraw();
        };
        const onUp = (e: PointerEvent) => {
            const wasTap = moved < tapThresh && pts.size === 1;
            pts.delete(e.pointerId);
            if (pts.size < 2) pinch = null;
            if (wasTap && downXY) {
                const r = cv.getBoundingClientRect();
                const h2 = hit(downXY.x - r.left, downXY.y - r.top, tapRadius);
                if (h2) openPoint(h2);
            }
            scheduleDraw();
        };
        const onCancel = (e: PointerEvent) => {
            pts.delete(e.pointerId);
            if (pts.size < 2) pinch = null;
        };
        const onWheel = (e: WheelEvent) => {
            e.preventDefault();
            const V = viewRef.current;
            const r = cv.getBoundingClientRect();
            zoomViewAt(V, e.clientX - r.left, e.clientY - r.top, V.k * (e.deltaY < 0 ? 1.15 : 1 / 1.15));
            scheduleDraw();
        };

        const onLeave = () => {
            mouse = null;
            hoverRef.current = null;
            scheduleDraw();
        };

        cv.addEventListener("pointerdown", onDown);
        cv.addEventListener("pointermove", onMove);
        cv.addEventListener("pointerup", onUp);
        cv.addEventListener("pointercancel", onCancel);
        cv.addEventListener("pointerleave", onLeave);
        cv.addEventListener("wheel", onWheel, { passive: false });

        return () => {
            cancelAnimationFrame(raf);
            resize.disconnect();
            cv.removeEventListener("pointerdown", onDown);
            cv.removeEventListener("pointermove", onMove);
            cv.removeEventListener("pointerup", onUp);
            cv.removeEventListener("pointercancel", onCancel);
            cv.removeEventListener("pointerleave", onLeave);
            cv.removeEventListener("wheel", onWheel);
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [data]);

    const zoomBy = (factor: number) => {
        const cv = canvasRef.current;
        if (cv) {
            zoomViewAt(viewRef.current, cv.clientWidth / 2, cv.clientHeight * 0.4, viewRef.current.k * factor);
            drawNowRef.current?.();
        }
    };

    if (isLoading) {
        return (
            <div className="space-y-5 pt-6">
                <YouHubTabs />
                <div className="flex items-center justify-center py-24 font-mono text-xs uppercase tracking-widest text-fg-3">
                    {t("ui.loading")}
                </div>
            </div>
        );
    }
    if (isError && !data) {
        return (
            <div className="space-y-5 pt-6">
                <YouHubTabs />
                <AcidError onRetry={() => refetch()} />
            </div>
        );
    }
    if (!data || data.points.length === 0) {
        return (
            <div className="space-y-5 pt-6">
                <YouHubTabs />
                <div className="py-16">
                    <div className="mx-auto max-w-md border border-border-2 bg-bg-2 p-8 text-center">
                        <p className="font-display text-4xl text-primary">◐</p>
                        <h1 className="mt-4 font-display text-2xl uppercase tracking-tight text-fg">{t("ui.vector_space")}</h1>
                        <p className="mt-3 text-xs uppercase tracking-widest text-fg-3">
                            {t("ui.space_rate_hint")}
                        </p>
                    </div>
                </div>
            </div>
        );
    }

    return (
        <div className="space-y-4 pt-6">
            <YouHubTabs />
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-[1fr_300px]">
            {/* canvas */}
            <div
                ref={wrapRef}
                className="relative h-[52dvh] min-h-[380px] overflow-hidden border border-border-2 bg-bg lg:h-[calc(100vh-196px)]"
            >
                <canvas ref={canvasRef} role="img" aria-label={t("aria.space_canvas")} className="size-full" />
                {/* HUD */}
                <div className="pointer-events-none absolute left-3 right-14 top-3">
                    <h1 className="font-display text-sm uppercase tracking-tight text-fg">{t("space2.title")}</h1>
                    <div className="mt-0.5 font-mono text-[10px] uppercase tracking-[0.15em] text-fg-3">
                        {t("space2.hud").replace("{n}", data.total.toLocaleString(language)).replace("{m}", String(data.clusters.length))}
                    </div>
                </div>
                {/* zoom */}
                <div className="absolute right-3 top-3 flex flex-col border border-border-2 bg-bg/85">
                    {[
                        { k: "+", fn: () => zoomBy(1.4), label: t("aria.zoom_in") },
                        { k: "−", fn: () => zoomBy(1 / 1.4), label: t("aria.zoom_out") },
                        { k: "◱", fn: () => flyToCluster(null), label: t("aria.zoom_fit") },
                    ].map((b, i) => (
                        <button
                            key={b.k}
                            onClick={b.fn}
                            aria-label={b.label}
                            className={cn(
                                "flex size-9 items-center justify-center font-display text-sm text-fg-2 transition-colors hover:text-primary",
                                i > 0 && "border-t border-border-2"
                            )}
                        >
                            {b.k}
                        </button>
                    ))}
                </div>
                {/* legend */}
                <div className="pointer-events-none absolute bottom-3 left-3 flex gap-3 font-mono text-[10px] uppercase tracking-[0.1em] text-fg-3">
                    <span className="flex items-center gap-1.5">
                        <span className="size-2 bg-fg-2" /> {t("space2.seen")}
                    </span>
                    <span className="flex items-center gap-1.5">
                        <span className="size-2 border border-fg-3" /> {t("space2.unseen")}
                    </span>
                    <span className="flex items-center gap-1.5">
                        <span className="size-2 rotate-45 bg-primary" /> {t("space2.you")}
                    </span>
                </div>
            </div>

            {/* sheet — cluster chips + nearest drawer */}
            <div className="space-y-3 lg:max-h-[calc(100vh-140px)] lg:overflow-y-auto lg:pr-1 lg:scrollbar-hide">
                <div className="flex flex-wrap gap-1.5">
                    <button
                        onClick={() => flyToCluster(null)}
                        aria-pressed={focusCluster == null}
                        className={cn(
                            "border px-2.5 py-1 font-mono text-[11px] uppercase tracking-[0.05em] transition-colors",
                            focusCluster == null
                                ? "border-primary bg-primary font-bold text-primary-ink"
                                : "border-border-2 text-fg-2 hover:border-fg-3"
                        )}
                    >
                        {t("space2.all_clusters")}
                    </button>
                    {data.clusters.map((c) => (
                        <button
                            key={c.id}
                            onClick={() => flyToCluster(c.id)}
                            aria-pressed={focusCluster === c.id}
                            title={`${data.points.filter((p) => p.cluster_id === c.id && p.seen).length}/${data.points.filter((p) => p.cluster_id === c.id).length} ${t("space2.seen")}`}
                            className={cn(
                                "border px-2.5 py-1 font-mono text-[11px] uppercase tracking-[0.05em] transition-colors",
                                focusCluster === c.id
                                    ? "border-primary bg-primary font-bold text-primary-ink"
                                    : "border-border-2 text-fg-2 hover:border-fg-3"
                            )}
                        >
                            #{c.id} · {c.name}
                        </button>
                    ))}
                </div>

                <div className="flex items-baseline justify-between border-b border-border-2 pb-1.5">
                    <span className="eyebrow">
                        {focusCluster != null ? `${t("space2.nearest_in")} #${focusCluster}` : t("space2.nearest_centroid")}
                    </span>
                    <span className="font-display text-[11px] text-fg-3">{nearest.length}</span>
                </div>
                <div className="space-y-0">
                    {nearest.map((p, i) => (
                        <button
                            key={p.tmdb_id}
                            onClick={() => openPoint(p)}
                            className={cn(
                                "group flex w-full items-center gap-3 py-2 text-left transition-colors hover:bg-bg-2",
                                i > 0 && "border-t border-dashed border-border"
                            )}
                        >
                            <div className="poster-art relative h-[42px] w-7 shrink-0 border border-border-2">
                                {p.poster_url && (
                                    <Image src={getTMDBImageUrl(p.poster_url, "w154")} alt="" fill sizes="28px" className="object-cover" />
                                )}
                                {roundedQ(p.q) !== null && (
                                    <span
                                        className={cn(
                                            "absolute inset-x-0 bottom-0 bg-black/85 text-center font-display text-[10px]",
                                            roundedQ(p.q)! >= 90 ? "text-primary" : "text-fg",
                                        )}
                                    >
                                        Q{roundedQ(p.q)}
                                    </span>
                                )}
                            </div>
                            <div className="min-w-0 flex-1">
                                <div className="truncate font-mono text-[11px] text-fg group-hover:text-primary">{p.title}</div>
                                <div className="font-mono text-[10px] text-fg-3">
                                    {[p.year, p.cluster_id != null ? `#${p.cluster_id}` : null, t("film.saved")].filter(Boolean).join(" · ")}
                                </div>
                            </div>
                        </button>
                    ))}
                    {nearest.length === 0 && (
                        <p className="py-3 font-mono text-[11px] leading-relaxed text-fg-3">{t("space2.empty")}</p>
                    )}
                </div>

                {/* calibration (desktop prototype .sp-cal — real actions only, no fake drift stats) */}
                <div className="space-y-2 border border-border-2 bg-bg-2 p-3">
                    <div className="eyebrow">{t("space2.calibration")}</div>
                    {/* Igual que en /you: "recalibrar" es re-subir el export, no
                        rehacer el alta — ?step=import salta al paso que importa. */}
                    <Link
                        href="/import?step=import"
                        className="block border border-border-2 px-2.5 py-2 font-mono text-[11px] uppercase tracking-[0.08em] text-fg-2 transition-colors hover:border-primary hover:text-primary"
                    >
                        {t("space2.recal")}
                    </Link>
                    <Link
                        href="/onboarding"
                        className="block border border-border-2 px-2.5 py-2 font-mono text-[11px] uppercase tracking-[0.08em] text-fg-2 transition-colors hover:border-primary hover:text-primary"
                    >
                        {t("space2.rate_more")}
                    </Link>
                </div>
            </div>
            </div>
        </div>
    );
}
