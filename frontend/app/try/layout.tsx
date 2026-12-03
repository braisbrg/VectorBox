"use client";

import Link from "next/link";
import { Wordmark } from "@/components/ui/wordmark";
import { LanguageToggle } from "@/components/language-toggle";
import { useLanguage } from "@/components/language-provider";

// Public /try/* shell (handoff pre-login route map): guest features share a
// topbar with a persistent "create account →" CTA. No auth, no app shell.
export default function TryLayout({ children }: { children: React.ReactNode }) {
    const { t } = useLanguage();
    return (
        <div className="min-h-screen bg-bg text-fg">
            <header className="flex h-[54px] items-center justify-between gap-3 border-b border-border-2 bg-bg px-4 sm:px-5">
                <Link href="/" className="shrink-0 font-display text-base uppercase tracking-tight">
                    <Wordmark />
                </Link>
                <div className="flex items-center gap-2 sm:gap-3">
                    <span className="hidden font-mono text-[10px] uppercase tracking-[0.1em] text-fg-3 md:inline">
                        {t("try.guest_mode")}
                    </span>
                    {/* Toggle and sign-in hidden on phones: the header measured 474px
                        at 375 in Spanish. The language persists from the landing (its
                        cookie), and the register page links to sign-in. */}
                    <div className="hidden sm:block">
                        <LanguageToggle />
                    </div>
                    <Link
                        href="/login"
                        className="hidden border border-border-2 px-3 py-1.5 font-mono text-[10px] uppercase tracking-[0.1em] text-fg-2 transition-colors hover:border-primary hover:text-primary sm:inline-block"
                    >
                        {t("explore.signin")}
                    </Link>
                    <Link
                        href="/register"
                        className="whitespace-nowrap bg-primary px-3 py-1.5 font-display text-[10px] font-bold uppercase tracking-[0.1em] text-primary-ink"
                    >
                        {t("explore.create")}
                    </Link>
                </div>
            </header>
            <main className="container mx-auto px-4 pb-16">{children}</main>
        </div>
    );
}
