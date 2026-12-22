"use client";

import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { translations, Language } from "@/lib/i18n";

interface LanguageContextType {
    language: Language;
    setLanguage: (lang: Language) => void;
    t: (key: string) => string;
}

const LanguageContext = createContext<LanguageContextType | undefined>(undefined);

export function LanguageProvider({
    children,
    initialLanguage = "en",
}: {
    children: React.ReactNode;
    initialLanguage?: Language;
}) {
    const [language, setLanguage] = useState<Language>(initialLanguage);

    useEffect(() => {
        const saved = localStorage.getItem("vectorbox_language") as Language | null;
        if ((saved === "en" || saved === "es") && saved !== language) {
            setLanguage(saved);
            document.cookie = `NEXT_LOCALE=${saved}; path=/; max-age=31536000; SameSite=Lax`;
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    useEffect(() => {
        document.documentElement.lang = language;
    }, [language]);

    const handleSetLanguage = useCallback((lang: Language) => {
        setLanguage(lang);
        localStorage.setItem("vectorbox_language", lang);
        document.cookie = `NEXT_LOCALE=${lang}; path=/; max-age=31536000; SameSite=Lax`;
    }, []);

    const t = useCallback((path: string) => {
        const keys = path.split(".");
        let current: unknown = translations[language];

        for (const key of keys) {
            if (typeof current !== "object" || current === null || !(key in current)) {
                console.warn(`Missing translation for key: ${path} in language: ${language}`);
                return path;
            }
            current = (current as Record<string, unknown>)[key];
        }

        return typeof current === "string" ? current : path;
    }, [language]);

    const value = useMemo(
        () => ({ language, setLanguage: handleSetLanguage, t }),
        [language, handleSetLanguage, t]
    );

    return (
        <LanguageContext.Provider value={value}>
            {children}
        </LanguageContext.Provider>
    );
}

export function useLanguage() {
    const context = useContext(LanguageContext);
    if (context === undefined) {
        throw new Error("useLanguage must be used within a LanguageProvider");
    }
    return context;
}
