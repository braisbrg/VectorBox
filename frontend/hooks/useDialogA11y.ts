"use client";

import { useEffect, type RefObject } from "react";

/**
 * Stack of currently open modal IDs so nested overlays (e.g. QuickLook inside
 * MagicBox) only dismiss the topmost layer on Escape instead of colliding.
 */
const OPEN_DIALOG_STACK: symbol[] = [];

const FOCUSABLE_SELECTOR = [
    "a[href]",
    "button:not([disabled])",
    "textarea:not([disabled])",
    "input:not([disabled]):not([type='hidden'])",
    "select:not([disabled])",
    "[tabindex]:not([tabindex='-1'])",
].join(", ");

interface UseDialogA11yOptions {
    open: boolean;
    onClose?: () => void;
    containerRef: RefObject<HTMLElement | null>;
    initialFocusRef?: RefObject<HTMLElement | null>;
}

export function useDialogA11y({ open, onClose, containerRef, initialFocusRef }: UseDialogA11yOptions) {
    useEffect(() => {
        if (!open) return;

        const id = Symbol("dialog");
        OPEN_DIALOG_STACK.push(id);
        const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;

        const focusTimer = requestAnimationFrame(() => {
            const root = containerRef.current;
            // Content that focused its own field on mount (the Magic Box input) keeps it.
            if (!root || root.contains(document.activeElement)) return;
            const target = initialFocusRef?.current ?? root.querySelector<HTMLElement>(FOCUSABLE_SELECTOR) ?? root;
            if (target === root && root.getAttribute("tabindex") === null) {
                root.setAttribute("tabindex", "-1");
            }
            target.focus({ preventScroll: true });
        });

        const onKeyDown = (e: KeyboardEvent) => {
            if (OPEN_DIALOG_STACK[OPEN_DIALOG_STACK.length - 1] !== id) return;

            if (e.key === "Escape" && onClose) {
                e.preventDefault();
                e.stopPropagation();
                onClose();
                return;
            }

            if (e.key !== "Tab") return;
            const root = containerRef.current;
            if (!root) return;

            const focusables = Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter(
                (el) => el.offsetParent !== null || el === document.activeElement,
            );
            if (focusables.length === 0) {
                e.preventDefault();
                root.focus();
                return;
            }

            const first = focusables[0];
            const last = focusables[focusables.length - 1];
            const active = document.activeElement;

            if (e.shiftKey) {
                if (active === first || !root.contains(active)) {
                    e.preventDefault();
                    last.focus();
                }
            } else if (active === last || !root.contains(active)) {
                e.preventDefault();
                first.focus();
            }
        };

        window.addEventListener("keydown", onKeyDown, true);
        return () => {
            cancelAnimationFrame(focusTimer);
            window.removeEventListener("keydown", onKeyDown, true);
            const idx = OPEN_DIALOG_STACK.lastIndexOf(id);
            if (idx !== -1) OPEN_DIALOG_STACK.splice(idx, 1);
            if (previousFocus && previousFocus.isConnected) {
                previousFocus.focus({ preventScroll: true });
            }
        };
    }, [open, onClose, containerRef, initialFocusRef]);
}
