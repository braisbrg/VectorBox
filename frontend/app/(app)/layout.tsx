import { AppFrame } from "@/components/shell/app-frame";
import { looksSignedIn } from "@/lib/server";

export default async function AppGroupLayout({ children }: { children: React.ReactNode }) {
    return <AppFrame signedIn={await looksSignedIn()}>{children}</AppFrame>;
}
