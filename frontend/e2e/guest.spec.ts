import { expect, test } from "@playwright/test";
import es from "../messages/es.json";

// Until 2026-12-25 a title typed on the landing led to another page, and a film's own page was the sign-in screen.
test("a visitor searches by title, reads the film and goes on to its director", async ({ page }) => {
    await page.goto("/try/magic"); // the old address of the search
    expect(new URL(page.url()).pathname).toBe("/");
    await page.getByRole("button", { name: es.land.mode_title }).click();
    await page.getByLabel(es.land.ph_title).fill("Solaris");
    await page.getByRole("button", { name: es.land.go, exact: true }).click();
    await expect(page.getByText(es.land.like.replace("{x}", "Solaris (1972)"))).toBeVisible();

    await page.getByRole("article").first().getByRole("link").click();
    const panel = page.getByRole("dialog");
    await expect(panel.getByText("IMDb")).toBeVisible();
    await expect(panel.locator('a[href^="/why"]')).toHaveCount(0); // that one is about a profile
    const title = await panel.getByRole("heading").innerText();
    await panel.getByRole("link", { name: es.film.page }).click();

    await page.waitForURL("**/movie/**");
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(title, { ignoreCase: true });
    await expect(page.getByRole("link", { name: es.film.sign_up })).toBeVisible();
    // Nothing about their taste either: a visitor has none on record.
    await expect(page.getByRole("heading", { name: new RegExp(`${es.dossier.seen_ask.replace("?", "\\?")}|${es.dossier.why_title}`) })).toHaveCount(0);

    await page.locator('a[href^="/director"]').first().click();
    await page.waitForURL("**/director/**");
    await expect(page.getByRole("article").first()).toBeVisible();
});

test("the first posters are in the page the server sends", async ({ request }) => {
    const html = await (await request.get("/", { headers: { "Accept-Language": "es" } })).text();
    expect(html.match(/<article/g)?.length).toBeGreaterThan(10);
    const film = await (await request.get("/movie/593", { headers: { "Accept-Language": "es" } })).text();
    expect(film).toContain("<title>Solaris (1972) · VectorBox</title>");
});
