import { expect, test } from "@playwright/test";
import en from "../messages/en.json";
import es from "../messages/es.json";

// Until 2026-12-22 Clerk's form was English for everyone, and then stayed Spanish
// after switching back to English.
test("the sign-in form follows the chosen language", async ({ page }) => {
    await page.goto("/explore");
    await page.getByRole("button", { name: "en", exact: true }).first().click();
    await page.goto("/login");
    await expect(page.getByRole("heading", { name: en.land.signin })).toBeVisible();
    await expect(page.getByText("Email address")).toBeVisible();

    await page.goto("/explore");
    await page.getByRole("button", { name: "es", exact: true }).first().click();
    await page.goto("/login");
    await expect(page.getByRole("heading", { name: es.land.signin })).toBeVisible();
    await expect(page.getByText("Correo electrónico")).toBeVisible();
});
