import type { Metadata } from "next";
import { Landing } from "@/components/landing";
import { readShowcase, requestLanguage } from "@/lib/server";

export const metadata: Metadata = {
    title: "VectorBox — AI Film Recommendations",
    description: "Find films by feeling, compare tastes, and discover hidden gems tailored to your Letterboxd library.",
};

const jsonLd = {
    "@context": "https://schema.org",
    "@type": "WebApplication",
    name: "VectorBox",
    applicationCategory: "EntertainmentApplication",
    operatingSystem: "Web",
    description:
        "Explainable AI film recommendation engine built on semantic embeddings, director affinity, and Letterboxd history.",
};

// Root is the public landing. Logged-in visitors are bounced to /feed by
// middleware.ts. The former dashboard now lives under the (app) route group.
export default async function HomePage() {
    // In the first HTML, so the posters do not wait for the scripts to load and ask.
    const showcase = await readShowcase("grief", await requestLanguage());
    return (
        <>
            <script
                type="application/ld+json"
                dangerouslySetInnerHTML={{ __html: JSON.stringify(jsonLd) }}
            />
            <Landing showcase={showcase} />
        </>
    );
}
