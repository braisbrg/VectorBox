"use client";

import Link from "next/link";
import { Search } from "lucide-react";
import { Wordmark } from "@/components/ui/wordmark";
import { useUser } from "@clerk/nextjs";
import { openMagicBox } from "@/components/magic-box-modal";
import { useLanguage } from "@/components/language-provider";

/**
 * Phone: wordmark + avatar. Desktop: one wide search bar, because the sidebar
 * already carries the mark and the profile. ⌘K is handled by MagicBoxModal.
 */
export function ShellTopbar() {
    const { user } = useUser();
    const { t } = useLanguage();
    const initial = (user?.username || user?.firstName || "U").charAt(0).toUpperCase();

    return (
        <header className="sticky top-0 z-30 flex h-[60px] items-center justify-between border-b border-border-2 bg-bg px-4">
            <Link href="/feed" className="font-display text-xl uppercase tracking-tight lg:hidden">
                <Wordmark />
            </Link>
            <button
                onClick={() => openMagicBox()}
                aria-label={t("ui.magic_box")}
                aria-keyshortcuts="Meta+K Control+K"
                className="hidden w-full items-center gap-3 border border-border-2 bg-bg-2 px-3 py-2 text-left font-mono text-xs text-fg-3 transition-colors hover:border-primary hover:text-fg lg:flex"
            >
                <Search className="size-4 shrink-0 text-primary" />
                <span className="flex-1 truncate">{t("mb.topbar")}</span>
                <kbd className="border border-border-2 bg-bg-3 px-1.5 py-0.5 font-display text-[10px] text-fg-2">⌘K</kbd>
            </button>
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
