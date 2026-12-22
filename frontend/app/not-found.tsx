import Link from "next/link";
import { Metadata } from "next";
import { cookies } from "next/headers";
import { DEFAULT_LOCALE, isLanguage, translations } from "@/lib/i18n";

export const metadata: Metadata = {
    title: "404: Signal Lost | VectorBox",
    description: "The page you are looking for has been lost in the matrix.",
};

// 404 — states gallery 03 "route not found"
export default async function NotFound() {
    const locale = (await cookies()).get("NEXT_LOCALE")?.value;
    const { aria } = translations[isLanguage(locale) ? locale : DEFAULT_LOCALE];
    return (
        <main className="flex min-h-screen flex-col items-center justify-center bg-bg p-6">
            <div className="w-full max-w-md border border-border-2 bg-bg-2 p-10 text-center">
                <h1 className="sr-only">{aria.not_found}</h1>
                <p className="font-display text-7xl leading-none text-primary">404</p>
                <p className="mt-3 font-mono text-[11px] uppercase tracking-widest text-fg-3">
                    route_not_in_vector_space
                </p>
                <Link
                    href="/feed"
                    className="mt-6 inline-block border border-border-2 px-4 py-2 font-mono text-[11px] uppercase tracking-[0.1em] text-fg-2 transition-colors hover:border-primary hover:text-primary"
                >
                    ← {aria.back_to_feed}
                </Link>
            </div>
        </main>
    );
}
