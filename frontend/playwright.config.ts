import { existsSync } from "node:fs";
import path from "node:path";
import { defineConfig, devices } from "@playwright/test";

// The Clerk development keys live in the root .env that docker compose reads.
const envFile = path.join(__dirname, "../.env");
if (existsSync(envFile)) process.loadEnvFile(envFile);

// Needs the stack running on :3000. By hand only: it signs in through Clerk.
export default defineConfig({
    testDir: "./e2e",
    workers: 1,
    timeout: 60_000,
    reporter: [["html", { outputFolder: "e2e/reports", open: "never" }], ["list"]],
    use: {
        ...devices["Desktop Chrome"],
        viewport: { width: 1440, height: 900 },
        baseURL: "http://localhost:3000",
        locale: "es-ES",
        screenshot: "only-on-failure",
    },
    projects: [
        { name: "account", testMatch: "account.setup.ts", teardown: "cleanup" },
        { name: "cleanup", testMatch: "account.teardown.ts" },
        { name: "flows", testMatch: "*.spec.ts", dependencies: ["account"] },
    ],
});
