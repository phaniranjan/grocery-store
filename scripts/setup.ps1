param(
    [switch]$SkipE2E,
    [switch]$SkipPlaywrightBrowsers,
    [switch]$SkipDbInit,
    [switch]$RefreshCatalogue,
    [switch]$ForceRecreateVenv,
    [int]$PostgresPort = 0
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "lib\common.ps1")

$repoRoot = Get-RepoRoot
$backendDir = Join-Path $repoRoot "backend"
$webDir = Join-Path $repoRoot "web"
$e2eDir = Join-Path $repoRoot "e2e"

Write-Host ""
Write-Host "=== Grocery Store - Reproducible Local Setup (Windows) ===" -ForegroundColor White
Write-Host ""

# 1. Verify required core runtimes (Python >= 3.12, Node.js, npm)
$pyInfo = Get-PythonInfo -RepoRoot $repoRoot -MinMajor 3 -MinMinor 12
if (-not ($pyInfo.Found -and $pyInfo.MeetsMinimum)) {
    Write-StatusLine -Level "FAIL" -Label "Python (>=3.12)" -Message "Missing Python 3.12+."
    Write-Host "Install Python 3.12+: winget install Python.Python.3.12" -ForegroundColor Yellow
    exit 1
}
Ensure-DirectoryInProcessPath -ExecutablePath $pyInfo.Path
Write-StatusLine -Level "PASS" -Label "Python" -Message ("v{0} ({1})" -f $pyInfo.Version, $pyInfo.Path)

$nodeInfo = Get-NodeInfo -MinMajor 20 -RecommendedMajor 22
if (-not ($nodeInfo.Found -and $nodeInfo.MeetsMinimum)) {
    Write-StatusLine -Level "FAIL" -Label "Node.js (>=20)" -Message "Missing Node.js 20+ (22 LTS recommended)."
    Write-Host "Install Node.js 22 LTS: winget install OpenJS.NodeJS.LTS" -ForegroundColor Yellow
    exit 1
}
Ensure-DirectoryInProcessPath -ExecutablePath $nodeInfo.Path
Write-StatusLine -Level "PASS" -Label "Node.js" -Message ("{0} ({1})" -f $nodeInfo.Version, $nodeInfo.Path)

$npmInfo = Get-NpmInfo
if (-not $npmInfo.Found) {
    Write-StatusLine -Level "FAIL" -Label "npm" -Message "Missing npm."
    Write-Host "Install Node.js 22 LTS (includes npm): winget install OpenJS.NodeJS.LTS" -ForegroundColor Yellow
    exit 1
}
Ensure-DirectoryInProcessPath -ExecutablePath $npmInfo.Path
Write-StatusLine -Level "PASS" -Label "npm" -Message ("v{0} ({1})" -f $npmInfo.Version, $npmInfo.Path)

# 2. Create missing env files without overwriting developer overrides
$rootEnvExample = Join-Path $repoRoot ".env.example"
$rootEnv = Join-Path $repoRoot ".env"
if (-not (Test-Path -LiteralPath $rootEnv)) {
    Copy-Item -LiteralPath $rootEnvExample -Destination $rootEnv
    Write-StatusLine -Level "PASS" -Label "Root .env" -Message "Created from .env.example"
} else {
    Write-StatusLine -Level "INFO" -Label "Root .env" -Message "Already exists; preserved without modification"
}

$webEnvExample = Join-Path $webDir ".env.example"
$webEnvLocal = Join-Path $webDir ".env.local"
$webEnv = Join-Path $webDir ".env"
if (-not (Test-Path -LiteralPath $webEnvLocal) -and -not (Test-Path -LiteralPath $webEnv)) {
    Copy-Item -LiteralPath $webEnvExample -Destination $webEnvLocal
    Write-StatusLine -Level "PASS" -Label "web/.env.local" -Message "Created from web/.env.example"
} else {
    Write-StatusLine -Level "INFO" -Label "Web env" -Message "Existing web env file detected; preserved without modification"
}

$portsConfig = $null
try {
    $portsConfig = Resolve-WorktreePorts -RepoRoot $repoRoot -PostgresPort $PostgresPort
} catch {
    Write-StatusLine -Level "FAIL" -Label "Port config" -Message $_.Exception.Message
    exit 1
}
if ($portsConfig.Errors.Count -gt 0) {
    foreach ($cfgErr in $portsConfig.Errors) {
        Write-StatusLine -Level "FAIL" -Label "Port config" -Message $cfgErr
    }
    exit 1
}
foreach ($cfgWarn in $portsConfig.Warnings) {
    Write-StatusLine -Level "WARN" -Label "Port config" -Message $cfgWarn
}

# 3. Backend virtual environment + packages
$venvDir = Join-Path $backendDir ".venv"
$venvPython = Join-Path $venvDir "Scripts\python.exe"
if ($ForceRecreateVenv -and (Test-Path -LiteralPath $venvDir)) {
    Write-StatusLine -Level "INFO" -Label "Backend .venv" -Message "Removing existing venv per -ForceRecreateVenv..."
    Remove-Item -LiteralPath $venvDir -Recurse -Force
}

if (-not (Test-Path -LiteralPath $venvPython)) {
    Write-StatusLine -Level "INFO" -Label "Backend .venv" -Message ("Creating virtual environment with {0}..." -f $pyInfo.Path)
    & $pyInfo.Path -m venv $venvDir
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to create Python virtual environment in $venvDir."
    }
}

Write-StatusLine -Level "INFO" -Label "Backend deps" -Message "Installing backend editable package + dev dependencies..."
Push-Location $backendDir
try {
    & $venvPython -m pip install --upgrade pip
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to upgrade pip inside backend/.venv."
    }
    & $venvPython -m pip install -e ".[dev]"
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install backend Python dependencies."
    }
} finally {
    Pop-Location
}
Write-StatusLine -Level "PASS" -Label "Backend deps" -Message "Installed into backend/.venv"

# 4. Frontend dependencies (clean reproducible npm ci)
Write-StatusLine -Level "INFO" -Label "Web deps" -Message "Installing web dependencies via npm ci..."
Push-Location $webDir
try {
    & $npmInfo.Path ci
    if ($LASTEXITCODE -ne 0) {
        throw "npm ci failed in $webDir."
    }
} finally {
    Pop-Location
}
Write-StatusLine -Level "PASS" -Label "Web deps" -Message "Installed web/node_modules"

# 5. Playwright E2E dependencies + browser binary
if (-not $SkipE2E) {
    Write-StatusLine -Level "INFO" -Label "E2E deps" -Message "Installing Playwright test dependencies via npm ci..."
    Push-Location $e2eDir
    try {
        & $npmInfo.Path ci
        if ($LASTEXITCODE -ne 0) {
            throw "npm ci failed in $e2eDir."
        }
        if (-not $SkipPlaywrightBrowsers) {
            Write-StatusLine -Level "INFO" -Label "Playwright" -Message "Ensuring Chromium browser binary is installed..."
            $npxPath = Join-Path (Split-Path -Parent $npmInfo.Path) "npx.cmd"
            if (-not (Test-Path -LiteralPath $npxPath)) {
                $npxPath = "npx.cmd"
            }
            & $npxPath playwright install chromium
            if ($LASTEXITCODE -ne 0) {
                throw "Failed to install Playwright Chromium binary."
            }
        }
    } finally {
        Pop-Location
    }
    Write-StatusLine -Level "PASS" -Label "E2E deps" -Message "Playwright workspace ready"
} else {
    Write-StatusLine -Level "INFO" -Label "E2E deps" -Message "Skipped (-SkipE2E)"
}

# 6. PostgreSQL startup, Alembic migrations, and idempotent local seed
if (-not $SkipDbInit) {
    $dbReachable = Test-TcpPort -HostName $portsConfig.PostgresHost -Port $portsConfig.PostgresPort -TimeoutMs 500
    $dockerInfo = Get-DockerInfo

    if (-not $dbReachable) {
        if ($dockerInfo.Installed -and $dockerInfo.ComposeAvailable -and $dockerInfo.DaemonRunning) {
            Write-StatusLine -Level "INFO" -Label "PostgreSQL 16" -Message ("Starting postgres container ({0}) on port {1} via docker compose..." -f $portsConfig.ComposeProjectName, $portsConfig.PostgresPort)
            $dbReachable = Start-ComposePostgresAndWait -DockerPath $dockerInfo.Path -RepoRoot $repoRoot -ProjectName $portsConfig.ComposeProjectName -HostName $portsConfig.PostgresHost -Port $portsConfig.PostgresPort -TimeoutSeconds 60
        }
    }

    if (-not $dbReachable) {
        Write-StatusLine -Level "FAIL" -Label "PostgreSQL 16" -Message ("Database is not reachable at {0}:{1} and Docker Compose could not start it." -f $portsConfig.PostgresHost, $portsConfig.PostgresPort)
        Write-Host ""
        Write-Host "Next steps to provide PostgreSQL 16:" -ForegroundColor Yellow
        Write-Host "  Option A (Recommended): Install & start Docker Desktop ('winget install Docker.DockerDesktop'), then re-run '.\scripts\setup.ps1'." -ForegroundColor Yellow
        Write-Host "  Option B (Native Postgres): Install PostgreSQL 16 ('winget install PostgreSQL.PostgreSQL.16'), create matching user/DB from .env, then re-run '.\scripts\setup.ps1'." -ForegroundColor Yellow
        Write-Host "  Note: Python/Node packages and .env files were set up; re-run '.\scripts\setup.ps1' once PostgreSQL is running to apply migrations & seed data." -ForegroundColor Cyan
        exit 1
    }

    Write-StatusLine -Level "PASS" -Label "PostgreSQL 16" -Message ("Reachable at {0}:{1}" -f $portsConfig.PostgresHost, $portsConfig.PostgresPort)

    Push-Location $backendDir
    try {
        Write-StatusLine -Level "INFO" -Label "Migrations" -Message "Running alembic upgrade head..."
        & $venvPython -m alembic upgrade head
        if ($LASTEXITCODE -ne 0) {
            throw "Alembic migration failed."
        }
        Write-StatusLine -Level "PASS" -Label "Migrations" -Message "Database schema is up to date"

        Write-StatusLine -Level "INFO" -Label "Seed data" -Message "Applying idempotent local dev seed..."
        $seedArgs = @("-m", "scripts.seed_local_dev")
        if ($RefreshCatalogue) {
            $seedArgs += "--refresh-catalogue"
        }
        & $venvPython @seedArgs
        if ($LASTEXITCODE -ne 0) {
            throw "Local seed script failed."
        }
        Write-StatusLine -Level "PASS" -Label "Seed data" -Message "Idempotent seed complete"
    } finally {
        Pop-Location
    }
} else {
    Write-StatusLine -Level "INFO" -Label "Database init" -Message "Skipped (-SkipDbInit)"
}

Write-Host ""
Write-Host "Setup complete!" -ForegroundColor Green
Write-Host "  Start app:          .\scripts\start.ps1"
Write-Host "  Stop app:           .\scripts\stop.ps1"
Write-Host "  Verify environment: .\scripts\doctor.ps1"
Write-Host ""
Write-Host "Local seeded accounts:" -ForegroundColor Cyan
Write-Host "  Customer:      customer@local.grocerystore.ie / CustomerLocal123!"
Write-Host "  Store Manager: manager@local.grocerystore.ie  / ManagerLocal123!"
Write-Host ""
exit 0
