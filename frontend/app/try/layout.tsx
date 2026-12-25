import { PublicShell } from "@/components/shell/public-shell";

export default function TryLayout({ children }: { children: React.ReactNode }) {
    return <PublicShell>{children}</PublicShell>;
}
