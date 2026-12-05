import { execFileSync } from "node:child_process";
import path from "node:path";
import { resolveBackendPython, resolveDatabaseUrl } from "./fixtures/env";

export default async function globalSetup(): Promise<void> {
  const backendDir = path.resolve(__dirname, "../backend");
  const pythonExe = resolveBackendPython();
  const databaseURL = resolveDatabaseUrl();

  const env: NodeJS.ProcessEnv = {
    ...process.env,
    APP_ENV: "local",
    APP_DEBUG: "false",
    DATABASE_URL: databaseURL,
    ENABLE_LOCAL_PAYMENT_SIMULATION: "true",
    STRIPE_SECRET_KEY: "",
    STRIPE_PUBLISHABLE_KEY: "",
    STRIPE_WEBHOOK_SECRET: "",
  };

  execFileSync(pythonExe, ["-m", "alembic", "upgrade", "head"], {
    cwd: backendDir,
    env,
    stdio: "inherit",
  });

  execFileSync(pythonExe, ["-m", "scripts.seed_local_dev", "--refresh-catalogue"], {
    cwd: backendDir,
    env,
    stdio: "inherit",
  });
}
