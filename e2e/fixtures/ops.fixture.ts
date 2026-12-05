import { execFile } from "node:child_process";
import http from "node:http";
import path from "node:path";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
import { expect, type APIRequestContext, type APIResponse } from "@playwright/test";
import { resolveBackendPython, resolveDatabaseUrl } from "./env";
import { E2E_API_ORIGIN } from "./test-data";

export const SEED_MANAGER_CREDENTIALS = {
  email: "manager@local.grocerystore.ie",
  password: "ManagerLocal123!",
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

export async function loginStoreManagerToken(
  request: APIRequestContext,
  apiBaseUrl: string = E2E_API_ORIGIN,
): Promise<string> {
  const resp = await request.post(`${apiBaseUrl}/api/v1/auth/login`, {
    data: SEED_MANAGER_CREDENTIALS,
  });
  expect(resp.status(), await resp.text()).toBe(200);
  const body = (await resp.json()) as { access_token: string };
  return body.access_token;
}

export async function adminApiRequest(
  request: APIRequestContext,
  method: "GET" | "POST" | "PATCH",
  urlPath: string,
  token: string,
  data?: Record<string, unknown>,
  apiBaseUrl: string = E2E_API_ORIGIN,
): Promise<APIResponse> {
  const headers = { Authorization: `Bearer ${token}` };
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

export async function runOutboxWorkerOnce(sesEndpointUrl: string): Promise<void> {
  const backendDir = path.resolve(__dirname, "../../backend");
  await execFileAsync(resolveBackendPython(), ["-m", "app.worker", "--once"], {
    cwd: backendDir,
    timeout: 30_000,
    env: {
      ...process.env,
      APP_ENV: "local",
      APP_DEBUG: "false",
      DATABASE_URL: resolveDatabaseUrl(),
      ENABLE_LOCAL_PAYMENT_SIMULATION: "true",
      STRIPE_SECRET_KEY: "",
      STRIPE_PUBLISHABLE_KEY: "",
      STRIPE_WEBHOOK_SECRET: "",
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
