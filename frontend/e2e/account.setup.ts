import { createClerkClient } from "@clerk/nextjs/server";
import { clerk, clerkSetup } from "@clerk/testing/playwright";
import { expect, test as setup } from "@playwright/test";
import es from "../messages/es.json";
import { AUTH_FILE, TEST_EMAIL } from "./support";

setup.describe.configure({ mode: "serial" });

setup("the Clerk test user exists", async () => {
    const secretKey = process.env.CLERK_SECRET_KEY ?? "";
    // These tests create and wipe an account: never against real users.
    expect(secretKey.startsWith("sk_test_"), "CLERK_SECRET_KEY must be a development key").toBe(true);
    await clerkSetup();

    const { users } = createClerkClient({ secretKey });
    const { data } = await users.getUserList({ emailAddress: [TEST_EMAIL] });
    if (data.length === 0) {
        await users.createUser({
            emailAddress: [TEST_EMAIL],
            username: "vectorbox_e2e",
            skipPasswordRequirement: true, // signs in with a server-side token
            skipLegalChecks: true, // nobody accepted the terms, so none is recorded
            privateMetadata: { e2eTestUser: true },
        });
    } else {
        expect(data[0].privateMetadata.e2eTestUser).toBe(true);
    }
});

// Until 2026-11-21 a guest who signed in through the ordinary door lost every rating.
setup("a guest's ratings follow them into their account", async ({ page }) => {
    await page.goto("/onboarding");
    await page.getByRole("button", { name: es.gonb.sel_rate }).click();
    await page.getByRole("button", { name: es.gonb.continue }).click();

    let firstFilm = 0;
    for (let i = 0; i < 15; i++) {
        const saved = page.waitForResponse((r) => r.url().endsWith("/api/onboarding/rate"));
        await page.getByRole("button", { name: es.gonb.loved }).click();
        const response = await saved;
        expect(response.status()).toBe(200);
        firstFilm ||= response.request().postDataJSON().tmdb_id;
    }

    const claim = page.waitForResponse((r) => r.url().endsWith("/api/auth/claim-anonymous"));
    await page.getByRole("button", { name: es.gonb.save_profile }).first().click();
    await page.waitForURL("**/login?migrate=true");
    await clerk.signIn({ page, emailAddress: TEST_EMAIL });

    const claimed = await (await claim).json();
    await page.waitForURL("**/feed**");
    // Saved before any check, so the cleanup can run even if one fails.
    await page.context().storageState({ path: AUTH_FILE });

    expect(claimed).toMatchObject({ migrated: true, ratings_transferred: 15 });
    await page.goto(`/movie/${firstFilm}`);
    await expect(page.getByRole("heading", { name: es.dossier.your_rating })).toBeVisible();
    await expect(page.getByRole("status").filter({ hasText: "5★" })).toBeVisible();
});
