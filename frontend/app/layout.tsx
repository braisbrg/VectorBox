import type { Metadata } from "next";
import { cookies } from "next/headers";
import { IBM_Plex_Mono } from "next/font/google";
import localFont from "next/font/local";
import { ClerkProvider } from "@clerk/nextjs";
import { LazyMotion, MotionConfig, domAnimation } from "framer-motion";
import "./globals.css";
import { Providers } from "./providers";
import { LanguageProvider } from "@/components/language-provider";
import { AuthBridge } from "@/components/auth-bridge";
import { clerkAcidAppearance } from "@/lib/clerk-appearance";
import { clerkSpanish } from "@/lib/clerk-spanish";
import { isLanguage, type Language } from "@/lib/i18n";

// ACID system is mono-only: IBM Plex Mono is the workhorse (body/UI), Martian
// Mono (self-hosted, OFL, variable 400-700) is display-only for headings.
//
// Martian replaced Departure Mono on 2026-07-28. Departure is a pixel/bitmap
// face: it reads as retro gaming rather than film archive, and it has neither
// italics nor real intermediate weights, so it works as a sign and falls apart
// in a paragraph. Martian keeps the mono-only rule the system is built on —
// which matters because this UI is a grid of numbers (VBS, years, runtimes) and
// a monospace aligns them without `tabular-nums` — while carrying far more
// presence than Plex at display size.
const plex = IBM_Plex_Mono({
    subsets: ["latin"],
    // 500 was declared and never used — nothing in the app sets font-medium — so
    // next/font preloaded a weight no glyph ever needed, which is the
    // "preloaded with link preload was not used" warning in the console.
    // Counted 2026-07-28: font-normal 5, font-semibold 5, font-bold 95, medium 0.
    weight: ["400", "600", "700"],
    variable: "--font-plex",
    display: "swap",
});
const martian = localFont({
    src: "../public/fonts/MartianMono-Variable.woff2",
    // Kept as --font-departure so every `font-display` call site and the
    // .eyebrow/.trident-mark kit classes pick it up without a sweep. Renaming
    // the variable is cosmetic churn across ~45 files; renaming the FACE is the
    // change that matters. TODO if it ever bothers anyone: rename to
    // --font-display-face in one pass.
    variable: "--font-departure",
    display: "swap",
    weight: "400 700",
});

const SITE_URL = process.env.NEXT_PUBLIC_SITE_URL || "https://vectorbox.app";

export const metadata: Metadata = {
    metadataBase: new URL(SITE_URL),
    title: {
        default: "VectorBox — AI Film Recommendations",
        template: "%s · VectorBox",
    },
    description:
        "Explainable AI film recommendations built on Letterboxd exports, semantic embeddings, and multi-signal taste modeling.",
    openGraph: {
        type: "website",
        siteName: "VectorBox",
        title: "VectorBox — AI Film Recommendations",
        description:
            "Describe a film by mood, find similar pairings, or blend Letterboxd libraries with transparent scoring.",
        url: SITE_URL,
    },
    twitter: {
        card: "summary_large_image",
        title: "VectorBox — AI Film Recommendations",
        description: "Explainable AI film recommendations built on Letterboxd exports.",
    },
    icons: {
        // SVG first (sharp at every size, 300 bytes vs the 300KB PNG); the PNG
        // stays as the fallback for anything that cannot render an SVG favicon.
        icon: [
            { url: "/icon.svg", type: "image/svg+xml" },
            { url: "/icon.png", type: "image/png" },
        ],
    },
};

export const viewport = {
    width: "device-width",
    initialScale: 1,
    // maximumScale removed - accessibility: allow pinch-to-zoom
};

export default async function RootLayout({
    children,
}: Readonly<{
    children: React.ReactNode;
}>) {
    // Locale resolved by middleware (Accept-Language) and persisted in NEXT_LOCALE.
    // Reading it here makes the server render + first paint use the right language
    // (no flash of English before the client hydrates).
    const cookieStore = await cookies();
    const localeCookie = cookieStore.get("NEXT_LOCALE")?.value;
    const initialLanguage: Language = isLanguage(localeCookie) ? localeCookie : "en";

    // The next/font variables MUST live on <html>, not <body>: @theme declares
    // --font-mono/--font-sans/--font-display on :root as var(--font-plex)…, and
    // a custom property whose var() target is undefined at its own declaring
    // element is invalid at computed-value time — and that invalid value is what
    // every descendant inherits. With them on <body>, the whole mono system
    // silently resolved to Tailwind's default sans across the entire app.
    return (
        <html
            lang={initialLanguage}
            data-theme="acid"
            suppressHydrationWarning
            className={`${plex.variable} ${martian.variable}`}
        >
            <head>
                {/* Apply the persisted accent palette before first paint (no flash). */}
                <script
                    dangerouslySetInnerHTML={{
                        __html: `try{var t=localStorage.getItem("vb_theme");if(t)document.documentElement.dataset.theme=t;var c=localStorage.getItem("vb_accent");if(c&&/^#[0-9a-f]{6}$/i.test(c)){var n=parseInt(c.slice(1),16),L=[16,8,0].map(function(h){var x=(n>>h&255)/255;return x<=0.04045?x/12.92:Math.pow((x+0.055)/1.055,2.4)}),s=document.documentElement.style;s.setProperty("--primary",c);s.setProperty("--primary-ink",0.2126*L[0]+0.7152*L[1]+0.0722*L[2]>0.179?"#000000":"#ffffff")}}catch(e){}`,
                    }}
                />
            </head>
            <body suppressHydrationWarning className={`font-mono antialiased min-h-screen bg-background text-foreground overflow-x-clip selection:bg-primary selection:text-[color:var(--primary-ink)]`}>
                <ClerkProvider appearance={clerkAcidAppearance} localization={initialLanguage === "es" ? clerkSpanish : {}}>
                    <AuthBridge />
                    <LazyMotion features={domAnimation}>
                        <MotionConfig reducedMotion="user">
                            <LanguageProvider initialLanguage={initialLanguage}>
                                <Providers>
                                    {children}
                                </Providers>
                            </LanguageProvider>
                        </MotionConfig>
                    </LazyMotion>
                </ClerkProvider>
            </body>
        </html>
    );
}
