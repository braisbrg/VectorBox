import type { MetadataRoute } from "next";

const SITE_URL = process.env.NEXT_PUBLIC_SITE_URL || "https://vectorbox.app";

export default function robots(): MetadataRoute.Robots {
    return {
        rules: [
            {
                userAgent: "*",
                allow: ["/", "/try/", "/explore", "/privacy", "/terms"],
                disallow: [
                    "/api/",
                    "/feed",
                    "/watch",
                    "/space",
                    "/you",
                    "/set",
                    "/stats",
                    "/grp",
                    "/mb",
                    "/mlt",
                    "/import",
                    "/onboarding",
                    "/why/",
                    "/movie/",
                    "/director/",
                    "/actor/",
                    "/writer/",
                    "/composer/",
                    "/cinematographer/",
                    "/login",
                    "/register",
                ],
            },
        ],
        sitemap: `${SITE_URL}/sitemap.xml`,
    };
}
