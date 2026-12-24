import type { Metadata } from "next";
import { LegalShell, LegalBox, type LegalSection } from "@/components/legal";

export const metadata: Metadata = {
    title: "Privacy Policy - VectorBox",
    description: "How VectorBox handles your data, cookies, and GDPR rights.",
};

const P = "text-sm leading-relaxed text-fg-2";
const MUTED = "text-sm leading-relaxed text-fg-3";
const UL = "list-inside list-disc space-y-3 text-sm leading-relaxed text-fg-2";
const B = "text-fg";

const SECTIONS: LegalSection[] = [
    {
        id: "controller",
        title: "Data Controller",
        body: (
            <>
                <p className={`${P} mb-4`}>
                    VectorBox is a personal, non-commercial project developed and operated by{" "}
                    <span className={B}>VectorBox Project</span>, based in Spain.
                </p>
                <p className={`${P} mb-4`}>
                    VectorBox is an open-source, non-commercial project and does not engage in any commercial
                    activity. No goods or services are sold through this platform.
                </p>
                <LegalBox>
                    <p><span className="text-fg-3">Entity:</span> VectorBox Project</p>
                    <p><span className="text-fg-3">Country:</span> Spain</p>
                    <p><span className="text-fg-3">Contact:</span> vectorbox.app@proton.me</p>
                </LegalBox>
            </>
        ),
    },
    {
        id: "legal-basis",
        title: "Legal Basis for Processing",
        body: (
            <>
                <p className={`${P} mb-3`}>
                    We process your personal data under the following legal bases (Article 6 GDPR):
                </p>
                <ul className={UL}>
                    <li>
                        <strong className={B}>Performance of a contract</strong> - Processing your Clerk user ID, display name,
                        and preferences is necessary to provide the VectorBox recommendation service you have
                        registered for.
                    </li>
                    <li>
                        <strong className={B}>Explicit consent</strong> - When you upload a Letterboxd CSV export
                        or link your Letterboxd profile, you explicitly consent to VectorBox importing and processing
                        that data to generate recommendations.
                    </li>
                </ul>
            </>
        ),
    },
    {
        id: "data-collected",
        title: "What Data We Collect",
        body: (
            <>
                <ul className={UL}>
                    <li>
                        <strong className={B}>Account identity</strong> - Authentication is handled by Clerk (a
                        third-party identity provider). VectorBox stores your Clerk user ID and display name. We
                        do not store passwords - authentication credentials are managed entirely by Clerk.
                    </li>
                    <li>
                        <strong className={B}>Movie ratings &amp; watch history</strong> - Imported from your Letterboxd account via
                        CSV export, RSS feed or public profile pages (diary, films and watchlist), plus ratings/actions saved
                        inside VectorBox. These power your personalized recommendations.
                    </li>
                    <li>
                        <strong className={B}>Letterboxd reviews</strong> - Free-text film reviews included in your Letterboxd CSV
                        export or RSS feed are stored privately and displayed only in your own movie dossiers. We do not publish them
                        publicly or send your personal reviews to third-party LLM providers.
                    </li>
                    <li>
                        <strong className={B}>Streaming preferences</strong> - Your selected streaming platforms
                        (e.g., Netflix, HBO Max) used to filter recommendations by availability.
                    </li>
                    <li>
                        <strong className={B}>Country code</strong> - Used to determine regional streaming
                        availability for recommended titles.
                    </li>
                    <li>
                        <strong className={B}>Minimum age</strong> - VectorBox is intended for users aged 14 and
                        over, in accordance with Spanish data protection law (LOPDGDD Art. 7). By registering,
                        you confirm that you meet this requirement.
                    </li>
                </ul>
                <p className={`${MUTED} mt-4`}>
                    Note: Letterboxd CSV exports may contain an email field. This field is discarded immediately
                    in memory during import and is never written to our database.
                </p>
            </>
        ),
    },
    {
        id: "data-use",
        title: "How We Use Your Data",
        body: (
            <ul className={UL}>
                <li>
                    Generate personalized movie recommendations using semantic vector embeddings and K-Means
                    clustering with medoid selection over your rating history.
                </li>
                <li>
                    Improve feed relevance through our Trident recommendation engine, which combines
                    collaborative filtering, taste profiling, and hidden gem discovery.
                </li>
                <li>We do not sell, share, or transfer your personal data to any third parties.</li>
            </ul>
        ),
    },
    {
        id: "cookies",
        title: "Cookies",
        body: (
            <>
                <p className={`${P} mb-3`}>VectorBox uses strictly necessary authentication cookies:</p>
                <LegalBox>
                    <p><span className="text-fg-3">Clerk:</span> __session, __clerk_* (HttpOnly, SameSite=Lax — session auth)</p>
                    <p><span className="text-fg-3">Guest onboarding:</span> vb_anon_session (HttpOnly, SameSite=Strict, HMAC-SHA256 — anonymous pre-signup carousel session)</p>
                    <p><span className="text-fg-3">Duration:</span> Session-based (Clerk) / up to 30 days (vb_anon_session guest cookie)</p>
                </LegalBox>
                <p className={`${MUTED} mt-4`}>
                    These cookies are used exclusively to maintain your authenticated Clerk session or your temporary
                    anonymous guest onboarding session (<span className="font-mono">vb_anon_session</span>). They are
                    not tracking or analytics cookies. As strictly necessary cookies, they are exempt from consent
                    requirements under GDPR Article 5(3) of the ePrivacy Directive.
                </p>
            </>
        ),
    },
    {
        id: "transfers",
        title: "International Data Transfers",
        body: (
            <>
                <p className={`${P} mb-3`}>
                    To operate authentication, catalogue metadata, ratings, and Natural Language Search, VectorBox
                    uses the following third-party providers (some located outside the European Economic Area):
                </p>
                <ul className="list-inside list-disc space-y-2 text-sm leading-relaxed text-fg-2">
                    <li>
                        <strong className={B}>Clerk, Inc.</strong> (United States) - Authentication and session management.
                    </li>
                    <li>
                        <strong className={B}>Google LLC (Gemini API)</strong> (United States) - Cinematic description enrichment and fallback LLM query parsing.
                    </li>
                    <li>
                        <strong className={B}>Groq, Inc.</strong> (United States) - Primary LLM query parsing and cluster labelling.
                    </li>
                    <li>
                        <strong className={B}>TMDB / JustWatch, OMDb, and MDBList</strong> - Film metadata, streaming availability, and aggregate ratings (no user history is sent).
                    </li>
                </ul>
                <p className={`${MUTED} mt-4`}>
                    Cross-border transfers rely on Standard Contractual Clauses (SCCs) or the EU-US Data Privacy
                    Framework where applicable. LLM providers receive, without your identity, the natural-language
                    search queries that our own rules cannot read in full (Groq/Gemini), public film metadata for cinematic description enrichment (Gemini), and film
                    titles/genres for taste-cluster labelling (Groq). No personal identifiers, emails, usernames,
                    or Letterboxd review text are shared with them.
                </p>
                <p className={`${MUTED} mt-3`}>
                    For details on how Clerk handles your authentication data, see{" "}
                    <a
                        href="https://clerk.com/legal/privacy"
                        target="_blank"
                        rel="noopener noreferrer"
                        className="text-fg underline hover:text-primary"
                    >
                        Clerk&apos;s Privacy Policy
                    </a>
                    .
                </p>
            </>
        ),
    },
    {
        id: "retention",
        title: "Data Retention",
        body: (
            <p className={P}>
                Your data is retained for as long as your account remains active. You can permanently delete your
                VectorBox profile and all associated ratings, clusters, provider selections, and upload records
                directly from Settings → Privacy (which also signs you out). To remove your Clerk authentication
                identity itself, use Clerk account settings or contact{" "}
                <span className={B}>vectorbox.app@proton.me</span>. Anonymous guest sessions inactive for more
                than 90 days are purged automatically in production.
            </p>
        ),
    },
    {
        id: "rights",
        title: "Your Rights (GDPR)",
        body: (
            <>
                <p className={`${P} mb-3`}>
                    Under the General Data Protection Regulation, you have the right to:
                </p>
                <ul className="list-inside list-disc space-y-2 text-sm leading-relaxed text-fg-2">
                    <li><strong className={B}>Access</strong> - Request a copy of the personal data we hold about you.</li>
                    <li><strong className={B}>Rectification</strong> - Correct any inaccurate personal data.</li>
                    <li><strong className={B}>Erasure</strong> - Request deletion of your personal data.</li>
                    <li><strong className={B}>Portability</strong> - Receive your data in a structured, machine-readable format.</li>
                    <li><strong className={B}>Restriction</strong> - Request that we restrict the processing of your personal data under certain circumstances.</li>
                    <li><strong className={B}>Objection</strong> - Object to the processing of your personal data.</li>
                </ul>
                <p className={`${MUTED} mt-4`}>
                    Supervisory authority: Agencia Española de Protección de Datos (AEPD), Spain.
                </p>
            </>
        ),
    },
    {
        id: "changes",
        title: "Changes to This Policy",
        body: (
            <p className={P}>
                We reserve the right to update this privacy policy at any time. Material changes will be
                communicated through the service. We encourage you to review this page periodically.
            </p>
        ),
    },
];

export default function PrivacyPage() {
    return (
        <LegalShell
            title="Privacy Policy"
            updated="December 19, 2026"
            sibling={{ href: "/terms", label: "Terms of Service" }}
            sections={SECTIONS}
        />
    );
}
