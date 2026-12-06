import { SpacePoint } from "@/lib/api";
import { accentRgba } from "@/lib/accent";

export const easeOutCubic = (t: number) => 1 - Math.pow(1 - t, 3);
export const clamp01 = (v: number) => (v < 0 ? 0 : v > 1 ? 1 : v);

export interface SpaceView {
    x: number;
    y: number;
    k: number;
}

export interface SpaceDrawContext {
    ctx: CanvasRenderingContext2D;
    model: Model;
    view: SpaceView;
    dpr: number;
    t: number;
    elapsed: number;
    accent: string;
    displayFont: string;
    desktopFX: boolean;
    reduceMotion: boolean;
    focusCluster: number | null;
    selectedId: number | null;
    hover: WorldPoint | null;
    mouse: { mx: number; my: number } | null;
}

export interface WorldPoint extends SpacePoint {
    wx: number;
    wy: number;
    d01: number;
}

export interface Ghost {
    wx: number;
    wy: number;
    seen: boolean;
    tw: number;
    d01: number;
}

export interface Model {
    pts: WorldPoint[];
    ghosts: Ghost[];
    hulls: { id: number; poly: [number, number][] }[];
    edges: [WorldPoint, WorldPoint, number][];
    clusters: { id: number; name: string; x: number; y: number; mine: number; total: number }[];
    cx: number;
    cy: number;
    w: number;
    h: number;
}

function convexHull(points: [number, number][]): [number, number][] {
    if (points.length < 3) return [];
    const p = [...points].sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    const cross = (o: [number, number], a: [number, number], b: [number, number]) =>
        (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
    const lower: [number, number][] = [];
    for (const pt of p) {
        while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], pt) <= 0) lower.pop();
        lower.push(pt);
    }
    const upper: [number, number][] = [];
    for (let i = p.length - 1; i >= 0; i--) {
        while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], p[i]) <= 0) upper.pop();
        upper.push(p[i]);
    }
    return [...lower.slice(0, -1), ...upper.slice(0, -1)];
}

function hashStr(s: string): number {
    let h = 0;
    for (let i = 0; i < s.length; i++) h = (Math.imul(h, 31) + s.charCodeAt(i)) | 0;
    return Math.abs(h);
}

export function buildModel(
    points: SpacePoint[],
    centroid: { x: number; y: number } | null,
    clusters: { id: number; name: string }[],
    w: number,
    h: number,
): Model {
    const pts: WorldPoint[] = points.map((p) => ({ ...p, wx: p.x * w, wy: p.y * h, d01: 0 }));
    const cx = (centroid?.x ?? 0.5) * w;
    const cy = (centroid?.y ?? 0.5) * h;
    let maxD = 1;
    const dists = pts.map((p) => {
        const d = Math.hypot(p.wx - cx, p.wy - cy);
        if (d > maxD) maxD = d;
        return d;
    });
    pts.forEach((p, idx) => {
        p.d01 = dists[idx] / maxD;
    });

    const edges: [WorldPoint, WorldPoint, number][] = [];
    const thresh = Math.pow(Math.min(w, h) * 0.09, 2);
    for (let i = 0; i < pts.length; i++) {
        let best = -1;
        let bd = Infinity;
        for (let j = 0; j < pts.length; j++) {
            if (i === j) continue;
            const d = (pts[i].wx - pts[j].wx) ** 2 + (pts[i].wy - pts[j].wy) ** 2;
            if (d < bd) {
                bd = d;
                best = j;
            }
        }
        if (best >= 0 && bd < thresh) edges.push([pts[i], pts[best], Math.max(pts[i].d01, pts[best].d01)]);
    }

    const clusterPos = clusters
        .map((c) => {
            const members = pts.filter((p) => p.cluster_id === c.id);
            if (!members.length) return null;
            return {
                id: c.id,
                name: c.name,
                x: members.reduce((s, p) => s + p.wx, 0) / members.length,
                y: members.reduce((s, p) => s + p.wy, 0) / members.length,
                mine: members.filter((p) => p.seen).length,
                total: members.length,
            };
        })
        .filter(Boolean) as Model["clusters"];

    const hulls = clusterPos
        .map((c) => ({
            id: c.id,
            poly: convexHull(pts.filter((p) => p.cluster_id === c.id).map((p) => [p.wx, p.wy] as [number, number])),
        }))
        .filter((h) => h.poly.length >= 3);

    const ghosts: Ghost[] = [];
    for (const c of clusterPos) {
        const n = 9 + (hashStr("g" + c.id) % 9);
        for (let i = 0; i < n; i++) {
            const hsh = hashStr("gh" + c.id + "·" + i * 31);
            const a = (hsh % 360) * (Math.PI / 180);
            const r = 10 + ((hsh >> 8) % 60);
            const gx = c.x + Math.cos(a) * r;
            const gy = c.y + Math.sin(a) * r * 0.8;
            if (gx > 8 && gx < w - 8 && gy > 8 && gy < h - 8) {
                ghosts.push({ wx: gx, wy: gy, seen: hsh % 3 > 0, tw: hsh % 5, d01: Math.hypot(gx - cx, gy - cy) / maxD });
            }
        }
    }

    return { pts, ghosts, hulls, edges, clusters: clusterPos, cx, cy, w, h };
}

const FG2 = "#9e9e9e";
const FG3 = "#808080";
const BORDER = "#292929";

export function drawSpaceFrame(s: SpaceDrawContext): void {
    const { ctx, model: M, view: V, dpr, t, elapsed, accent: P, displayFont, desktopFX, reduceMotion, focusCluster, selectedId, hover, mouse } = s;
    const { w, h, cx, cy } = M;
    const k = V.k;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    ctx.save();
    ctx.translate(V.x, V.y);
    ctx.scale(k, k);

    // Background grid & cluster halos
    ctx.strokeStyle = BORDER;
    ctx.lineWidth = 0.5 / k;
    ctx.globalAlpha = 0.5 * Math.min(1, t * 2);
    for (let x = -w; x < w * 2; x += 44) {
        ctx.beginPath(); ctx.moveTo(x, -h); ctx.lineTo(x, h * 2); ctx.stroke();
    }
    for (let y = -h; y < h * 2; y += 44) {
        ctx.beginPath(); ctx.moveTo(-w, y); ctx.lineTo(w * 2, y); ctx.stroke();
    }
    ctx.globalAlpha = 1;

    for (const c of M.clusters) {
        const g = ctx.createRadialGradient(c.x, c.y, 0, c.x, c.y, 64);
        g.addColorStop(0, accentRgba(P, (focusCluster === c.id ? 0.12 : 0.05) * t));
        g.addColorStop(1, accentRgba(P, 0));
        ctx.fillStyle = g;
        ctx.beginPath(); ctx.arc(c.x, c.y, 64, 0, Math.PI * 2); ctx.fill();
    }

    if (desktopFX) {
        ctx.setLineDash([6 / k, 5 / k]);
        for (const hull of M.hulls) {
            const hot = focusCluster === hull.id || hover?.cluster_id === hull.id;
            ctx.beginPath();
            hull.poly.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
            ctx.closePath();
            ctx.strokeStyle = hot ? P : FG3;
            ctx.globalAlpha = (hot ? 0.55 : 0.28) * t;
            ctx.lineWidth = 1 / k;
            ctx.stroke();
            if (hot) {
                ctx.fillStyle = P;
                ctx.globalAlpha = 0.03;
                ctx.fill();
            }
        }
        ctx.setLineDash([]);
        ctx.globalAlpha = 1;
    }

    ctx.strokeStyle = FG3;
    ctx.lineWidth = 0.6 / k;
    for (const [a, b, rank] of M.edges) {
        const ep = clamp01((t - 0.45 - rank * 0.15) / 0.4);
        if (ep <= 0) continue;
        ctx.globalAlpha = 0.15 * ep;
        ctx.beginPath(); ctx.moveTo(a.wx, a.wy); ctx.lineTo(b.wx, b.wy); ctx.stroke();
    }
    ctx.globalAlpha = 1;

    const gsz = (desktopFX ? 2.4 : 1.5) / Math.sqrt(k);
    ctx.fillStyle = FG3;
    for (const g of M.ghosts) {
        const gp = clamp01((t - g.d01 * 0.5) / 0.4);
        if (gp <= 0) continue;
        const shimmer = reduceMotion ? 0.26 : 0.15 + 0.14 * (0.5 + 0.5 * Math.sin(elapsed / 714 + g.wx * 0.137 + g.wy * 0.073));
        ctx.globalAlpha = shimmer * gp;
        if (g.seen) ctx.fillRect(g.wx - gsz / 2, g.wy - gsz / 2, gsz, gsz);
        else {
            ctx.strokeStyle = FG3;
            ctx.lineWidth = 0.7 / k;
            ctx.strokeRect(g.wx - gsz / 2, g.wy - gsz / 2, gsz, gsz);
        }
    }
    ctx.globalAlpha = 1;

    if (desktopFX && hover) {
        const near = M.pts
            .filter((q) => q.tmdb_id !== hover.tmdb_id)
            .map((q) => ({ q, d: Math.hypot(q.wx - hover.wx, q.wy - hover.wy) }))
            .sort((a, b) => a.d - b.d)
            .slice(0, 4);
        ctx.strokeStyle = P;
        ctx.lineWidth = 1 / k;
        for (const o of near) {
            ctx.setLineDash([4 / k, 3 / k]);
            ctx.globalAlpha = 0.75;
            ctx.beginPath(); ctx.moveTo(hover.wx, hover.wy); ctx.lineTo(o.q.wx, o.q.wy); ctx.stroke();
            ctx.setLineDash([]);
            ctx.globalAlpha = 1;
            ctx.fillStyle = P;
            ctx.font = `${8.5 / k}px ${displayFont}`;
            ctx.textAlign = "center";
            ctx.fillText(`d ${(o.d / Math.min(w, h)).toFixed(2)}`, (hover.wx + o.q.wx) / 2, (hover.wy + o.q.wy) / 2 - 4 / k);
        }
        ctx.textAlign = "left";
        ctx.globalAlpha = 1;
    }

    M.pts.forEach((p, i) => {
        const pp = clamp01((t - p.d01 * 0.5) / 0.4);
        if (pp <= 0) return;
        const sc = easeOutCubic(pp);
        let px = p.wx;
        let py = p.wy;
        if (desktopFX && t < 1) {
            const stag = ((hashStr(p.tmdb_id + "fly") % 100) / 100) * 0.4;
            const fe = easeOutCubic(clamp01((t - stag) / 0.6));
            px = cx + (p.wx - cx) * fe;
            py = cy + (p.wy - cy) * fe;
        }
        const dim = focusCluster != null && p.cluster_id !== focusCluster;
        const sel = selectedId === p.tmdb_id;
        const hov = hover?.tmdb_id === p.tmdb_id;
        const aMul = t >= 1 && !reduceMotion && !p.seen && i % 7 === 0 ? 0.5 + 0.5 * (0.5 + 0.5 * Math.sin(elapsed / 520 + i)) : 1;
        const hs = ((p.seen ? 2.4 : 1.7) * sc) / Math.sqrt(k);
        if (desktopFX && (sel || hov)) {
            ctx.shadowColor = P;
            ctx.shadowBlur = 11;
        }
        ctx.globalAlpha = (dim ? 0.22 : p.seen ? 1 : 0.55) * pp * aMul;
        if (p.seen) {
            ctx.fillStyle = sel || hov ? P : FG2;
            ctx.fillRect(px - hs, py - hs, hs * 2, hs * 2);
        } else {
            ctx.strokeStyle = sel || hov ? P : FG3;
            ctx.lineWidth = 0.8 / k;
            ctx.strokeRect(px - hs, py - hs, hs * 2, hs * 2);
        }
        ctx.shadowBlur = 0;
        if (sel || hov) {
            ctx.strokeStyle = P;
            ctx.lineWidth = 1.2 / k;
            ctx.globalAlpha = 0.9;
            ctx.strokeRect(px - hs * 2.4, py - hs * 2.4, hs * 4.8, hs * 4.8);
        }
        ctx.globalAlpha = 1;
    });

    if (hover) {
        ctx.font = `${10 / k}px ${displayFont}`;
        ctx.fillStyle = P;
        ctx.fillText(`${hover.title}${hover.year ? ` · ${hover.year}` : ""}`, hover.wx + 8 / k, hover.wy - 8 / k);
    }

    ctx.textAlign = "center";
    ctx.font = `${(desktopFX ? 10.5 : 9) / k}px ${displayFont}`;
    for (const c of M.clusters) {
        const hot = focusCluster === c.id || (desktopFX && hover?.cluster_id === c.id);
        if (!desktopFX && !hot && k < 1.3) continue;
        ctx.fillStyle = hot ? P : FG3;
        ctx.globalAlpha = (hot ? 1 : desktopFX ? 0.85 : 0.7) * t;
        ctx.fillText(desktopFX ? `${c.id} · ${c.name.toLowerCase()}` : `#${c.id}`, c.x, c.y - (desktopFX ? 78 : 66) / k);
        if (desktopFX) {
            ctx.strokeStyle = ctx.fillStyle;
            ctx.globalAlpha = (hot ? 0.6 : 0.3) * t;
            ctx.lineWidth = 1 / k;
            ctx.beginPath(); ctx.moveTo(c.x, c.y - 72 / k); ctx.lineTo(c.x, c.y - 56 / k); ctx.stroke();
        }
    }
    ctx.globalAlpha = 1;
    ctx.textAlign = "left";

    const cp = clamp01((t - 0.55) / 0.45);
    if (cp > 0) {
        const ce = easeOutCubic(cp);
        ctx.strokeStyle = P;
        ctx.lineWidth = 1 / k;
        if (desktopFX) {
            ctx.globalAlpha = 0.1 * ce;
            ctx.beginPath(); ctx.moveTo(-w, cy); ctx.lineTo(w * 2, cy); ctx.stroke();
            ctx.beginPath(); ctx.moveTo(cx, -h); ctx.lineTo(cx, h * 2); ctx.stroke();
            if (reduceMotion) {
                ctx.globalAlpha = 0.35 * ce;
                ctx.beginPath(); ctx.arc(cx, cy, 26 / Math.sqrt(k), 0, Math.PI * 2); ctx.stroke();
            } else {
                for (const off of [0, 1.3]) {
                    const ph = ((elapsed / 1000 + off) % 2.6) / 2.6;
                    ctx.globalAlpha = (1 - ph) * 0.45 * ce;
                    ctx.beginPath(); ctx.arc(cx, cy, (10 + ph * 52) / Math.sqrt(k), 0, Math.PI * 2); ctx.stroke();
                }
            }
        } else {
            const breath = t >= 1 && !reduceMotion ? Math.sin(elapsed / 700) : 0;
            ctx.globalAlpha = 0.4 * ce;
            ctx.beginPath(); ctx.arc(cx, cy, (16 * ce) / Math.sqrt(k), 0, Math.PI * 2); ctx.stroke();
            ctx.globalAlpha = (0.18 + breath * 0.07) * ce;
            ctx.beginPath(); ctx.arc(cx, cy, ((30 + breath * 3) * ce) / Math.sqrt(k), 0, Math.PI * 2); ctx.stroke();
        }
        ctx.globalAlpha = 1;
        const ds = ((desktopFX ? 3.5 : 4.5) * ce) / Math.sqrt(k);
        ctx.save();
        ctx.translate(cx, cy);
        ctx.rotate(Math.PI / 4 + (desktopFX && !reduceMotion ? (elapsed / 1000) * 0.35 : 0));
        ctx.shadowColor = P;
        ctx.shadowBlur = desktopFX ? 14 : 12;
        ctx.fillStyle = P;
        ctx.fillRect(-ds, -ds, ds * 2, ds * 2);
        ctx.restore();
        ctx.shadowBlur = 0;
        const la = clamp01((t - 0.9) / 0.1);
        if (la > 0) {
            ctx.globalAlpha = la;
            ctx.fillStyle = P;
            ctx.font = `${11 / k}px ${displayFont}`;
            ctx.fillText("YOU", cx + 12 / k, cy + 4 / k);
            ctx.globalAlpha = 1;
        }
    }
    ctx.restore();

    if (!desktopFX) return;
    const vg = ctx.createRadialGradient(w / 2, h / 2, Math.min(w, h) * 0.38, w / 2, h / 2, Math.max(w, h) * 0.78);
    vg.addColorStop(0, "rgba(0,0,0,0)");
    vg.addColorStop(1, "rgba(0,0,0,0.5)");
    ctx.fillStyle = vg;
    ctx.fillRect(0, 0, w, h);
    ctx.strokeStyle = FG3;
    ctx.globalAlpha = 0.7;
    ctx.lineWidth = 1;
    for (const [x, y, sx, sy] of [[9, 9, 1, 1], [w - 9, 9, -1, 1], [9, h - 9, 1, -1], [w - 9, h - 9, -1, -1]] as const) {
        ctx.beginPath(); ctx.moveTo(x, y + 16 * sy); ctx.lineTo(x, y); ctx.lineTo(x + 16 * sx, y); ctx.stroke();
    }
    ctx.globalAlpha = 1;
    if (mouse) {
        ctx.strokeStyle = P;
        ctx.globalAlpha = 0.08;
        ctx.beginPath(); ctx.moveTo(mouse.mx, 0); ctx.lineTo(mouse.mx, h); ctx.stroke();
        ctx.beginPath(); ctx.moveTo(0, mouse.my); ctx.lineTo(w, mouse.my); ctx.stroke();
        const wx = ((mouse.mx - V.x) / V.k - w / 2) / (w / 2);
        const wy = -((mouse.my - V.y) / V.k - h / 2) / (h / 2);
        ctx.globalAlpha = 0.75;
        ctx.fillStyle = FG3;
        ctx.font = `9px ${displayFont}`;
        ctx.fillText(`${wx.toFixed(3)} , ${wy.toFixed(3)}`, Math.min(mouse.mx + 12, w - 92), Math.min(mouse.my + 20, h - 12));
        ctx.globalAlpha = 1;
    }
}
