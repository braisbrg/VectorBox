"use client";

import { useEffect, useState } from "react";
import { Wordmark } from "@/components/ui/wordmark";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { LogOut, PanelLeftClose, PanelLeftOpen, UserCircle, RotateCw } from "lucide-react";
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { useUser } from "@clerk/nextjs";
import { AppTooltip } from "@/components/info-tooltip";
import { useLanguage } from "@/components/language-provider";
import { LanguageToggle } from "@/components/language-toggle";
import { syncRSS, getRssSyncStatus } from "@/lib/api";
import { useVectorboxLogout } from "@/hooks/useVectorboxLogout";
import { PRIMARY_NAV, SETTINGS_NAV, navLabel, isActive, isNavItemActive } from "@/components/shell/nav";
import { agoLabel, cn } from "@/lib/utils";

interface SidebarProps {
    collapsed: boolean;
    onToggleCollapse: () => void;
    letterboxdUsername?: string;
}

// Every icon sits on the axis of the collapsed bar, open or closed: folding only covers the names and nothing moves sideways.
const ROW = "flex w-full items-center gap-2.5 overflow-hidden whitespace-nowrap border-l-[3px] pl-[12px] font-mono text-xs lowercase transition-colors";
const labelClass = (collapsed: boolean) => cn("transition-opacity duration-150", collapsed && "opacity-0");

export function Sidebar({ collapsed, onToggleCollapse, letterboxdUsername }: SidebarProps) {
    const pathname = usePathname();
    const { t } = useLanguage();
    const handleLogout = useVectorboxLogout();
    const { user: clerkUser } = useUser();
    const displayName = clerkUser?.username || clerkUser?.firstName || clerkUser?.fullName || "User";

    return (
        <aside
            style={{ width: collapsed ? 56 : 184 }}
            className="fixed left-0 top-0 z-50 hidden h-screen flex-col border-r border-border-2 bg-bg transition-[width] duration-200 ease-out lg:flex"
        >
            <Link
                href="/feed"
                aria-label="VectorBox"
                className="flex h-[60px] shrink-0 items-center overflow-hidden whitespace-nowrap border-b border-border-2 pl-[21px] font-display text-[15px] uppercase tracking-tight"
            >
                <Wordmark markOnly={collapsed} />
            </Link>

            {/* Primary nav */}
            <nav className="flex-1 space-y-1 overflow-y-auto px-2 py-4 scrollbar-hide">
                {PRIMARY_NAV.map((item) => {
                    const Icon = item.icon;
                    const active = isNavItemActive(pathname, item.href);
                    return (
                        <Link
                            key={item.href}
                            href={item.href}
                            title={collapsed ? navLabel(t, item) : undefined}
                            className={cn(
                                ROW,
                                "py-2.5",
                                active
                                    ? "border-primary bg-bg-3 text-fg"
                                    : "border-transparent text-fg-2 hover:bg-bg-3"
                            )}
                        >
                            <Icon className={cn("size-4 shrink-0", active ? "text-primary" : "text-fg-3")} />
                            <span className={labelClass(collapsed)}>{navLabel(t, item)}</span>
                        </Link>
                    );
                })}
            </nav>

            {/* Foot — RSS indicator · settings · account · lang · legal · fold */}
            <div className="space-y-3 border-t border-border-2 p-2">
                <RssIndicator collapsed={collapsed} letterboxdUsername={letterboxdUsername} />

                <Link
                    href={SETTINGS_NAV.href}
                    title={collapsed ? navLabel(t, SETTINGS_NAV) : undefined}
                    className={cn(
                        ROW,
                        "py-2",
                        isActive(pathname, SETTINGS_NAV.href)
                            ? "border-primary bg-bg-3 text-fg"
                            : "border-transparent text-fg-3 hover:bg-bg-3 hover:text-fg"
                    )}
                >
                    <SETTINGS_NAV.icon className={cn("size-4 shrink-0", isActive(pathname, SETTINGS_NAV.href) ? "text-primary" : "text-fg-3")} />
                    <span className={labelClass(collapsed)}>{navLabel(t, SETTINGS_NAV)}</span>
                </Link>

                <DropdownMenu.Root>
                    <DropdownMenu.Trigger asChild>
                        <button aria-label={displayName} className="flex w-full items-center gap-2 overflow-hidden whitespace-nowrap border border-border-2 bg-bg-2 py-2 pl-[17px] pr-2.5 text-xs text-fg-2 outline-none transition-colors hover:border-primary/50 hover:text-primary focus-visible:border-primary focus-visible:text-primary">
                            <span className="size-2 shrink-0 bg-primary" />
                            <span className={cn("truncate font-mono uppercase tracking-wider", labelClass(collapsed))}>{displayName}</span>
                        </button>
                    </DropdownMenu.Trigger>
                    <DropdownMenu.Portal>
                        <DropdownMenu.Content
                            className="z-40 min-w-[160px] border border-border-2 bg-bg p-1 shadow-acid"
                            side="right"
                            align="end"
                            sideOffset={10}
                        >
                            <DropdownMenu.Item asChild>
                                <Link
                                    href="/you"
                                    className="flex cursor-pointer items-center gap-2 px-3 py-2 font-mono text-xs uppercase tracking-wider text-fg-2 outline-none transition-colors hover:bg-primary hover:text-primary-ink focus-visible:bg-primary focus-visible:text-primary-ink"
                                >
                                    <UserCircle className="size-4" />
                                    {navLabel(t, { ...SETTINGS_NAV, key: "sidebar.profile" })}
                                </Link>
                            </DropdownMenu.Item>
                            <DropdownMenu.Separator className="my-1 h-px bg-border-2" />
                            <DropdownMenu.Item
                                className="flex cursor-pointer items-center gap-2 px-3 py-2 font-mono text-xs uppercase tracking-wider text-danger outline-none transition-colors hover:bg-danger hover:text-bg focus-visible:bg-danger focus-visible:text-bg"
                                onClick={handleLogout}
                            >
                                <LogOut className="size-4" />
                                {t("app.logout")}
                            </DropdownMenu.Item>
                        </DropdownMenu.Content>
                    </DropdownMenu.Portal>
                </DropdownMenu.Root>

                <div className={cn("flex items-center pt-1", collapsed ? "flex-col gap-3" : "justify-between")}>
                    <LanguageToggle isCollapsed={collapsed} />
                    <AppTooltip isCollapsed={collapsed} />
                </div>

                {!collapsed && (
                    <div className="flex items-center justify-center gap-2 pt-1">
                        <Link href="/privacy" className="text-[11px] uppercase tracking-wider text-fg-3 hover:text-primary">
                            {t("ui.privacy")}
                        </Link>
                        <span className="text-[11px] text-border-2">·</span>
                        <Link href="/terms" className="text-[11px] uppercase tracking-wider text-fg-3 hover:text-primary">
                            {t("ui.terms")}
                        </Link>
                    </div>
                )}

                {/* Last on purpose: the foot hangs from the bottom, so the button stays under the pointer in both states. */}
                <button
                    type="button"
                    onClick={onToggleCollapse}
                    aria-expanded={!collapsed}
                    title={collapsed ? t("aria.expand_sidebar") : undefined}
                    className={cn(ROW, "border-transparent py-2 text-fg-3 hover:bg-bg-3 hover:text-fg")}
                >
                    {collapsed ? <PanelLeftOpen className="size-4 shrink-0" /> : <PanelLeftClose className="size-4 shrink-0" />}
                    <span className={labelClass(collapsed)}>{t(collapsed ? "aria.expand_sidebar" : "aria.collapse_sidebar")}</span>
                </button>
            </div>
        </aside>
    );
}

function RssIndicator({ collapsed, letterboxdUsername }: { collapsed: boolean; letterboxdUsername?: string }) {
    const { t } = useLanguage();
    const [syncing, setSyncing] = useState(false);
    const [lastSync, setLastSync] = useState<string | null>(null);

    useEffect(() => {
        setLastSync(localStorage.getItem("vb_last_rss_sync"));
    }, []);

    if (!letterboxdUsername) return null;

    const doSync = async () => {
        if (syncing) return;
        setSyncing(true);
        try {
            await syncRSS(letterboxdUsername);
            // Keep spinning until the background sync clears its in-progress flag
            // (so the button doesn't lie "synced" the instant the task is queued).
            const deadline = Date.now() + 5 * 60 * 1000;
            while (Date.now() < deadline) {
                await new Promise((r) => setTimeout(r, 2500));
                try {
                    const { syncing: still } = await getRssSyncStatus();
                    if (!still) break;
                } catch {
                    break;
                }
            }
            const now = new Date().toISOString();
            localStorage.setItem("vb_last_rss_sync", now);
            setLastSync(now);
        } catch (e) {
            console.error("RSS sync failed", e);
        } finally {
            setSyncing(false);
        }
    };

    return (
        <button
            onClick={doSync}
            title={collapsed ? t("ui.rss_sync") : undefined}
            aria-label={t("ui.rss_sync")}
            className={cn(
                "flex w-full items-center gap-2 overflow-hidden whitespace-nowrap py-1.5 pl-[19px] pr-2.5 text-[11px] uppercase tracking-wider text-fg-3 transition-colors hover:text-primary",
            )}
        >
            <span className={cn("size-1.5 shrink-0 bg-primary", !syncing && "animate-pulse")} />
            <span className={cn("flex-1 truncate text-left", labelClass(collapsed))}>
                RSS · {syncing ? t("ui.rss_syncing") : lastSync ? `${t("ui.rss_synced")} ${agoLabel(new Date(lastSync).getTime(), t)}` : t("ui.rss_tap")}
            </span>
            {!collapsed && <RotateCw className={cn("size-3 shrink-0", syncing && "animate-spin")} />}
        </button>
    );
}
