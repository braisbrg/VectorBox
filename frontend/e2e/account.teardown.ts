import { expect, test as teardown } from "@playwright/test";
import { AUTH_FILE } from "./support";

teardown.use({ storageState: AUTH_FILE });

// Leaves no test rows behind, so every run starts from an empty account. The Clerk user stays.
teardown("delete the test account's data", async ({ page }) => {
    // /privacy loads Clerk and calls no endpoint that would create the row again.
    await page.goto("/privacy");
    await page.waitForFunction(() => window.Clerk?.session);
    const status = await page.evaluate(async () => {
        const token = await window.Clerk.session!.getToken();
        const res = await fetch("/api/users/me", { method: "DELETE", headers: { Authorization: `Bearer ${token}` } });
        return res.status;
    });
    expect(status, "429 = the endpoint allows 5 deletions an hour").toBe(200);
});
