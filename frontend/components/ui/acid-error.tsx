"use client";

import { AlertTriangle, RefreshCw } from "lucide-react";
import { useLanguage } from "@/components/language-provider";
import { cn } from "@/lib/utils";

interface AcidErrorProps {
    message?: string;
    onRetry?: () => void;
    className?: string;
}

export function AcidError({ message, onRetry, className }: AcidErrorProps) {
    const { t } = useLanguage();
    return (
        <div
            role="alert"
            aria-live="assertive"
            aria-atomic="true"
            className={cn(
                "relative flex min-h-[320px] w-full flex-col items-center justify-center p-8",
                "border border-border-2 bg-bg-2 font-mono text-primary",
                className
            )}
        >
            <AlertTriangle className="mb-5 size-12" strokeWidth={1.5} />

            <h2 className="mb-2 font-display text-2xl uppercase tracking-widest">{message || t("ui.error_title")}</h2>
            <p className="mb-7 max-w-md text-center text-sm text-fg-2">
                {t("ui.error_body")}
            </p>

            {onRetry && (
                <button
                    type="button"
                    onClick={onRetry}
                    aria-label={t("ui.retry_loading")}
                    className="inline-flex min-h-[44px] items-center gap-2 border border-primary bg-transparent px-6 py-3 font-bold uppercase tracking-wider text-primary transition-colors hover:bg-primary hover:text-primary-ink"
                >
                    <RefreshCw className="size-4" />
                    {t("ui.retry")}
                </button>
            )}
        </div>
    );
}
