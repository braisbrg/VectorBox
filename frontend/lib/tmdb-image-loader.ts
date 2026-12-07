import type { ImageLoaderProps } from "next/image";

const TMDB_PREFIX = "https://image.tmdb.org/t/p/";
const TMDB_WIDTHS = [185, 342, 500, 780, 1280] as const;

function pickTmdbBucket(width: number): string {
    for (const bucket of TMDB_WIDTHS) {
        if (width <= bucket) return `w${bucket}`;
    }
    return "original";
}

/** Direct TMDB CDN loader bypassing the Next.js `/_next/image` proxy hop. */
export default function tmdbImageLoader({ src, width }: ImageLoaderProps): string {
    if (src.startsWith(TMDB_PREFIX)) {
        const rest = src.slice(TMDB_PREFIX.length);
        const slashIdx = rest.indexOf("/");
        if (slashIdx > 0) {
            const filePath = rest.slice(slashIdx + 1);
            return `${TMDB_PREFIX}${pickTmdbBucket(width)}/${filePath}`;
        }
    }
    if (src.startsWith("/")) {
        return src;
    }
    const sep = src.includes("?") ? "&" : "?";
    return `${src}${sep}w=${width}`;
}
