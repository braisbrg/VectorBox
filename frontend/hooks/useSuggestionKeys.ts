import { useSyncExternalStore } from "react";

const SUGGESTIONS = 24;
const A_DAY = 6;
const never = () => () => {};
const localDay = () => Math.floor((Date.now() - new Date().getTimezoneOffset() * 60_000) / 86_400_000);

/**
 * Today's six sentences to try. A written list and not a generated one: every sentence was searched in both languages,
 * and with a closed list most answers are already interpreted. The first two of each six are short enough for the bar.
 */
export function useSuggestionKeys(): string[] {
    // The server cannot know the visitor's day, so it draws the first six.
    const first = (useSyncExternalStore(never, localDay, () => 0) * A_DAY) % SUGGESTIONS;
    return Array.from({ length: A_DAY }, (_, i) => `mb.sug_${first + i + 1}`);
}
