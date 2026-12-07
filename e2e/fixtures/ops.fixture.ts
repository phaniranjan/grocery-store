import { execFile } from "node:child_process";
import http from "node:http";
import path from "node:path";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
import {
  expect,
  type APIRequestContext,
  type APIResponse,
  type Page,
} from "@playwright/test";
import { resolveBackendPython, resolveDatabaseUrl } from "./env";
import { E2E_API_ORIGIN } from "./test-data";

export const SEED_PICKER_CREDENTIALS = {
  email: "picker@local.grocerystore.ie",
  password: "PickerLocal123!",
} as const;

export const SEED_MANAGER_CREDENTIALS = {
  email: "manager@local.grocerystore.ie",
  password: "ManagerLocal123!",
} as const;

export const SEED_ADMIN_CREDENTIALS = {
  email: "admin@local.grocerystore.ie",
  password: "AdminLocal123!",
} as const;

export interface CapturedSesEmail {
  to: string[];
  subject: string;
  bodyText: string;
}

export interface MockSesServerHandle {
  endpointUrl: string;
  emails: CapturedSesEmail[];
  close: () => Promise<void>;
}

export async function loginStaffToken(
  request: APIRequestContext,
  credentials: { email: string; password: string },
  apiBaseUrl: string = E2E_API_ORIGIN,
): Promise<string> {
  const resp = await request.post(`${apiBaseUrl}/api/v1/auth/login`, {
    data: credentials,
  });
  expect(resp.status(), await resp.text()).toBe(200);
  const body = (await resp.json()) as { access_token: string };
  return body.access_token;
}

export async function loginPickerStaffToken(
  request: APIRequestContext,
  apiBaseUrl: string = E2E_API_ORIGIN,
): Promise<string> {
  return loginStaffToken(request, SEED_PICKER_CREDENTIALS, apiBaseUrl);
}

export async function loginStoreManagerToken(
  request: APIRequestContext,
  apiBaseUrl: string = E2E_API_ORIGIN,
): Promise<string> {
  return loginStaffToken(request, SEED_MANAGER_CREDENTIALS, apiBaseUrl);
}

export async function loginAdminToken(
  request: APIRequestContext,
  apiBaseUrl: string = E2E_API_ORIGIN,
): Promise<string> {
  return loginStaffToken(request, SEED_ADMIN_CREDENTIALS, apiBaseUrl);
}

export async function loginAdminPortalViaUi(
  page: Page,
  credentials: { email: string; password: string },
): Promise<void> {
  await page.getByLabel(/work email/i).fill(credentials.email);
  await page.getByLabel(/password/i).fill(credentials.password);
  await page.getByRole("button", { name: /sign in to admin portal/i }).click();
}

export async function adminApiRequest(
  request: APIRequestContext,
  method: "GET" | "POST" | "PATCH",
  urlPath: string,
  token: string,
  data?: Record<string, unknown>,
  apiBaseUrl: string = E2E_API_ORIGIN,
  extraHeaders: Record<string, string> = {},
): Promise<APIResponse> {
  const headers = { Authorization: `Bearer ${token}`, ...extraHeaders };
  if (method === "GET") {
    return request.get(`${apiBaseUrl}${urlPath}`, { headers });
  }
  if (method === "POST") {
    return request.post(`${apiBaseUrl}${urlPath}`, { headers, data });
  }
  return request.patch(`${apiBaseUrl}${urlPath}`, { headers, data });
}

export async function startMockSesServer(): Promise<MockSesServerHandle> {
  const emails: CapturedSesEmail[] = [];
  const server = http.createServer((req, res) => {
    if (req.method === "POST" && req.url === "/v2/email/outbound-emails") {
      const chunks: Buffer[] = [];
      req.on("data", (chunk: Buffer) => chunks.push(chunk));
      req.on("end", () => {
        const raw = Buffer.concat(chunks).toString("utf-8");
        const parsed = JSON.parse(raw) as {
          Destination?: { ToAddresses?: string[] };
          Content?: {
            Simple?: {
              Subject?: { Data?: string };
              Body?: { Text?: { Data?: string } };
            };
          };
        };
        emails.push({
          to: parsed.Destination?.ToAddresses ?? [],
          subject: parsed.Content?.Simple?.Subject?.Data ?? "",
          bodyText: parsed.Content?.Simple?.Body?.Text?.Data ?? "",
        });
        const responsePayload = JSON.stringify({ MessageId: `ses-e2e-${emails.length}` });
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(responsePayload);
      });
      return;
    }
    res.writeHead(404, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ error: "Not found" }));
  });

  await new Promise<void>((resolve) => {
    server.listen(0, "127.0.0.1", () => resolve());
  });
  const addr = server.address();
  if (!addr || typeof addr === "string") {
    throw new Error("Unable to bind ephemeral Mock SES server port.");
  }

  return {
    endpointUrl: `http://127.0.0.1:${addr.port}`,
    emails,
    close: async () => {
      await new Promise<void>((resolve, reject) => {
        server.close((err) => (err ? reject(err) : resolve()));
      });
    },
  };
}

export interface OutboxWorkerRunOptions {
  stripeMode?: boolean;
  reconciliationAlertEmail?: string;
  stripeApiBaseUrl?: string;
}

export async function runOutboxWorkerOnce(
  sesEndpointUrl: string,
  options: OutboxWorkerRunOptions = {},
): Promise<void> {
  const backendDir = path.resolve(__dirname, "../../backend");
  const stripeMode = options.stripeMode ?? false;
  const stripeApiBaseUrl =
    options.stripeApiBaseUrl ??
    (process.env.E2E_STRIPE_API_BASE_URL?.trim() || "http://127.0.0.1:8002");

  await execFileAsync(resolveBackendPython(), ["-m", "app.worker", "--once"], {
    cwd: backendDir,
    timeout: 30_000,
    env: {
      ...process.env,
      APP_ENV: "local",
      APP_DEBUG: "false",
      DATABASE_URL: resolveDatabaseUrl(),
      ENABLE_LOCAL_PAYMENT_SIMULATION: stripeMode ? "false" : "true",
      STRIPE_SECRET_KEY: stripeMode ? "sk_test_e2e_mock" : "",
      STRIPE_PUBLISHABLE_KEY: stripeMode ? "pk_test_e2e_mock" : "",
      STRIPE_WEBHOOK_SECRET: stripeMode ? "whsec_test_e2e_mock" : "",
      ...(stripeMode
        ? {
            STRIPE_API_BASE_URL: stripeApiBaseUrl,
            STRIPE_TIMEOUT_SECONDS: "1.5",
          }
        : {}),
      ...(options.reconciliationAlertEmail
        ? { RECONCILIATION_ALERT_EMAIL: options.reconciliationAlertEmail }
        : {}),
      OUTBOX_BATCH_SIZE: "200",
      SES_ENABLED: "true",
      SES_REGION: "eu-west-1",
      SES_FROM_EMAIL: "orders@grocerystore.ie",
      SES_ACCESS_KEY_ID: "e2e-ses-access-key",
      SES_SECRET_ACCESS_KEY: "e2e-ses-secret-key",
      SES_ENDPOINT_URL: sesEndpointUrl,
    },
  });
}
