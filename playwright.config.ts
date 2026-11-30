import { existsSync } from "node:fs";
import { defineConfig } from "@playwright/test";

/** Health endpoint of the backend started by `webServer`. */
const BACKEND_HEALTH_URL = "http://127.0.0.1:8765/healthz";
/** Address of the Vite dev server, which also proxies `/ws` to the backend. */
const WEB_URL = "http://127.0.0.1:5173";
/** Upper bound, in milliseconds, for either server to become ready. */
const SERVER_START_TIMEOUT_MS = 120_000;

/**
 * Chromium binary to launch instead of the one bundled with Playwright. It is read from the
 * `PW_CHROMIUM` environment variable and used only when that file exists.
 */
const chromiumPath = process.env.PW_CHROMIUM;
const executablePath =
  chromiumPath !== undefined && chromiumPath !== "" && existsSync(chromiumPath)
    ? chromiumPath
    : undefined;

export default defineConfig({
  testDir: "e2e",
  forbidOnly: Boolean(process.env.CI),
  use: {
    baseURL: WEB_URL,
    trace: "off",
    viewport: { width: 1280, height: 900 },
    launchOptions: { executablePath },
  },
  projects: [{ name: "chromium", use: { browserName: "chromium" } }],
  webServer: [
    {
      command: "uv run --directory backend python -m flowfield",
      url: BACKEND_HEALTH_URL,
      reuseExistingServer: !process.env.CI,
      timeout: SERVER_START_TIMEOUT_MS,
    },
    {
      command: "npx vite --config web/vite.config.ts",
      url: WEB_URL,
      reuseExistingServer: !process.env.CI,
      timeout: SERVER_START_TIMEOUT_MS,
    },
  ],
});
