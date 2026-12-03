"use client";

import { MagicBox } from "@/components/magic-box";
import { useLanguage } from "@/components/language-provider";

// Guest magic box — guests go through /search/try (140 chars, 5/min per IP);
// /search/natural requires an account.
export default function TryMagicPage() {
    const { t } = useLanguage();
    return (
        <div className="mx-auto max-w-[760px] pt-6">
            <h1 className="mb-1 font-display text-2xl uppercase tracking-[-0.02em] text-fg">{t("try.mb_title")}</h1>
            <p className="tiny mb-4">{t("try.mb_sub")}</p>
            <MagicBox embedded />
        </div>
    );
}
