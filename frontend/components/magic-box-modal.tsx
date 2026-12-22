"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { useLanguage } from "@/components/language-provider";
import { useDialogA11y } from "@/hooks/useDialogA11y";

// On every page of the shell, so the search itself downloads when it first opens.
const MagicBox = dynamic(() => import("@/components/magic-box").then((mod) => mod.MagicBox));

const OPEN_EVENT = "vb:magic-box";
export const openMagicBox = (mode?: "vibe" | "title") =>
    window.dispatchEvent(new CustomEvent(OPEN_EVENT, { detail: mode ? { mode } : undefined }));

export function MagicBoxModal() {
    const [open, setOpen] = useState(false);
    const [requestedMode, setRequestedMode] = useState<"vibe" | "title" | undefined>();
    const modalRef = useRef<HTMLDivElement>(null);
    const { t } = useLanguage();
    const close = useCallback(() => setOpen(false), []);

    useDialogA11y({ open, onClose: close, containerRef: modalRef });

    useEffect(() => {
        const onKey = (e: KeyboardEvent) => {
            if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); setOpen((o) => !o); }
        };
        const onOpen = (e: Event) => {
            setRequestedMode((e as CustomEvent).detail?.mode);
            setOpen(true);
        };
        window.addEventListener("keydown", onKey);
        window.addEventListener(OPEN_EVENT, onOpen);
        return () => {
            window.removeEventListener("keydown", onKey);
            window.removeEventListener(OPEN_EVENT, onOpen);
        };
    }, []);

    if (!open) return null;
    return (
        <div className="fixed inset-0 z-[70] flex items-start justify-center bg-bg p-0 lg:bg-black/60 lg:p-4 lg:pt-[12vh]" onClick={close}>
            <div
                ref={modalRef}
                role="dialog"
                aria-modal="true"
                aria-label={t("ui.magic_box")}
                className="h-full w-full overflow-y-auto pt-[max(env(safe-area-inset-top),12px)] lg:h-auto lg:max-w-[680px] lg:pt-0"
                onClick={(e) => e.stopPropagation()}
            >
                <MagicBox onClose={close} initialMode={requestedMode} />
            </div>
        </div>
    );
}
