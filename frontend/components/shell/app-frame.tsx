"use client";

import dynamic from "next/dynamic";
import { usePathname } from "next/navigation";
import { useUser } from "@clerk/nextjs";
import { PublicShell } from "@/components/shell/public-shell";

// A visitor reads a film without downloading the app.
const AppShell = dynamic(() => import("@/components/shell/app-shell").then((mod) => mod.AppShell));

// Anyone can read these (middleware.ts lets them in): with an account they open inside the app.
const OPEN_TO_ALL = /^\/(movie|director|actor|writer|composer|cinematographer)\//;

/** `signedIn` is what the cookies say; Clerk corrects it once it loads. */
export function AppFrame({ signedIn, children }: { signedIn: boolean; children: React.ReactNode }) {
    const { isLoaded, isSignedIn } = useUser();
    const isOpen = OPEN_TO_ALL.test(usePathname());
    const Shell = isOpen && !(isLoaded ? isSignedIn : signedIn) ? PublicShell : AppShell;
    return <Shell>{children}</Shell>;
}
