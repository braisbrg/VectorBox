"use client";

import { useCallback, useEffect, useState } from "react";

// A value at the extreme means "no filter".
export const YEAR_MIN_FLOOR = 1920;
export const YEAR_MAX_CEIL = new Date().getFullYear();
export const RUNTIME_CEIL = 240;

export interface SliderFilters {
    yearMin: number;
    yearMax: number;
    maxRuntime: number;
    minScore: number;
    genres: string[];
}

const NO_FILTERS: SliderFilters = {
    yearMin: YEAR_MIN_FLOOR,
    yearMax: YEAR_MAX_CEIL,
    maxRuntime: RUNTIME_CEIL,
    minScore: 0,
    genres: [],
};

// Persisted only while "remember filters" is on (the key's presence means on).
const SAVE_KEY = "vb_rail_filters";

/**
 * Slider + genre filters of the feed. The shell owns them: closing the filter panel
 * unmounts its form while the feed stays filtered, so state kept in the form reset
 * to "any" under results that were still filtered.
 */
export function useSliderFilters() {
    const [filters, setFilters] = useState<SliderFilters>(NO_FILTERS);
    const [remember, setRemember] = useState(false);

    useEffect(() => {
        const raw = localStorage.getItem(SAVE_KEY);
        if (!raw) return;
        try {
            const f = JSON.parse(raw);
            const num = (v: unknown, fallback: number) => (typeof v === "number" ? v : fallback);
            setFilters({
                yearMin: num(f.yearMin, YEAR_MIN_FLOOR),
                yearMax: num(f.yearMax, YEAR_MAX_CEIL),
                maxRuntime: num(f.maxRuntime, RUNTIME_CEIL),
                minScore: num(f.minScore, 0),
                genres: Array.isArray(f.genres) ? f.genres.filter((g: unknown) => typeof g === "string") : [],
            });
            setRemember(true);
        } catch { /* corrupt — ignore */ }
    }, []);

    useEffect(() => {
        if (!remember) return;
        // "Any" is saved as null: next January the ceiling moves and this year would become a filter.
        const yearMax = filters.yearMax < YEAR_MAX_CEIL ? filters.yearMax : null;
        localStorage.setItem(SAVE_KEY, JSON.stringify({ ...filters, yearMax }));
    }, [remember, filters]);

    const update = useCallback((patch: Partial<SliderFilters>) => setFilters((f) => ({ ...f, ...patch })), []);

    const toggleRemember = useCallback(() => {
        if (remember) localStorage.removeItem(SAVE_KEY);
        setRemember(!remember);
    }, [remember]);

    const reset = useCallback(() => {
        localStorage.removeItem(SAVE_KEY);
        setRemember(false);
        setFilters(NO_FILTERS);
    }, []);

    const activeCount =
        Number(filters.yearMin > YEAR_MIN_FLOOR) +
        Number(filters.yearMax < YEAR_MAX_CEIL) +
        Number(filters.maxRuntime < RUNTIME_CEIL) +
        Number(filters.minScore > 0) +
        filters.genres.length;

    return { filters, update, remember, toggleRemember, reset, activeCount };
}

export type SliderFiltersState = ReturnType<typeof useSliderFilters>;
