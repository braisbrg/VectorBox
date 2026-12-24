"use client";

// Feed filters: FAB + bottom sheet on a phone, a button in the feed's own header +
// side panel on desktop.

import { FilterSearchParams } from "@/lib/api";
import { FilterFab } from "@/components/shell/filter-fab";
import { BottomSheet } from "@/components/shell/bottom-sheet";
import { FilterForm } from "@/components/filter-form";
import type { SliderFiltersState } from "@/hooks/useSliderFilters";
import { useLanguage } from "@/components/language-provider";

interface FeedFilterSheetProps {
    open: boolean;
    onOpen: () => void;
    onClose: () => void;
    activeCount: number;
    sliders: SliderFiltersState;
    countryCode: string;
    onCountryChange: (code: string) => void;
    streamingProviders: number[];
    onToggleProvider: (id: number) => void;
    onClearFilters: () => void;
    onFilterSearch: (params: FilterSearchParams) => void;
    filteredCount: number | null;
    scope?: "global" | "watchlist";
    onScopeChange?: (scope: "global" | "watchlist") => void;
}

export function FeedFilterSheet({
    open,
    onOpen,
    onClose,
    activeCount,
    sliders,
    scope,
    onScopeChange,
    countryCode,
    onCountryChange,
    streamingProviders,
    onToggleProvider,
    onClearFilters,
    onFilterSearch,
    filteredCount,
}: FeedFilterSheetProps) {
    const { t } = useLanguage();

    return (
        <>
            <FilterFab count={activeCount} onClick={onOpen} aboveTabBar />
            <BottomSheet open={open} onClose={onClose} ariaLabel={t("ui.filters")}>
                <div className="border-b border-border-2 px-5 pb-3 lg:pt-4">
                    <span className="text-xs font-bold uppercase tracking-widest text-primary">{t("ui.filters")}</span>
                </div>
                <div className="overflow-y-auto px-5 py-5 pb-[calc(env(safe-area-inset-bottom)+24px)] text-xs">
                    <FilterForm
                        sliders={sliders}
                        scope={scope}
                        onScopeChange={onScopeChange}
                        countryCode={countryCode}
                        onCountryChange={onCountryChange}
                        streamingProviders={streamingProviders}
                        onToggleProvider={onToggleProvider}
                        onClearFilters={onClearFilters}
                        onFilterSearch={(params) => {
                            onFilterSearch(params);
                            onClose(); // the filtered view renders behind the panel
                        }}
                        filteredCount={filteredCount}
                    />
                </div>
            </BottomSheet>
        </>
    );
}
