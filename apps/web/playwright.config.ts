import { defineConfig, devices } from "@playwright/test";

/**
 * End-to-end tests against the complete local stack: the built web app served by the Worker
 * (`npm start`), emulated D1 and R2, local development authentication and the synthetic
 * lessons ingested through the real upload protocol.
 */
// A separate port and state directory: the tests never touch the data of a running `npm start`.
const E2E_PORT = "8788";
const baseURL = process.env.E2E_BASE_URL ?? `http://127.0.0.1:${E2E_PORT}`;

export default defineConfig({
  testDir: "e2e",
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI === undefined ? 0 : 1,
  reporter: process.env.CI === undefined ? "list" : [["list"], ["html", { open: "never" }]],
  use: {
    baseURL,
    trace: "retain-on-failure",
    launchOptions: { args: ["--autoplay-policy=no-user-gesture-required"] },
  },
  projects: [
    { name: "desktop-chromium", use: { ...devices["Desktop Chrome"] } },
    { name: "mobile-chromium", use: { ...devices["Pixel 7"] } },
  ],
  webServer: {
    // Run the start script directly (not through npm) so the shutdown signal reaches it;
    // it stops wrangler and its own children on SIGTERM.
    command: "node ../../scripts/local/start.mjs",
    env: { DLS_LOCAL_PORT: E2E_PORT, DLS_LOCAL_STATE: ".wrangler/e2e-state" },
    url: `${baseURL}/api/v1/health`,
    reuseExistingServer: process.env.CI === undefined,
    timeout: 180_000,
    gracefulShutdown: { signal: "SIGTERM", timeout: 15_000 },
    stdout: "ignore",
    stderr: "ignore",
  },
});
