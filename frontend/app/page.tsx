import type { Metadata } from "next";
import { Landing } from "@/components/landing";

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
export default function HomePage() {
    return (
        <>
            <script
                type="application/ld+json"
                dangerouslySetInnerHTML={{ __html: JSON.stringify(jsonLd) }}
            />
            <Landing />
        </>
    );
}
