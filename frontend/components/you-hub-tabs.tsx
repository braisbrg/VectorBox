"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { BarChart3, Orbit, UserCircle, type LucideIcon } from "lucide-react";
import { isActive } from "@/components/shell/nav";
import { useLanguage } from "@/components/language-provider";
import { cn } from "@/lib/utils";

const HUB_TABS: { href: string; labelKey: string; icon: LucideIcon }[] = [
    { href: "/you", labelKey: "you_hub.overview", icon: UserCircle },
    { href: "/space", labelKey: "you_hub.map", icon: Orbit },
    { href: "/stats", labelKey: "you_hub.stats", icon: BarChart3 },
];

export function YouHubTabs({ className }: { className?: string }) {
    const pathname = usePathname();
    const { t } = useLanguage();

    return (
        <nav
            aria-label={t("sidebar.profile")}
            className={cn(
                "flex w-full overflow-x-auto border border-border-2 bg-bg-2 scrollbar-hide sm:w-fit",
                className
            )}
        >
            {HUB_TABS.map((tab) => {
                const Icon = tab.icon;
                const active = isActive(pathname, tab.href);
                return (
                    <Link
                        key={tab.href}
                        href={tab.href}
                        aria-current={active ? "page" : undefined}
                        className={cn(
                            "flex flex-1 shrink-0 items-center justify-center gap-2 border-r border-border-2 px-4 py-2.5 font-mono text-[11px] uppercase tracking-[0.08em] transition-colors last:border-r-0 sm:flex-initial",
                            active
                                ? "bg-primary font-bold text-primary-ink"
                                : "text-fg-2 hover:bg-bg-3 hover:text-fg"
                        )}
                    >
                        <Icon className="size-3.5 shrink-0" />
                        <span>{t(tab.labelKey)}</span>
                    </Link>
                );
            })}
        </nav>
    );
}
