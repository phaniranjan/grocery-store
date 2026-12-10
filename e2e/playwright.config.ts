import { defineConfig, devices } from "@playwright/test";
import { resolveBackendPython, resolveDatabaseUrl } from "./fixtures/env";

const baseURL = process.env.E2E_BASE_URL?.trim() || "http://localhost:3000";
const apiBaseURL = process.env.E2E_API_BASE_URL?.trim() || "http://127.0.0.1:8000";
const offApiBaseURL = process.env.E2E_OFF_API_BASE_URL?.trim() || "http://127.0.0.1:8003";
const stripeWebURL = process.env.E2E_STRIPE_BASE_URL?.trim() || "http://localhost:3001";
const stripeApiBaseURL = process.env.E2E_STRIPE_API_BASE_URL?.trim() || "http://127.0.0.1:8002";
const stripeBackendURL =
  process.env.E2E_STRIPE_BACKEND_BASE_URL?.trim() || "http://127.0.0.1:8001";
const databaseURL = resolveDatabaseUrl();
const backendPython = resolveBackendPython();
const webSessionSecret =
  process.env.WEB_SESSION_SECRET || "e2e-test-web-session-secret-at-least-32-chars!";
const webCommand3000 =
  process.env.E2E_WEB_COMMAND?.trim() ||
  (process.env.CI
    ? "npm run start -- -H localhost -p 3000"
    : "npm run dev -- -H localhost -p 3000");
const webCommand3001 =
  process.env.E2E_STRIPE_WEB_COMMAND?.trim() || "npm run start -- -H localhost -p 3001";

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
      testIgnore: /.*\.stripe\.spec\.ts/,
      use: { ...devices["Desktop Chrome"], baseURL },
    },
    {
      name: "stripe-mocked-chromium",
      testMatch: /.*\.stripe\.spec\.ts/,
      use: { ...devices["Desktop Chrome"], baseURL: stripeWebURL },
    },
  ],
  webServer: [
    {
      command: `"${backendPython}" mocks/fake_stripe_server.py`,
      cwd: ".",
      url: `${stripeApiBaseURL}/health`,
      timeout: 30_000,
      reuseExistingServer: !process.env.CI,
      stdout: "pipe",
      stderr: "pipe",
      env: {
        ...process.env,
        FAKE_STRIPE_HOST: "127.0.0.1",
        FAKE_STRIPE_PORT: "8002",
      },
    },
    {
      command: `"${backendPython}" mocks/fake_openfoodfacts_server.py`,
      cwd: ".",
      url: `${offApiBaseURL}/health`,
      timeout: 30_000,
      reuseExistingServer: !process.env.CI,
      stdout: "pipe",
      stderr: "pipe",
      env: {
        ...process.env,
        FAKE_OFF_HOST: "127.0.0.1",
        FAKE_OFF_PORT: "8003",
      },
    },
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
        REGISTER_RATE_LIMIT_REQUESTS: "1000",
        PASSWORD_RESET_RATE_LIMIT_REQUESTS: "1000",
        PASSWORD_RESET_CONFIRM_RATE_LIMIT_REQUESTS: "1000",
        OPENFOODFACTS_BASE_URL: offApiBaseURL,
        OPENFOODFACTS_RATE_LIMIT_REQUESTS: "1000",
        OPENFOODFACTS_MAX_RETRIES: "1",
      },
    },
    {
      command: webCommand3000,
      cwd: "../web",
      url: baseURL,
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
        WEB_SESSION_SECRET: webSessionSecret,
      },
    },
    {
      command: `"${backendPython}" -m uvicorn app.main:app --host 127.0.0.1 --port 8001`,
      cwd: "../backend",
      url: `${stripeBackendURL}/health/ready`,
      timeout: 60_000,
      reuseExistingServer: !process.env.CI,
      stdout: "pipe",
      stderr: "pipe",
      env: {
        ...process.env,
        APP_ENV: "local",
        APP_DEBUG: "false",
        DATABASE_URL: databaseURL,
        ENABLE_LOCAL_PAYMENT_SIMULATION: "false",
        STRIPE_SECRET_KEY: "sk_test_e2e_mock",
        STRIPE_PUBLISHABLE_KEY: "pk_test_e2e_mock",
        STRIPE_WEBHOOK_SECRET: "whsec_test_e2e_mock",
        STRIPE_API_BASE_URL: stripeApiBaseURL,
        STRIPE_TIMEOUT_SECONDS: "1.5",
        LOGIN_RATE_LIMIT_REQUESTS: "1000",
        REGISTER_RATE_LIMIT_REQUESTS: "1000",
        PASSWORD_RESET_RATE_LIMIT_REQUESTS: "1000",
        PASSWORD_RESET_CONFIRM_RATE_LIMIT_REQUESTS: "1000",
        OPENFOODFACTS_BASE_URL: offApiBaseURL,
        OPENFOODFACTS_RATE_LIMIT_REQUESTS: "1000",
        OPENFOODFACTS_MAX_RETRIES: "1",
      },
    },
    {
      command: webCommand3001,
      cwd: "../web",
      url: stripeWebURL,
      timeout: 90_000,
      reuseExistingServer: !process.env.CI,
      stdout: "pipe",
      stderr: "pipe",
      env: {
        ...process.env,
        API_BASE_URL: stripeBackendURL,
        NEXT_PUBLIC_API_BASE_URL: stripeBackendURL,
        APP_ORIGIN: stripeWebURL,
        NEXT_PUBLIC_APP_ENV: "local",
        WEB_SESSION_SECRET: webSessionSecret,
      },
    },
  ],
});
