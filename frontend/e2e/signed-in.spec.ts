import { expect, test } from "@playwright/test";
import es from "../messages/es.json";
import { AUTH_FILE } from "./support";

test.use({ storageState: AUTH_FILE });

// Until 2026-12-22 opening a film and closing it put the sliders back to "any"
// while the feed stayed filtered (119 results from 1990, slider at 1920).
test("filters keep their value after opening a film", async ({ page }) => {
    await page.goto("/feed");
    const openFilters = page.getByRole("button", { name: new RegExp(`^${es.ui.filters}`) });
    const yearMin = page.getByLabel(es.filters.year_min);
    await openFilters.click();
    await yearMin.fill("1990");
    await page.getByRole("button", { name: es.filters.apply }).click();

    const summary = page.getByText(new RegExp(`${es.feed_meta.filtered_view} · [1-9]`));
    await expect(summary).toBeVisible({ timeout: 20_000 });

    await page.getByTestId("feed-carousel").first().getByRole("link").first().click();
    await page.getByRole("dialog").getByRole("button", { name: es.ui.close }).click();
    await expect(page.getByRole("dialog")).toHaveCount(0);

    await expect(summary).toBeVisible();
    await openFilters.click();
    await expect(yearMin).toHaveValue("1990");
});

// Until 2026-12-22 the inspector offered to add a saved film again, and nothing removed it.
test("a film found by title goes to the watchlist and comes off it", async ({ page }) => {
    // Hancock scores under 55, so the guest carousel never offers it as one of the 15.
    await page.goto("/feed");
    await page.getByRole("button", { name: es.ui.magic_box, exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: es.mb.mode_title }).click();
    await page.getByLabel(es.ui.mb_search_label).fill("Hancock");
    await page.getByRole("button", { name: "Hancock", exact: true }).first().click();
    // The hero behind it has a save button too.
    const panel = page.getByRole("dialog", { name: "Hancock" });
    await panel.getByRole("button", { name: es.film.save }).click();
    await expect(panel.getByRole("button", { name: es.film.unsave })).toBeVisible();

    await page.goto("/watch");
    await page.getByRole("link", { name: "Hancock" }).click();
    await panel.getByRole("button", { name: es.film.unsave }).click();
    await expect(panel.getByRole("button", { name: es.film.save })).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(page.getByRole("link", { name: "Hancock" })).toHaveCount(0);
});

// Until 2026-12-23 the film opened in a window over the page: seeing the next one took closing it first.
test("on a wide screen the next film opens with the panel still there", async ({ page }) => {
    await page.goto("/feed");
    const films = page.getByTestId("feed-carousel").first().getByRole("link");
    const panel = page.getByRole("dialog");
    await films.nth(0).click();
    await expect(panel.getByRole("heading")).toHaveText((await films.nth(0).textContent())!);
    await films.nth(1).click();
    await expect(panel.getByRole("heading")).toHaveText((await films.nth(1).textContent())!);
    // The filters opened under the panel: a dark page with nothing to press.
    await page.getByRole("button", { name: es.ui.filters, exact: true }).click();
    await expect(page.getByRole("dialog", { name: es.ui.filters })).toBeVisible();
    await expect(panel).toHaveCount(1);
    await page.keyboard.press("Escape");
    await expect(panel).toHaveCount(0);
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

// Until 2026-12-22 the hover buttons were invisible but tappable on a phone: touching
// the right 34 of a poster's 118 px dismissed the film or marked it as seen.
test.describe("on a touch screen", () => {
    test.use({ viewport: { width: 375, height: 812 }, isMobile: true, hasTouch: true });

    test("the edge of a poster opens the film", async ({ page }) => {
        const sent: string[] = [];
        page.on("request", (r) => {
            if (/\/(reject|watched)/.test(r.url())) sent.push(r.url());
        });
        await page.goto("/feed");
        const poster = page.getByTestId("feed-carousel").first().locator("article .poster-art").first();
        await poster.scrollIntoViewIfNeeded();
        const box = (await poster.boundingBox())!;
        await page.touchscreen.tap(box.x + box.width - 8, box.y + box.height * 0.3);

        await expect(page.getByRole("dialog")).toBeVisible();
        expect(sent).toEqual([]);
    });
});
