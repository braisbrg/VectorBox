import type { Metadata } from "next";
import { PersonPage } from "@/components/person-page";
import { preview } from "@/lib/server";

type Props = { params: Promise<{ name: string }> };

export async function generateMetadata({ params }: Props): Promise<Metadata> {
    return preview(decodeURIComponent((await params).name));
}

export default async function Page({ params }: Props) {
    return <PersonPage role="director" name={decodeURIComponent((await params).name)} />;
}
