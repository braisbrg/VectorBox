import type { Metadata } from "next";
import { MovieDossier } from "@/components/movie-dossier";
import { getTMDBImageUrl } from "@/lib/api";
import { looksSignedIn, preview, readMovie, requestLanguage } from "@/lib/server";
import { localizedOverview, localizedTitle } from "@/lib/utils";

type Props = { params: Promise<{ id: string }> };

export async function generateMetadata({ params }: Props): Promise<Metadata> {
    const film = await readMovie((await params).id);
    if (!film) return {};
    const language = await requestLanguage();
    const title = localizedTitle(film, language) + (film.year ? ` (${film.year})` : "");
    return preview(title, localizedOverview(film, language), film.backdrop_path ? getTMDBImageUrl(film.backdrop_path, "w1280") : undefined);
}

export default async function Page({ params }: Props) {
    const { id } = await params;
    // With an account the browser asks: only that answer says what they have seen.
    const film = (await looksSignedIn()) ? null : await readMovie(id);
    return <MovieDossier tmdbId={Number(id)} film={film} />;
}
