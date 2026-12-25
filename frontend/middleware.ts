import { clerkMiddleware, createRouteMatcher } from "@clerk/nextjs/server";
import { NextResponse, type NextFetchEvent, type NextRequest } from "next/server";
import { resolveLocale } from "@/lib/i18n";

const isPublicRoute = createRouteMatcher([
    "/",                  // landing split-screen (logged-out); logged-in → /feed (page.tsx)
    "/try(.*)",           // guest features from the landing (mlt, group) — no auth
    "/movie/(.*)",        // to read and to share; saving a film still asks for an account
    "/(director|actor|writer|composer|cinematographer)/(.*)",
    "/login(.*)",
    "/register(.*)",
    "/privacy(.*)",
    "/terms(.*)",
    "/onboarding(.*)",
    "/explore(.*)",
    "/robots.txt",        // crawlers carry no session: both answered with a redirect to /login
    "/sitemap.xml",
    // API routes are public AT THE MIDDLEWARE LAYER — each backend
    // endpoint decides its own auth via get_current_user /
    // get_anonymous_user / get_current_or_anonymous_user. The middleware
    // protecting /api/* broke the guest flow: POST /api/onboarding/init-
    // session (which needs NO auth, it CREATES the anon session) was
    // being redirected to /login → axios followed with POST → 405.
    // Keep route-level Clerk enforcement on PAGE routes only.
    "/api(.*)",
]);

// UI language: an explicit NEXT_LOCALE cookie always wins; otherwise negotiate
// from Accept-Language and mirror onto both forwarded request and response so
// SSR renders the right locale on first paint.
function negotiateLocale(request: NextRequest) {
    const detectedLocale = request.cookies.get("NEXT_LOCALE")
        ? null
        : resolveLocale(request.headers.get("accept-language"));
    if (detectedLocale) {
        request.cookies.set("NEXT_LOCALE", detectedLocale);
    }

    const finalize = (res: NextResponse) => {
        if (detectedLocale) {
            res.cookies.set("NEXT_LOCALE", detectedLocale, {
                path: "/",
                maxAge: 60 * 60 * 24 * 365, // 1 year
                sameSite: "lax",
            });
        }
        return res;
    };

    return { detectedLocale, finalize };
}

// True when the request already carries Clerk auth state or is returning from a
// Clerk OAuth/handshake redirect. Requests without any of these skip
// `clerkMiddleware`, in production too: there is no session to read, and in
// development Clerk would bounce cookieless browsers through
// `*.clerk.accounts.dev/v1/client/handshake` (`dev-browser-missing`).
function hasClerkAuthState(request: NextRequest): boolean {
    if (request.cookies.get("__session")?.value) return true;
    if (request.cookies.get("__clerk_db_jwt")?.value) return true;
    const uat = request.cookies.get("__client_uat")?.value;
    if (uat && uat !== "0") return true;
    for (const key of request.nextUrl.searchParams.keys()) {
        if (key.startsWith("__clerk")) return true;
    }
    return false;
}

const clerkHandler = clerkMiddleware(async (auth, request) => {
    const { userId } = await auth();
    const { detectedLocale, finalize } = negotiateLocale(request);

    // Logueado en la landing: a /feed desde aquí, que ya sabe quién es. Así la
    // landing se pinta en el servidor para todos los demás en vez de esperar a que
    // cargue Clerk en el navegador para decidir.
    if (userId && request.nextUrl.pathname === "/") {
        return finalize(NextResponse.redirect(new URL("/feed", request.url)));
    }

    // Logueado en /login o /register: pasa por /login?migrate=true, que reclama la
    // sesión de invitado (si la hay) y luego manda a /feed. Ir directo a /feed
    // dejaba sin reclamar a quien llegaba aquí ya con la sesión de Clerk puesta.
    if (
        userId &&
        (request.nextUrl.pathname.startsWith("/login") ||
            request.nextUrl.pathname.startsWith("/register"))
    ) {
        const isMigrate =
            request.nextUrl.pathname.startsWith("/login") &&
            request.nextUrl.searchParams.get("migrate") === "true";
        if (!isMigrate) {
            return finalize(NextResponse.redirect(new URL("/login?migrate=true", request.url)));
        }
    }

    // Proteger rutas no públicas - redirigir a nuestro /login chooser
    // (no a la página hosted de Clerk) para que el guest pueda elegir
    // "Rate Films" sin pasar por sign-in.
    if (!isPublicRoute(request) && !userId) {
        return finalize(NextResponse.redirect(new URL("/login", request.url)));
    }

    return finalize(
        detectedLocale
            ? NextResponse.next({ request: { headers: request.headers } })
            : NextResponse.next()
    );
});

export default async function middleware(request: NextRequest, event: NextFetchEvent) {
    if (!hasClerkAuthState(request)) {
        const { detectedLocale, finalize } = negotiateLocale(request);
        if (!isPublicRoute(request)) {
            return finalize(NextResponse.redirect(new URL("/login", request.url)));
        }
        return finalize(
            detectedLocale
                ? NextResponse.next({ request: { headers: request.headers } })
                : NextResponse.next()
        );
    }
    const res = await clerkHandler(request, event);
    const loc = res?.headers.get("location");
    if (loc && loc.includes(".clerk.accounts.dev/v1/client/handshake")) {
        const { detectedLocale, finalize } = negotiateLocale(request);
        const hasSessionOrUat =
            Boolean(request.cookies.get("__session")?.value) ||
            (request.cookies.get("__client_uat")?.value ?? "0") !== "0";
        if (!isPublicRoute(request) && !hasSessionOrUat) {
            return finalize(NextResponse.redirect(new URL("/login", request.url)));
        }
        return finalize(
            detectedLocale
                ? NextResponse.next({ request: { headers: request.headers } })
                : NextResponse.next()
        );
    }
    return res;
}

export const config = {
    matcher: [
        "/((?!_next|[^?]*\\.(?:html?|css|js(?!on)|jpe?g|webp|png|gif|svg|ttf|woff2?|ico|csv|docx?|xlsx?|zip|webmanifest)).*)",
        "/(api|trpc)(.*)",
    ],
};
