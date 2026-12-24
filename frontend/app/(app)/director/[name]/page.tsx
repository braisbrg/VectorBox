import { PersonPage } from "@/components/person-page";

export default async function Page({ params }: { params: Promise<{ name: string }> }) {
    return <PersonPage role="director" name={decodeURIComponent((await params).name)} />;
}
