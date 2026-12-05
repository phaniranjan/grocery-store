import fs from "node:fs";
import path from "node:path";
import { defineConfig, devices } from "@playwright/test";

function resolveBackendPython(): string {
  const configured = process.env.E2E_PYTHON?.trim();
  if (configured) {
    return configured;
  }
  const winVenv = path.resolve(__dirname, "../backend/.venv/Scripts/python.exe");
  if (fs.existsSync(winVenv)) {
    return winVenv;
  }
  const unixVenv = path.resolve(__dirname, "../backend/.venv/bin/python");
  if (fs.existsSync(unixVenv)) {
    return unixVenv;
  }
  return "python";
}

const baseURL = process.env.E2E_BASE_URL?.trim() || "http://localhost:3000";
const apiBaseURL = process.env.E2E_API_BASE_URL?.trim() || "http://127.0.0.1:8000";
const databaseURL =
  process.env.E2E_DATABASE_URL?.trim() ||
  process.env.DATABASE_URL?.trim() ||
  "postgresql+asyncpg://grocery_user:grocery_dev_password@localhost:5432/grocery_store";
const backendPython = resolveBackendPython();
const webCommand =
  process.env.E2E_WEB_COMMAND?.trim() ||
  (process.env.CI
    ? "npm run start -- -H localhost -p 3000"
    : "npm run dev -- -H localhost -p 3000");

export default defineConfig({
  testDir: "./specs",
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  timeout: 45_000,
  expect: {
    timeout: 10_000,
  },
  reporter: process.env.CI
    ? [["list"], ["html", { open: "never", outputFolder: "playwright-report" }]]
    : [["list"], ["html", { open: "never" }]],
  globalSetup: "./global-setup.ts",
  outputDir: "./test-results",
  use: {
    baseURL,
    trace: "on-first-retry",
    screenshot: "only-on-failure",
    video: "retain-on-failure",
  },
  projects: [
    {
      name: "local-simulated-chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
  webServer: [
    {
      command: `"${backendPython}" -m uvicorn app.main:app --host 127.0.0.1 --port 8000`,
      cwd: "../backend",
      url: `${apiBaseURL}/health/ready`,
      timeout: 60_000,
      reuseExistingServer: !process.env.CI,
      stdout: "pipe",
      stderr: "pipe",
      env: {
        ...process.env,
        APP_ENV: "local",
        APP_DEBUG: "false",
        DATABASE_URL: databaseURL,
        ENABLE_LOCAL_PAYMENT_SIMULATION: "true",
        STRIPE_SECRET_KEY: "",
        STRIPE_PUBLISHABLE_KEY: "",
        STRIPE_WEBHOOK_SECRET: "",
        LOGIN_RATE_LIMIT_REQUESTS: "1000",
        PASSWORD_RESET_RATE_LIMIT_REQUESTS: "1000",
      },
    },
    {
      command: webCommand,
      cwd: "../web",
      url: `${baseURL}/catalogue`,
      timeout: 90_000,
      reuseExistingServer: !process.env.CI,
      stdout: "pipe",
      stderr: "pipe",
      env: {
        ...process.env,
        API_BASE_URL: apiBaseURL,
        NEXT_PUBLIC_API_BASE_URL: apiBaseURL,
        APP_ORIGIN: baseURL,
        NEXT_PUBLIC_APP_ENV: "local",
        WEB_SESSION_SECRET:
          process.env.WEB_SESSION_SECRET ||
          "e2e-test-web-session-secret-at-least-32-chars!",
      },
    },
  ],
});
