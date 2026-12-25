"use client";

import { useLanguage } from "@/components/language-provider";

/** Letterboxd's scale. The left half of a star is a half; from the keyboard, pressing the same star again takes the half off. */
export function StarRating({ value, onRate }: { value: number | null; onRate: (rating: number) => void }) {
    const { t, language } = useLanguage();
    const rating = value ?? 0;
    return (
        <div className="flex items-center justify-between">
            <div className="flex">
                {[1, 2, 3, 4, 5].map((n) => (
                    <button
                        key={n}
                        type="button"
                        aria-label={t("dossier.star").replace("{n}", String(n))}
                        aria-pressed={Math.ceil(rating) === n}
                        onClick={(e) => {
                            const box = e.currentTarget.getBoundingClientRect();
                            const half = e.detail > 0 ? e.clientX - box.left < box.width / 2 : rating === n;
                            onRate(half ? n - 0.5 : n);
                        }}
                        className="relative size-[32px] text-[25px] leading-[32px] text-fg-3/75 transition-colors hover:text-fg-2"
                    >
                        <span aria-hidden>★</span>
                        <span aria-hidden className="absolute inset-y-0 left-0 overflow-hidden text-primary" style={{ width: `${Math.min(1, Math.max(0, rating - n + 1)) * 100}%` }}>
                            <span className="block w-[32px]">★</span>
                        </span>
                    </button>
                ))}
            </div>
            <b role="status" className="font-display text-base font-normal text-primary">{value != null && `${value.toLocaleString(language)}★`}</b>
        </div>
    );
}
