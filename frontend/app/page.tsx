import { Landing } from "@/components/landing";

export const metadata = {
    title: "VectorBox",
};

// Root is the public landing. Logged-in visitors are bounced to /feed by
// middleware.ts. The former dashboard now lives under the (app) route group.
export default function HomePage() {
    return <Landing />;
}
