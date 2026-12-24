"use client";

import { useSyncExternalStore } from "react";

const QUERY = "(min-width: 64rem)";

const subscribe = (onChange: () => void) => {
    const mq = window.matchMedia(QUERY);
    mq.addEventListener("change", onChange);
    return () => mq.removeEventListener("change", onChange);
};

/** Tailwind's `lg`, for what CSS alone cannot switch. False on the server. */
export const useIsDesktop = () =>
    useSyncExternalStore(subscribe, () => window.matchMedia(QUERY).matches, () => false);
