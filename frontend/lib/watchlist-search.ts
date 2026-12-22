import type { WatchlistIndexItem } from "@/lib/api";

export interface WatchlistClientFilterState {
    streaming: number[];
    runtimeMax?: number;
    yearMin?: number;
    yearMax?: number;
    minRating?: number;
    genre?: string;
}

function fold(text: string | null | undefined): string {
    if (!text) return "";
    return text
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .toLowerCase();
}

function matchesFilters(item: WatchlistIndexItem, filters: WatchlistClientFilterState): boolean {
    if (filters.runtimeMax != null && (item.runtime == null || item.runtime <= 0 || item.runtime > filters.runtimeMax)) {
        return false;
    }
    if (filters.yearMin != null && (item.year == null || item.year < filters.yearMin)) {
        return false;
    }
    if (filters.yearMax != null && (item.year == null || item.year > filters.yearMax)) {
        return false;
    }
    if (filters.minRating != null && (item.vectorbox_score == null || item.vectorbox_score < filters.minRating)) {
        return false;
    }
    if (filters.genre) {
        const wanted = fold(filters.genre);
        if (!item.genres.some((g) => fold(g) === wanted)) {
            return false;
        }
    }
    if (filters.streaming.length > 0) {
        const onService = item.streaming_provider_ids.some((pid) => filters.streaming.includes(pid));
        if (!onService) return false;
    }
    return true;
}

// Folding the whole list on every keystroke is the slow part, so keep it per item.
const foldedCache = new WeakMap<WatchlistIndexItem, ReturnType<typeof foldItem>>();

function foldItem(item: WatchlistIndexItem) {
    const title = fold(item.title);
    const titleEs = fold(item.title_es);
    const directors = fold(item.directors.join(" "));
    const genres = fold(item.genres.join(" "));
    const yearStr = item.year ? String(item.year) : "";
    const haystack = `${title} ${titleEs} ${directors} ${genres} ${yearStr} ${fold(item.overview)} ${fold(item.overview_es)}`;
    return { title, titleEs, directors, genres, yearStr, haystack };
}

function scoreItem(item: WatchlistIndexItem, fullQuery: string, tokens: string[]): number {
    let folded = foldedCache.get(item);
    if (!folded) {
        folded = foldItem(item);
        foldedCache.set(item, folded);
    }
    const { title, titleEs, directors, genres, yearStr, haystack } = folded;
    for (const tok of tokens) {
        if (!haystack.includes(tok)) {
            return 0;
        }
    }

    let score = 10;
    if (title === fullQuery || titleEs === fullQuery) score += 120;
    else if (title.startsWith(fullQuery) || titleEs.startsWith(fullQuery)) score += 70;
    else if (title.includes(fullQuery) || titleEs.includes(fullQuery)) score += 45;

    for (const tok of tokens) {
        if (title.includes(tok) || titleEs.includes(tok)) score += 25;
        else if (directors.includes(tok)) score += 20;
        else if (genres.includes(tok) || yearStr === tok) score += 14;
        else score += 6;
    }
    return score;
}

/** Synchronously filter and rank cached watchlist items by accent-folded query tokens & active filters. */
export function filterAndRankWatchlist(
    items: WatchlistIndexItem[],
    query: string,
    filters: WatchlistClientFilterState
): WatchlistIndexItem[] {
    const norm = fold(query).trim();
    const tokens = norm.split(/\s+/).filter(Boolean);
    const scored: { item: WatchlistIndexItem; score: number }[] = [];

    for (const item of items) {
        if (!matchesFilters(item, filters)) continue;
        if (tokens.length === 0) {
            scored.push({ item, score: 1 });
            continue;
        }
        const s = scoreItem(item, norm, tokens);
        if (s > 0) scored.push({ item, score: s });
    }

    scored.sort((a, b) => {
        if (b.score !== a.score) return b.score - a.score;
        return (b.item.vectorbox_score ?? 0) - (a.item.vectorbox_score ?? 0);
    });
    return scored.map((entry) => entry.item);
}
