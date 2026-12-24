import { expect, test } from "@playwright/test";
import es from "../messages/es.json";

// Until 2026-12-23 a visitor who searched by title was sent to the film's page, which is the sign-in screen for them.
test("a visitor who finds a film by title can read about it", async ({ page }) => {
    await page.goto("/try/magic");
    await page.getByRole("button", { name: es.mb.mode_title }).click();
    await page.getByLabel(es.ui.mb_search_label).fill("Hancock");
    await page.getByRole("button", { name: "Hancock", exact: true }).first().click();

    const panel = page.getByRole("dialog");
    await expect(panel.getByRole("heading", { name: "Hancock" })).toBeVisible();
    await expect(panel.getByText("IMDb")).toBeVisible();
    // Their own page and the breakdown ask for an account, so neither is offered.
    await expect(panel.locator('a[href^="/movie"], a[href^="/why"], a[href^="/director"]')).toHaveCount(0);
    expect(new URL(page.url()).pathname).toBe("/try/magic");
});
