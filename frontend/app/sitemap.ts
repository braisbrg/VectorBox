import type { MetadataRoute } from "next";

const SITE_URL = process.env.NEXT_PUBLIC_SITE_URL || "https://vectorbox.app";

export default function sitemap(): MetadataRoute.Sitemap {
    const now = new Date();
    const routes: { path: string; priority: number; changeFrequency: MetadataRoute.Sitemap[number]["changeFrequency"] }[] = [
        { path: "/", priority: 1.0, changeFrequency: "weekly" },
        { path: "/try/magic", priority: 0.9, changeFrequency: "weekly" },
        { path: "/try/mlt", priority: 0.9, changeFrequency: "weekly" },
        { path: "/try/group", priority: 0.7, changeFrequency: "monthly" },
        { path: "/explore", priority: 0.7, changeFrequency: "weekly" },
        { path: "/privacy", priority: 0.3, changeFrequency: "yearly" },
        { path: "/terms", priority: 0.3, changeFrequency: "yearly" },
    ];

    return routes.map((r) => ({
        url: `${SITE_URL}${r.path}`,
        lastModified: now,
        changeFrequency: r.changeFrequency,
        priority: r.priority,
    }));
}
