import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const webRoot = path.resolve(__dirname, "..");
const repoRoot = path.resolve(webRoot, "..");
const outputPath = path.join(webRoot, "src", "lib", "api", "generated", "schema.d.ts");

function resolvePythonExecutable() {
  const candidates = [
    process.env.PYTHON_BIN,
    path.join(repoRoot, "backend", ".venv", "bin", "python"),
    path.join(repoRoot, "backend", ".venv", "Scripts", "python.exe"),
    "python3",
    "python",
  ].filter(Boolean);

  for (const candidate of candidates) {
    if (candidate === "python3" || candidate === "python" || existsSync(candidate)) {
      return candidate;
    }
  }
  throw new Error("Unable to locate Python executable to export OpenAPI schema.");
}

function parseSpecArg(argv) {
  const idx = argv.indexOf("--spec");
  if (idx !== -1 && argv[idx + 1]) {
    return path.resolve(argv[idx + 1]);
  }
  return null;
}

const providedSpec = parseSpecArg(process.argv.slice(2));
let tempDir = null;
let specPath = providedSpec;

try {
  if (!specPath) {
    tempDir = mkdtempSync(path.join(os.tmpdir(), "grocery-openapi-"));
    specPath = path.join(tempDir, "openapi.json");
    const python = resolvePythonExecutable();
    execFileSync(
      python,
      [path.join(repoRoot, "scripts", "export_openapi.py"), "--output", specPath],
      { stdio: "inherit" },
    );
  }

  const openapiTsBin = path.join(
    webRoot,
    "node_modules",
    ".bin",
    process.platform === "win32" ? "openapi-typescript.cmd" : "openapi-typescript",
  );

  execFileSync(openapiTsBin, [specPath, "-o", outputPath], {
    cwd: webRoot,
    stdio: "inherit",
  });

  // Normalize LF endings so CI diff checks remain OS-independent.
  const normalized = readFileSync(outputPath, "utf8").replace(/\r\n/g, "\n");
  writeFileSync(outputPath, normalized, "utf8");
} finally {
  if (tempDir) {
    rmSync(tempDir, { recursive: true, force: true });
  }
}
