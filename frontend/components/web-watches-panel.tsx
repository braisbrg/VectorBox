"use client";

/**
 * F-22 — Web Watches → Letterboxd export panel.
 */
import Image from "next/image";
import { useQuery } from "@tanstack/react-query";
import { Download, ExternalLink, Loader2 } from "lucide-react";
import { api, getLetterboxdUrl, getTMDBImageUrl } from "@/lib/api";
import { useLanguage } from "@/components/language-provider";
import { useShell } from "@/components/shell/shell-context";
import { localizedTitle } from "@/lib/utils";

interface WebWatch {
    tmdb_id: number;
    title: string;
    title_es: string | null;
    year: number | null;
    letterboxd_uri: string | null;
    poster_path: string | null;
}

export function WebWatchesPanel() {
    const { t, language } = useLanguage();
    const { look } = useShell();
    const { data, isLoading, error } = useQuery<WebWatch[]>({
        queryKey: ["web-watches"],
        queryFn: async () => {
            const { data } = await api.get<WebWatch[]>(
                "/api/recommendations/movies/watched-on-web",
            );
            return data;
        },
        staleTime: 60 * 1000,
    });

    if (isLoading) {
        return (
            <div className="border border-border p-4 font-mono">
                <h2 className="mb-2 text-xs text-fg-2">{t("web_watches.title")}</h2>
                <div className="flex items-center gap-2 text-sm text-fg-3">
                    <Loader2 className="size-4 animate-spin" /> {t("ui.loading")}
                </div>
            </div>
        );
    }

    if (error || !data) {
        return (
            <div className="border border-border p-4 font-mono">
                <h2 className="mb-2 text-xs text-fg-2">{t("web_watches.title")}</h2>
                <p className="text-xs text-danger">{t("web_watches.load_error")}</p>
            </div>
        );
    }

    if (data.length === 0) {
        return (
            <div className="border border-border p-4 font-mono">
                <h2 className="mb-2 text-xs text-fg-2">{t("web_watches.title")}</h2>
                <p className="text-xs text-fg-3">{t("web_watches.empty")}</p>
            </div>
        );
    }

    const summary =
        data.length === 1
            ? t("web_watches.count_one")
            : t("web_watches.count_many").replace("{n}", String(data.length));

    return (
        <div className="space-y-3 border border-border p-4 font-mono">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                    <h2 className="text-xs text-fg-2">{t("web_watches.title")}</h2>
                    <p className="mt-1 text-[11px] text-fg-3">{summary}</p>
                </div>
                <button
                    type="button"
                    onClick={async () => {
                        const res = await api.get(
                            "/api/recommendations/movies/watched-on-web.csv",
                            { responseType: "blob" },
                        );
                        const url = URL.createObjectURL(res.data);
                        const anchor = document.createElement("a");
                        anchor.href = url;
                        anchor.download = "vectorbox-watched.csv";
                        document.body.appendChild(anchor);
                        anchor.click();
                        anchor.remove();
                        URL.revokeObjectURL(url);
                    }}
                    className="inline-flex items-center gap-2 border border-primary/30 px-3 py-1.5 text-xs uppercase tracking-wider text-primary transition-colors hover:bg-primary/10"
                >
                    <Download className="size-3.5" />
                    Letterboxd CSV
                </button>
            </div>

            <p className="text-[11px] leading-relaxed text-fg-3">
                {t("web_watches.drop_pre")}{" "}
                <a
                    href="https://letterboxd.com/import/"
                    target="_blank"
                    rel="noopener noreferrer"
                    className="text-primary underline"
                >
                    letterboxd.com/import
                </a>{" "}
                {t("web_watches.drop_post")}
            </p>

            <ul className="max-h-80 divide-y divide-border overflow-y-auto">
                {data.map((film) => (
                    <li key={film.tmdb_id} className="flex items-center gap-3 py-2">
                        <button
                            type="button"
                            aria-haspopup="dialog"
                            onClick={() => look({ tmdb_id: film.tmdb_id, title: film.title, title_es: film.title_es, year: film.year, poster_url: film.poster_path })}
                            className="group flex min-w-0 flex-1 items-center gap-3 text-left"
                        >
                            {film.poster_path ? (
                                <Image
                                    src={getTMDBImageUrl(film.poster_path, "w92")}
                                    alt=""
                                    width={36}
                                    height={54}
                                    className="flex-shrink-0 border border-border transition-colors group-hover:border-primary"
                                />
                            ) : (
                                <span className="poster-art block h-[54px] w-9 flex-shrink-0 border border-border bg-bg-3 group-hover:border-primary" />
                            )}
                            <span className="block min-w-0 flex-1">
                                <span className="block truncate text-xs text-fg transition-colors group-hover:text-primary">{localizedTitle(film, language)}</span>
                                {film.year && <span className="block text-[11px] text-fg-3">{film.year}</span>}
                            </span>
                        </button>
                        {film.letterboxd_uri && (
                            <a
                                href={film.letterboxd_uri.startsWith("https://") ? film.letterboxd_uri : getLetterboxdUrl(film.tmdb_id)}
                                target="_blank"
                                rel="noopener noreferrer"
                                aria-label={t("aria.open_letterboxd")}
                                className="flex size-7 items-center justify-center text-fg-2 transition-colors hover:text-primary"
                                title={t("aria.open_letterboxd")}
                            >
                                <ExternalLink className="size-3.5" />
                            </a>
                        )}
                    </li>
                ))}
            </ul>
        </div>
    );
}
