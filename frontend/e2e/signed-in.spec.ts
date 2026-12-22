import { expect, test } from "@playwright/test";
import es from "../messages/es.json";
import { AUTH_FILE } from "./support";

test.use({ storageState: AUTH_FILE });

// Until 2026-12-22 opening a film and closing it put the sliders back to "any"
// while the feed stayed filtered (119 results from 1990, slider at 1920).
test("filters keep their value after opening a film", async ({ page }) => {
    await page.goto("/feed");
    const yearMin = page.getByLabel(es.filters.year_min);
    await yearMin.fill("1990");
    await page.getByRole("button", { name: "> EXECUTE_QUERY" }).click();

    const summary = page.getByText(new RegExp(`${es.feed_meta.filtered_view} · [1-9]`));
    await expect(summary).toBeVisible({ timeout: 20_000 });

    const inspect = page.getByRole("button", { name: `${es.ui.inspect}:` }).first();
    await inspect.focus(); // the card's buttons only show on hover or focus
    await inspect.press("Enter");
    await page.getByRole("button", { name: es.aria.close_inspector }).click();

    await expect(summary).toBeVisible();
    await expect(yearMin).toHaveValue("1990");
});

test("a film found by title goes to the watchlist", async ({ page }) => {
    // Hancock scores under 55, so the guest carousel never offers it as one of the 15.
    await page.goto("/feed");
    await page.getByRole("button", { name: es.mb.mode_title }).click();
    await page.getByLabel(es.ui.mb_search_label).fill("Hancock");
    await page.getByRole("button", { name: "Hancock", exact: true }).first().click();
    await page.waitForURL("**/movie/8960");

    await page.getByRole("button", { name: "+ watchlist" }).click();
    await expect(page.getByText(es.dossier.already_watchlisted)).toBeVisible();

    await page.goto("/watch");
    await expect(page.getByRole("img", { name: "Hancock" })).toBeVisible();
});

test("no screen scrolls sideways on a phone", async ({ page }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    for (const path of ["/feed", "/watch", "/you", "/stats", "/set"]) {
        await page.goto(path);
        await expect(page.getByRole("heading").first()).toBeVisible({ timeout: 20_000 });
        const wide = await page.evaluate(() =>
            [document.documentElement, ...document.querySelectorAll("main")].some((el) => el.scrollWidth > el.clientWidth)
        );
        expect(wide, path).toBe(false);
    }
});
