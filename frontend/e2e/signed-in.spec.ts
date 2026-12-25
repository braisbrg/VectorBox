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
    await page.getByRole("button", { name: es.mb.topbar }).click();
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

// 2026-12-24: four rows waited behind a button. All of them show, and coming back from a film finds the page as it was.
test("the feed shows every row, and keeps your place when you come back", async ({ page }) => {
    await page.goto("/feed");
    const rows = page.getByTestId("feed-carousel");
    await expect.poll(() => rows.count()).toBeGreaterThan(5);
    const all = await rows.count();
    await rows.last().getByRole("link").first().click();
    await page.getByRole("dialog").getByRole("link", { name: es.film.page }).click();
    await page.waitForURL("**/movie/**");
    await page.goBack();
    await expect(rows).toHaveCount(all);
    await expect(rows.last()).toBeInViewport();
});

// 2026-12-24: the bar looked like any search box, with a Mac shortcut on every keyboard.
test("an example in the bar searches at once and keeps the earlier searches", async ({ page }) => {
    let sent = "";
    await page.route("**/api/search/natural", (route) => {
        sent = route.request().postDataJSON().query;
        return route.fulfill({ json: { results: [], intent: { semantic_query: "x", reasoning: "" } } });
    });
    await page.addInitScript(() => {
        localStorage.setItem("vb_mb_recents", '["una de antes"]');
        localStorage.setItem("vb_mb_mode", "title");
    });
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto("/feed");
    const example = page.locator("header").getByRole("button", { name: "“" }).first();
    const sentence = (await example.textContent())!.trim().slice(1, -1);
    await example.click();
    await expect(page.getByLabel(es.ui.mb_search_label)).toHaveValue(sentence);
    await expect.poll(() => sent).toBe(sentence);
    expect(await page.evaluate(() => localStorage.getItem("vb_mb_recents"))).toBe(JSON.stringify([sentence, "una de antes"]));
});

// Until 2026-12-24 the examples were the same eight every day.
test("the examples change every day and all of them get their turn", async ({ page }) => {
    const seen = new Set<string>();
    for (const day of [0, 1, 2, 3]) {
        // The visitor's offset and not the clock: with another date Clerk takes the session for expired.
        await page.addInitScript((days) => {
            Date.prototype.getTimezoneOffset = () => -days * 24 * 60;
        }, day);
        await page.goto("/mb");
        const examples = page.locator("main").getByRole("button", { name: "“" });
        await expect(examples).toHaveCount(6);
        // The server draws the first six; the page changes them for today's.
        await expect.poll(async () => (await examples.allTextContents()).some((s) => seen.has(s))).toBe(false);
        for (const s of await examples.allTextContents()) seen.add(s);
    }
    const written = Object.entries(es.mb).filter(([key]) => key.startsWith("sug_")).map(([, s]) => `“${s}”`);
    expect([...seen].sort()).toEqual(written.sort());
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

// Until 2026-12-24 the panel wrote both as plain text; actors had no page at all.
for (const role of ["director", "actor"]) test(`the panel leads to the ${role}'s page, with that film in it`, async ({ page }) => {
    await page.goto("/feed");
    const film = page.getByTestId("feed-carousel").first().getByRole("link").first();
    const title = (await film.textContent())!;
    await film.click();
    const person = page.getByRole("dialog").locator(`a[href^="/${role}/"]`).first();
    const name = (await person.textContent())!;
    await person.click();
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(name, { timeout: 20_000 });
    await expect(page.locator("main").getByRole("link", { name: title, exact: true })).toBeVisible();
    await expect(page.getByRole("dialog")).toHaveCount(0);
});

// Until 2026-12-24 a long biography ended in "…" after four lines, with no way to read the rest.
test("a long biography opens in full, and leads to Wikipedia", async ({ page }) => {
    await page.goto("/director/Christopher%20Nolan");
    const more = page.getByRole("button", { name: es.dir.bio_more });
    await expect(more).toHaveAttribute("aria-expanded", "false", { timeout: 20_000 });
    const biography = page.locator("main header p.whitespace-pre-line");
    const hidden = () => biography.evaluate((p) => p.scrollHeight - p.clientHeight);
    expect(await hidden()).toBeGreaterThan(0);
    await more.click();
    expect(await hidden()).toBe(0);
    await expect(page.getByRole("button", { name: es.dir.bio_less })).toBeVisible();
    await expect(page.getByRole("link", { name: "Wikipedia" })).toHaveAttribute("href", /\/eswiki,enwiki,eswiki\/Q25191$/);
});

// Until 2026-12-25 the page only said "seen": no rating could be given there, and a mark made by mistake stayed.
test("a film is rated from its page, half stars too, and the mark comes off", async ({ page }) => {
    await page.goto("/movie/8960"); // Hancock: see the watchlist test
    const ask = page.getByRole("heading", { name: es.dossier.seen_ask });
    const given = page.getByRole("status").filter({ hasText: "3,5★" });
    await expect(ask).toBeVisible({ timeout: 20_000 });
    await page.getByRole("button", { name: es.dossier.star.replace("{n}", "4") }).click({ position: { x: 5, y: 16 } });
    await expect(given).toBeVisible();
    const undo = page.getByRole("button", { name: es.dossier.undo });
    await expect(undo).toBeVisible();
    // It has reached the server, and has not only been drawn.
    await page.reload();
    await expect(given).toBeVisible({ timeout: 20_000 });

    await undo.click();
    await expect(ask).toBeVisible();
    await page.reload();
    await expect(ask).toBeVisible({ timeout: 20_000 });
    await expect(given).toHaveCount(0);
});

// Until 2026-12-25 a person had one trade per page with no way to the others, and shorts and documentaries mixed with the features.
test("a person's page filters their films and leads to their other trades", async ({ page }) => {
    await page.goto("/director/Martin%20Scorsese");
    const films = page.locator("main article");
    const all = page.getByRole("button", { name: new RegExp(`^${es.dir.show_all} \\d+$`) });
    await expect(all).toHaveAttribute("aria-pressed", "true", { timeout: 20_000 });
    const total = await films.count();
    await expect(all).toHaveText(`${es.dir.show_all} ${total}`);

    let kinds = 0;
    for (const kind of [es.dir.show_feature, es.dir.show_documentary, es.dir.show_short]) {
        const only = page.getByRole("button", { name: new RegExp(`^${kind} \\d+$`) });
        await only.click();
        const shown = await films.count();
        await expect(only).toHaveText(`${kind} ${shown}`);
        kinds += shown;
    }
    expect(kinds).toBe(total);

    await page.getByRole("navigation", { name: es.dir.trades }).getByRole("link", { name: es.dir.trade_actor }).click();
    await page.waitForURL("**/actor/Martin%20Scorsese");
    await expect(page.getByRole("link", { name: es.dir.trade_actor })).toHaveAttribute("aria-current", "page", { timeout: 20_000 });
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("Martin Scorsese");
    await expect(all).toHaveAttribute("aria-pressed", "true");
});

// Until 2026-12-24 the arrow jumped to another place on folding, squeezed against the logo.
test("the button that folds the sidebar unfolds it from the same spot", async ({ page }) => {
    await page.goto("/feed");
    const fold = page.getByRole("button", { name: es.aria.collapse_sidebar });
    const box = (await fold.boundingBox())!;
    const press = () => page.mouse.click(box.x + 20, box.y + box.height / 2);
    await press();
    await expect(page.getByRole("button", { name: es.aria.expand_sidebar })).toHaveAttribute("aria-expanded", "false");
    await press();
    await expect(fold).toHaveAttribute("aria-expanded", "true");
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
