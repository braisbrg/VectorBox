import { PersonPage } from "@/components/person-page";

export default async function Page({ params }: { params: Promise<{ name: string }> }) {
    return <PersonPage role="actor" name={decodeURIComponent((await params).name)} />;
}
