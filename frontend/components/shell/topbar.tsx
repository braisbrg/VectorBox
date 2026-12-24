"use client";

import Link from "next/link";
import { useSyncExternalStore } from "react";
import { Sparkles } from "lucide-react";
import { Wordmark } from "@/components/ui/wordmark";
import { useUser } from "@clerk/nextjs";
import { openMagicBox } from "@/components/magic-box-modal";
import { useSuggestionKeys } from "@/hooks/useSuggestionKeys";
import { useLanguage } from "@/components/language-provider";
import { cn } from "@/lib/utils";

/** Two of today's sentences, each shown when the bar has room for it. */
const ROOM = ["@min-[820px]:block", "@min-[1080px]:block"];
const never = () => () => {};

/**
 * Phone: wordmark + avatar. Desktop: the Magic Box by its name, because the sidebar
 * already carries the mark and the profile. MagicBoxModal listens for the shortcut.
 */
export function ShellTopbar() {
    const { user } = useUser();
    const { t } = useLanguage();
    const suggestions = useSuggestionKeys();
    const apple = useSyncExternalStore(never, () => /Mac|iPhone|iPad/.test(navigator.userAgent), () => false);
    const initial = (user?.username || user?.firstName || "U").charAt(0).toUpperCase();

    return (
        <header className="sticky top-0 z-30 flex h-[60px] items-center justify-between border-b border-border-2 bg-bg px-4">
            <Link href="/feed" className="font-display text-xl uppercase tracking-tight lg:hidden">
                <Wordmark />
            </Link>
            <div className="@container hidden w-full border border-border-2 bg-bg-2 font-mono text-xs text-fg-3 transition-colors hover:border-primary lg:block">
                <div className="flex items-center gap-2 pr-3">
                    <button
                        onClick={() => openMagicBox()}
                        aria-keyshortcuts="Meta+K Control+K"
                        className="flex min-w-0 flex-1 items-center gap-3 px-3 py-2 text-left transition-colors hover:text-fg"
                    >
                        <Sparkles className="size-4 shrink-0 text-primary" />
                        <span className="shrink-0 font-display uppercase tracking-[0.08em] text-primary">{t("ui.magic_box")}</span>
                        <span className="truncate">{t("mb.topbar")}</span>
                    </button>
                    {suggestions.slice(0, ROOM.length).map((key, i) => (
                        <button
                            key={key}
                            onClick={() => openMagicBox(t(key))}
                            className={cn("hidden shrink-0 border border-border-2 px-2 py-0.5 text-[11px] text-fg-2 transition-colors hover:border-primary hover:text-primary", ROOM[i])}
                        >
                            “{t(key)}”
                        </button>
                    ))}
                    <kbd className="shrink-0 border border-border-2 bg-bg-3 px-1.5 py-0.5 font-display text-[10px] text-fg-2">{apple ? "⌘K" : "Ctrl K"}</kbd>
                </div>
            </div>
            <Link
                href="/you"
                aria-label={t("aria.profile")}
                className="flex size-9 items-center justify-center bg-primary font-display text-sm text-primary-ink transition-opacity hover:opacity-80 lg:hidden"
            >
                {initial}
            </Link>
        </header>
    );
}
