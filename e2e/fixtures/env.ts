import fs from "node:fs";
import path from "node:path";

export function resolveBackendPython(): string {
  const configured = process.env.E2E_PYTHON?.trim();
  if (configured) {
    return configured;
  }
  const winVenv = path.resolve(__dirname, "../../backend/.venv/Scripts/python.exe");
  if (fs.existsSync(winVenv)) {
    return winVenv;
  }
  const unixVenv = path.resolve(__dirname, "../../backend/.venv/bin/python");
  if (fs.existsSync(unixVenv)) {
    return unixVenv;
  }
  return "python";
}

export function resolveDatabaseUrl(): string {
  return (
    process.env.E2E_DATABASE_URL?.trim() ||
    process.env.DATABASE_URL?.trim() ||
    "postgresql+asyncpg://grocery_user:grocery_dev_password@localhost:5432/grocery_store"
  );
}
