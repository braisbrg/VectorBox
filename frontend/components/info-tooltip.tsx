"use client";

import { useState, useEffect, useRef, useCallback } from "react";
import { createPortal } from "react-dom";
import { Bookmark, Clapperboard, Info, Layers, Sparkles, UserCircle, Users, X, type LucideIcon } from "lucide-react";
import { useLanguage } from "@/components/language-provider";
import { useDialogA11y } from "@/hooks/useDialogA11y";

interface InfoTooltipProps {
    id: string;
    title: string;
    description: string;
    className?: string;
}

export function InfoTooltip({ id, title, description, className = "" }: InfoTooltipProps) {
    const [isOpen, setIsOpen] = useState(false);
    const { t } = useLanguage();
    const popoverRef = useRef<HTMLDivElement>(null);
    const close = useCallback(() => setIsOpen(false), []);

    useDialogA11y({ open: isOpen, onClose: close, containerRef: popoverRef });

    return (
        <div className={`relative inline-block ${className}`}>
            <button
                type="button"
                id={id}
                onClick={() => setIsOpen(!isOpen)}
                className="flex size-7 items-center justify-center text-fg-3 transition-colors hover:bg-primary/10 hover:text-primary"
                aria-label={t("aria.more_info")}
                aria-expanded={isOpen}
            >
                <Info className="size-4" />
            </button>

            {isOpen && (
                <>
                    <div
                        onClick={close}
                        className="fixed inset-0 z-40 bg-black/70"
                    />

                    <div
                        ref={popoverRef}
                        role="dialog"
                        aria-modal="true"
                        aria-labelledby={`${id}-title`}
                        className="absolute left-0 top-full z-50 mt-2 w-80 max-w-[85vw] origin-top-left border border-border-2 bg-bg-2 p-4 shadow-acid"
                    >
                        <div className="mb-2 flex items-start justify-between gap-2">
                            <h4 id={`${id}-title`} className="font-mono text-sm font-bold uppercase text-primary">{title}</h4>
                            <button
                                type="button"
                                onClick={close}
                                aria-label={t("ui.close")}
                                className="-m-1 flex size-7 items-center justify-center text-fg-3 transition-colors hover:text-primary"
                            >
                                <X className="size-4" />
                            </button>
                        </div>
                        <p className="font-mono text-sm leading-relaxed text-fg-2">{description}</p>
                    </div>
                </>
            )}
        </div>
    );
}

// Global app tooltip for desktop sidebar (`Sidebar` is hidden below lg)
export function AppTooltip({ isCollapsed }: { isCollapsed?: boolean }) {
    const [isOpen, setIsOpen] = useState(false);
    const [dismissed, setDismissed] = useState(false);
    const [mounted, setMounted] = useState(false);
    const { t } = useLanguage();
    const dialogRef = useRef<HTMLDivElement>(null);

    useEffect(() => {
        setMounted(true);
        const seen = localStorage.getItem("app_tooltip_seen");
        const isDesktop = window.matchMedia("(min-width: 1024px)").matches;
        if (!seen && isDesktop) {
            const timeout = setTimeout(() => setIsOpen(true), 2000);
            return () => clearTimeout(timeout);
        } else {
            setDismissed(true);
        }
    }, []);

    const handleDismiss = useCallback(() => {
        localStorage.setItem("app_tooltip_seen", "true");
        setDismissed(true);
        setIsOpen(false);
    }, []);

    useDialogA11y({ open: isOpen, onClose: handleDismiss, containerRef: dialogRef });

    const toggleOpen = () => {
        if (dismissed) setDismissed(false);
        setIsOpen((v) => !v);
    };

    const guideRows: { icon: LucideIcon; label: string; desc: string }[] = [
        { icon: Clapperboard, label: "sidebar.feed", desc: "guide.feed" },
        { icon: Layers, label: "sidebar.more_like_this", desc: "guide.similars" },
        { icon: Users, label: "sections.group_vibe", desc: "guide.groups" },
        { icon: Bookmark, label: "sidebar.watchlist", desc: "guide.watchlist" },
        { icon: UserCircle, label: "sidebar.profile", desc: "guide.you" },
        { icon: Sparkles, label: "sidebar.magic_box", desc: "guide.magic_box" },
    ];

    const modalContent = isOpen ? (
        <div className="hidden lg:block">
            <div
                onClick={handleDismiss}
                className="fixed inset-0 z-[49] bg-black/75"
            />

            <div
                ref={dialogRef}
                role="dialog"
                aria-modal="true"
                aria-labelledby="app-guide-title"
                className={`fixed bottom-4 z-[51] w-80 border border-primary bg-bg-2 p-6 shadow-acid ${
                    isCollapsed ? "left-[72px]" : "left-[200px]"
                }`}
            >
                <div className="mb-3 flex items-start justify-between gap-2">
                    <h3 id="app-guide-title" className="font-mono text-lg font-bold uppercase text-primary">{t("guide.title")}</h3>
                    <button
                        type="button"
                        onClick={handleDismiss}
                        aria-label={t("ui.close")}
                        className="-m-1 flex size-7 items-center justify-center text-fg-3 transition-colors hover:text-primary"
                    >
                        <X className="size-4" />
                    </button>
                </div>

                <div className="space-y-4 font-mono text-xs text-fg-2">
                    <p>
                        <strong className="text-fg">{t("guide.welcome")}</strong>
                    </p>

                    <ul className="space-y-3">
                        {guideRows.map((row) => {
                            const Icon = row.icon;
                            return (
                                <li key={row.label} className="flex gap-2.5">
                                    <Icon className="mt-0.5 size-4 shrink-0 text-primary" />
                                    <div>
                                        <strong className="block uppercase tracking-wider text-fg">{t(row.label)}</strong>
                                        {t(row.desc)}
                                    </div>
                                </li>
                            );
                        })}
                    </ul>

                    <button
                        type="button"
                        onClick={handleDismiss}
                        className="mt-2 w-full bg-primary px-4 py-2 text-xs font-bold uppercase tracking-widest text-primary-ink transition-colors hover:bg-primary/90"
                    >
                        {t("guide.got_it")}
                    </button>
                </div>
            </div>
        </div>
    ) : null;

    if (!mounted) return null;

    return (
        <>
            <button
                type="button"
                onClick={toggleOpen}
                className={`
                    group flex w-full items-center gap-4 px-3 py-2 text-fg-3 transition-colors hover:bg-bg-2 hover:text-fg
                    ${isCollapsed ? "justify-center" : ""}
                `}
                title={t("app.guide")}
            >
                <Info className="size-4 shrink-0" />
                {!isCollapsed && (
                    <span className="truncate font-mono text-xs uppercase tracking-wider">
                        {t("app.guide")}
                    </span>
                )}
            </button>

            {typeof document !== "undefined" && modalContent ? createPortal(modalContent, document.body) : null}
        </>
    );
}
