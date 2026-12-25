import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { PersonPage } from "@/components/person-page";
import { PERSON_ROLES } from "@/lib/api";
import { preview } from "@/lib/server";

type Props = { params: Promise<{ role: string; name: string }> };

export async function generateMetadata({ params }: Props): Promise<Metadata> {
    return preview(decodeURIComponent((await params).name));
}

export default async function Page({ params }: Props) {
    const { role: asked, name } = await params;
    const role = PERSON_ROLES.find((r) => r === asked);
    if (!role) notFound();
    return <PersonPage key={role + name} role={role} name={decodeURIComponent(name)} />;
}
