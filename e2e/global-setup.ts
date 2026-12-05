import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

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

export default async function globalSetup(): Promise<void> {
  const backendDir = path.resolve(__dirname, "../backend");
  const pythonExe = resolveBackendPython();
  const databaseURL =
    process.env.E2E_DATABASE_URL?.trim() ||
    process.env.DATABASE_URL?.trim() ||
    "postgresql+asyncpg://grocery_user:grocery_dev_password@localhost:5432/grocery_store";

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
