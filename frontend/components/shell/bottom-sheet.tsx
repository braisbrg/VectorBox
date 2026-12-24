"use client";

import { useRef } from "react";
import { X } from "lucide-react";
import { m, AnimatePresence, useReducedMotion } from "framer-motion";
import { useLanguage } from "@/components/language-provider";
import { useDialogA11y } from "@/hooks/useDialogA11y";

interface BottomSheetProps {
    open: boolean;
    onClose: () => void;
    ariaLabel?: string;
    children: React.ReactNode;
}

/**
 * Filter panel: bottom sheet with a grab handle on a phone, right-hand drawer
 * from lg up. Consumers: feed filters, watchlist filters (phone only).
 */
export function BottomSheet({ open, onClose, ariaLabel, children }: BottomSheetProps) {
    const reduceMotion = useReducedMotion();
    const slide = { duration: reduceMotion ? 0 : 0.3, ease: [0.22, 1, 0.36, 1] as const }; // --ease-out: no bounce
    const sheetRef = useRef<HTMLDivElement>(null);
    const { t } = useLanguage();
    // Read when it opens: the panel never renders on the server.
    const offscreen = open && window.matchMedia("(min-width: 1024px)").matches ? { x: "100%" } : { y: "100%" };

    useDialogA11y({ open, onClose, containerRef: sheetRef });

    return (
        <AnimatePresence>
            {open && (
                <>
                    <m.div
                        initial={{ opacity: 0 }}
                        animate={{ opacity: 1 }}
                        exit={{ opacity: 0 }}
                        transition={reduceMotion ? { duration: 0 } : undefined}
                        onClick={onClose}
                        className="fixed inset-0 z-50 bg-black/70"
                    />
                    <m.div
                        ref={sheetRef}
                        initial={offscreen}
                        animate={{ x: 0, y: 0 }}
                        exit={offscreen}
                        transition={slide}
                        className="fixed inset-x-0 bottom-0 z-50 flex max-h-[90vh] flex-col border-t border-border-2 bg-bg-2 font-mono lg:inset-y-0 lg:left-auto lg:max-h-none lg:w-[340px] lg:border-l lg:border-t-0"
                        role="dialog"
                        aria-modal="true"
                        aria-label={ariaLabel}
                    >
                        <button
                            type="button"
                            onClick={onClose}
                            aria-label={t("ui.close")}
                            className="flex w-full shrink-0 items-center justify-center py-3 text-fg-3 transition-colors hover:text-primary lg:absolute lg:right-2 lg:top-1 lg:w-auto lg:p-3"
                        >
                            <span className="h-1.5 w-12 bg-border-2 lg:hidden" />
                            <X className="hidden size-4 lg:block" />
                        </button>
                        {children}
                    </m.div>
                </>
            )}
        </AnimatePresence>
    );
}
