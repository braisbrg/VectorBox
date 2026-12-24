"use client";

import { FeedContainer } from "@/components/feed-container";
import { useLanguage } from "@/components/language-provider";
import { useShell } from "@/components/shell/shell-context";

export default function FeedPage() {
    const { t } = useLanguage();
    const {
        session,
        users,
        scope,
        countryCode,
        streamingProviders,
        inspect,
        openFilters,
        activeFilterCount,
        filteredResults,
        isFiltering,
        retryFilter,
        clearFilterResults,
    } = useShell();

    return (
        <>
            <h1 className="sr-only">{t("sidebar.feed")}</h1>
            <FeedContainer
                userId={session.id}
                scope={scope}
                countryCode={countryCode}
                streamingProviders={streamingProviders}
                initialData={null}
                registeredUsers={users}
                onInspect={inspect}
                onOpenFilters={openFilters}
                activeFilterCount={activeFilterCount}
                filteredResults={filteredResults}
                isFiltering={isFiltering}
                onRetryFilter={retryFilter}
                onClearFilterResults={clearFilterResults}
            />
        </>
    );
}
