"use client";

// Sign-in — handoff split-panel shell (auth-panel.tsx). Every sign-in and
// sign-up lands back here (?migrate=true) so the guest's rows are claimed
// whichever door the visitor took: the claim is idempotent, a no-op without a
// guest cookie. Until 2026-11-21 only the ?migrate=true door claimed, and a
// guest who used any "sign in" link (landing, /explore, /try, the register
// page) kept their ratings stranded on the anonymous row.

import { Suspense, useState, useEffect, useRef } from "react";
import { useRouter } from "next/navigation";
import { useAuth, SignIn } from "@clerk/nextjs";
import { api } from "@/lib/api";
import { Loader2 } from "lucide-react";
import { AuthSplit, clerkAcidAppearance } from "@/components/auth-panel";
import { useLanguage } from "@/components/language-provider";

const AFTER_AUTH = "/login?migrate=true";

function LoginContent() {
    const { t } = useLanguage();
    const { isLoaded, isSignedIn } = useAuth();
    const { push } = useRouter();
    const [migrating, setMigrating] = useState(false);
    const claimAttempted = useRef(false);

    // After sign-in: claim the guest session (if any), then hand over to /feed,
    // which is the single source of onboarding routing.
    useEffect(() => {
        if (!isLoaded || !isSignedIn) return;

        // Clear stale guest localStorage. Tags now persist server-side (the
        // guest /onboarding/tags page POSTs to the API, and claim-anonymous
        // copies tag_preferences atomically with ratings) so this is pure
        // cleanup — no HTTP calls, no race window. Runs on BOTH paths
        // (migrate + plain signin) so a stale vb_skip_onboarding from an
        // earlier guest session doesn't strand a fresh signup.
        const flushGuestState = () => {
            [
                "vb_guest_ratings",
                "vb_guest_tags",
                "vb_guest_tags:v1",
                "vb_onboarding_progress",
                "vb_onboarding_movies",
                "vb_skip_onboarding",
                "vb_onb_rate",
            ].forEach((k) => localStorage.removeItem(k));
        };

        if (claimAttempted.current) return;
        claimAttempted.current = true;

        const claimGuest = async () => {
            setMigrating(true);
            let migrated = false;
            try {
                // Moves the guest's ratings + tag_preferences and expires the cookie.
                const { data } = await api.post("/api/auth/claim-anonymous");
                migrated = Boolean(data?.migrated);
            } catch (err) {
                // The cookie survives a failed claim, so the next sign-in retries it.
                console.error("Guest claim failed:", err);
            }
            flushGuestState();
            // Straight to /feed: "/" bounces there and drops the query string.
            push(migrated ? "/feed?onboarding_complete=true" : "/feed");
        };

        claimGuest();
    }, [isLoaded, isSignedIn, push]);

    if (!isLoaded) {
        return (
            <div className="flex min-h-screen items-center justify-center bg-bg">
                <span className="font-mono text-xs text-fg-3">{t("ui.loading")}</span>
            </div>
        );
    }

    if (migrating) {
        return (
            <div className="flex min-h-screen flex-col items-center justify-center gap-4 bg-bg">
                <Loader2 className="size-8 animate-spin text-primary" />
                <p className="font-mono text-xs uppercase tracking-widest text-fg-3">
                    {t("auth.migrating")}
                </p>
            </div>
        );
    }

    // Signed in: the effect above is claiming and redirecting. Render a spinner
    // rather than the now-dead <SignIn/> (Clerk renders it blank once a session
    // exists) so there's never a blank flash while navigation completes.
    if (isSignedIn) {
        return (
            <div className="flex min-h-screen items-center justify-center bg-bg">
                <Loader2 className="size-8 animate-spin text-primary" />
            </div>
        );
    }

    // Straight to the sign-in form — the old "choose" step (letterboxd account /
    // rate films) was redundant friction before the form. Guest/rate paths live on
    // the landing + the "try guest mode" link below.
    return (
        <AuthSplit>
            <div className="w-full max-w-md space-y-4">
                <div>
                    <p className="eyebrow mb-2 text-primary">{t("land.tier_account")}</p>
                    <h1 className="font-display text-4xl uppercase leading-none tracking-[-0.02em] text-fg">
                        {t("land.signin")}
                    </h1>
                    <p className="mt-2 font-mono text-[11px] text-fg-3">{t("auth.signin_sub")}</p>
                </div>

                <SignIn
                    // Hash routing keeps every sub-step (email-code verification,
                    // OAuth/SSO callback, MFA) on THIS page via the URL hash. Path
                    // routing — Clerk's default — navigates to /login/factor-one etc.,
                    // which 404s here because this is NOT a catch-all route.
                    routing="hash"
                    // Keep the "Sign up" link on OUR /register page.
                    signUpUrl="/register"
                    appearance={clerkAcidAppearance}
                    fallbackRedirectUrl={AFTER_AUTH}
                    forceRedirectUrl={AFTER_AUTH}
                    signUpFallbackRedirectUrl={AFTER_AUTH}
                    signUpForceRedirectUrl={AFTER_AUTH}
                />

                <button
                    onClick={() => push("/onboarding")}
                    className="font-mono text-[11px] text-fg-3 transition-colors hover:text-primary"
                >
                    {t("auth.guest_unlock")}
                </button>
            </div>
        </AuthSplit>
    );
}
export default function LoginPage() {
    return (
        <Suspense fallback={<div className="min-h-screen bg-bg" />}>
            <LoginContent />
        </Suspense>
    );
}
