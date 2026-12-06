param(
    [switch]$WithWorker,
    [switch]$ProdWeb,
    [switch]$SkipDbMigrations,
    [int]$TimeoutSeconds = 90
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "lib\common.ps1")

$repoRoot = Get-RepoRoot
$backendDir = Join-Path $repoRoot "backend"
$webDir = Join-Path $repoRoot "web"
$runtimeDir = Join-Path $repoRoot ".local"
$logsDir = Join-Path $runtimeDir "logs"
$pidFile = Join-Path $runtimeDir "runtime.json"

New-Item -ItemType Directory -Path $logsDir -Force | Out-Null

Write-Host ""
Write-Host "=== Grocery Store - Starting Local Stack ===" -ForegroundColor White
Write-Host ""

# 1. Verify one-time setup has been run
$rootEnv = Join-Path $repoRoot ".env"
$venvPython = Join-Path $backendDir ".venv\Scripts\python.exe"
$webModules = Join-Path $webDir "node_modules"
$hasWebEnv = (Test-Path -LiteralPath (Join-Path $webDir ".env.local")) -or (Test-Path -LiteralPath (Join-Path $webDir ".env"))

if (-not (Test-Path -LiteralPath $rootEnv) -or -not $hasWebEnv -or -not (Test-Path -LiteralPath $venvPython) -or -not (Test-Path -LiteralPath $webModules)) {
    Write-StatusLine -Level "FAIL" -Label "Prerequisites" -Message "Workspace setup is incomplete."
    Write-Host "Run one-time setup first: .\scripts\setup.ps1" -ForegroundColor Yellow
    exit 1
}

$npmInfo = Get-NpmInfo
$nodeInfo = Get-NodeInfo -MinMajor 20 -RecommendedMajor 22
if (-not $nodeInfo.Found -or -not $npmInfo.Found) {
    Write-StatusLine -Level "FAIL" -Label "Node.js / npm" -Message "Node.js / npm not found."
    Write-Host "Install Node.js 22 LTS: winget install OpenJS.NodeJS.LTS" -ForegroundColor Yellow
    exit 1
}
Ensure-DirectoryInProcessPath -ExecutablePath $nodeInfo.Path
Ensure-DirectoryInProcessPath -ExecutablePath $npmInfo.Path

# 2. Prevent conflicting duplicate processes from a previous start.ps1 run
if (Test-Path -LiteralPath $pidFile) {
    try {
        $prev = Get-Content -LiteralPath $pidFile -Raw | ConvertFrom-Json
        $stillAlive = $false
        foreach ($prop in @("backendPid", "workerPid", "webPid")) {
            $pidProp = $prev.PSObject.Properties[$prop]
            $pidVal = if ($pidProp) { $pidProp.Value } else { $null }
            if ($pidVal -and (Get-Process -Id ([int]$pidVal) -ErrorAction SilentlyContinue)) {
                $stillAlive = $true
            }
        }
        if ($stillAlive) {
            Write-StatusLine -Level "FAIL" -Label "Already running" -Message "Existing local stack processes are active (see .local/runtime.json)."
            Write-Host "Run .\scripts\stop.ps1 before starting again." -ForegroundColor Yellow
            exit 1
        }
    } catch {
        # Ignore malformed runtime file and overwrite on start
    }
}

$backendBusy = Test-TcpPort -HostName "127.0.0.1" -Port 8000 -TimeoutMs 300
$webBusy = Test-TcpPort -HostName "127.0.0.1" -Port 3000 -TimeoutMs 300
if ($backendBusy -or $webBusy) {
    Write-StatusLine -Level "FAIL" -Label "Port conflict" -Message ("Port(s) in use: 8000={0}, 3000={1}" -f $backendBusy, $webBusy)
    Write-Host "Stop the conflicting service (or run .\scripts\stop.ps1) before starting." -ForegroundColor Yellow
    exit 1
}

# 3. Ensure PostgreSQL is running
$envMap = Read-DotEnvFile -Path $rootEnv
$dbEndpoint = Get-DatabaseEndpointFromEnv -EnvMap $envMap
$dbReachable = Test-TcpPort -HostName $dbEndpoint.Host -Port $dbEndpoint.Port -TimeoutMs 500
$dockerInfo = Get-DockerInfo

if (-not $dbReachable -and $dockerInfo.Installed -and $dockerInfo.ComposeAvailable -and $dockerInfo.DaemonRunning) {
    Write-StatusLine -Level "INFO" -Label "PostgreSQL 16" -Message "Starting postgres container via docker compose..."
    Push-Location $repoRoot
    try {
        & $dockerInfo.Path compose up -d postgres
        if ($LASTEXITCODE -ne 0) {
            throw "docker compose up -d postgres failed."
        }
    } finally {
        Pop-Location
    }

    $dbDeadline = (Get-Date).AddSeconds(60)
    while ((Get-Date) -lt $dbDeadline) {
        $health = (& $dockerInfo.Path inspect --format "{{.State.Health.Status}}" grocery-postgres 2>$null | Select-Object -First 1)
        if ($health -eq "healthy" -and (Test-TcpPort -HostName $dbEndpoint.Host -Port $dbEndpoint.Port -TimeoutMs 500)) {
            $dbReachable = $true
            break
        }
        Start-Sleep -Seconds 2
    }
}

if (-not $dbReachable) {
    Write-StatusLine -Level "FAIL" -Label "PostgreSQL 16" -Message ("PostgreSQL is not reachable at {0}:{1}." -f $dbEndpoint.Host, $dbEndpoint.Port)
    Write-Host "Start Docker Desktop (or local PostgreSQL 16) and re-run .\scripts\start.ps1." -ForegroundColor Yellow
    exit 1
}
Write-StatusLine -Level "PASS" -Label "PostgreSQL 16" -Message ("Reachable at {0}:{1}" -f $dbEndpoint.Host, $dbEndpoint.Port)

# 4. Ensure migrations + rolling local dev seed slots are current
if (-not $SkipDbMigrations) {
    Push-Location $backendDir
    try {
        Write-StatusLine -Level "INFO" -Label "Migrations" -Message "Ensuring alembic upgrade head..."
        & $venvPython -m alembic upgrade head
        if ($LASTEXITCODE -ne 0) {
            throw "alembic upgrade head failed."
        }

        if ($envMap["APP_ENV"] -eq "local" -or -not $envMap.ContainsKey("APP_ENV")) {
            Write-StatusLine -Level "INFO" -Label "Seed data" -Message "Ensuring local dev seed & rolling delivery slots..."
            & $venvPython -m scripts.seed_local_dev
            if ($LASTEXITCODE -ne 0) {
                throw "scripts.seed_local_dev failed."
            }
        }
    } finally {
        Pop-Location
    }
    Write-StatusLine -Level "PASS" -Label "Database state" -Message "Schema and seed state verified"
}

$startedPids = New-Object System.Collections.Generic.List[int]
$backendProc = $null
$workerProc = $null
$webProc = $null

$backendOutLog = Join-Path $logsDir "backend.out.log"
$backendErrLog = Join-Path $logsDir "backend.err.log"
$workerOutLog = Join-Path $logsDir "worker.out.log"
$workerErrLog = Join-Path $logsDir "worker.err.log"
$webOutLog = Join-Path $logsDir "web.out.log"
$webErrLog = Join-Path $logsDir "web.err.log"

try {
    # 5. Start FastAPI backend
    Write-StatusLine -Level "INFO" -Label "Backend API" -Message "Starting uvicorn on http://127.0.0.1:8000 ..."
    $backendProc = Start-Process -FilePath $venvPython `
        -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000") `
        -WorkingDirectory $backendDir `
        -RedirectStandardOutput $backendOutLog `
        -RedirectStandardError $backendErrLog `
        -WindowStyle Hidden `
        -PassThru
    $startedPids.Add($backendProc.Id)

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $backendReady = $false
    while ((Get-Date) -lt $deadline) {
        if ($backendProc.HasExited) {
            throw ("Backend exited early with code {0}. Inspect {1}" -f $backendProc.ExitCode, $backendErrLog)
        }
        if (Test-HttpEndpointOk -Url "http://127.0.0.1:8000/health/ready" -TimeoutSeconds 2) {
            $backendReady = $true
            break
        }
        Start-Sleep -Seconds 1
    }
    if (-not $backendReady) {
        throw ("Backend did not become ready at http://127.0.0.1:8000/health/ready within {0}s. Inspect {1}" -f $TimeoutSeconds, $backendErrLog)
    }
    Write-StatusLine -Level "PASS" -Label "Backend API" -Message ("Ready (PID {0}) -> http://127.0.0.1:8000/health/ready" -f $backendProc.Id)

    # 6. Optional outbox worker
    if ($WithWorker) {
        Write-StatusLine -Level "INFO" -Label "Outbox Worker" -Message "Starting python -m app.worker ..."
        $workerProc = Start-Process -FilePath $venvPython `
            -ArgumentList @("-m", "app.worker") `
            -WorkingDirectory $backendDir `
            -RedirectStandardOutput $workerOutLog `
            -RedirectStandardError $workerErrLog `
            -WindowStyle Hidden `
            -PassThru
        $startedPids.Add($workerProc.Id)
        Start-Sleep -Seconds 1
        if ($workerProc.HasExited) {
            throw ("Worker exited early with code {0}. Inspect {1}" -f $workerProc.ExitCode, $workerErrLog)
        }
        Write-StatusLine -Level "PASS" -Label "Outbox Worker" -Message ("Running (PID {0})" -f $workerProc.Id)
    }

    # 7. Start Next.js frontend
    if ($ProdWeb) {
        Write-StatusLine -Level "INFO" -Label "Web build" -Message "Building production Next.js bundle..."
        Push-Location $webDir
        try {
            & $npmInfo.Path run build
            if ($LASTEXITCODE -ne 0) {
                throw "npm run build failed in $webDir."
            }
        } finally {
            Pop-Location
        }
        $webCmd = "call `"$($npmInfo.Path)`" run start -- -H localhost -p 3000"
    } else {
        $webCmd = "call `"$($npmInfo.Path)`" run dev -- -H localhost -p 3000"
    }

    Write-StatusLine -Level "INFO" -Label "Frontend Web" -Message "Starting Next.js on http://localhost:3000 ..."
    $webProc = Start-Process -FilePath "cmd.exe" `
        -ArgumentList @("/c", $webCmd) `
        -WorkingDirectory $webDir `
        -RedirectStandardOutput $webOutLog `
        -RedirectStandardError $webErrLog `
        -WindowStyle Hidden `
        -PassThru
    $startedPids.Add($webProc.Id)

    $webDeadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $webReady = $false
    while ((Get-Date) -lt $webDeadline) {
        if ($webProc.HasExited) {
            throw ("Frontend exited early with code {0}. Inspect {1}" -f $webProc.ExitCode, $webErrLog)
        }
        if (Test-HttpEndpointOk -Url "http://localhost:3000/api/health?deep=true" -TimeoutSeconds 3) {
            $webReady = $true
            break
        }
        Start-Sleep -Seconds 1
    }
    if (-not $webReady) {
        throw ("Frontend did not pass http://localhost:3000/api/health?deep=true within {0}s. Inspect {1}" -f $TimeoutSeconds, $webErrLog)
    }
    Write-StatusLine -Level "PASS" -Label "Frontend Web" -Message ("Ready (PID {0}) -> http://localhost:3000/api/health" -f $webProc.Id)

    $runtimeState = @{
        startedAt = (Get-Date).ToUniversalTime().ToString("o")
        backendPid = $backendProc.Id
        workerPid = if ($workerProc) { $workerProc.Id } else { $null }
        webPid = $webProc.Id
        logsDir = $logsDir
    }
    $runtimeState | ConvertTo-Json | Set-Content -LiteralPath $pidFile -Encoding UTF8

    Write-Host ""
    Write-Host "Local Grocery Store stack is running:" -ForegroundColor Green
    Write-Host "  Storefront:       http://localhost:3000"
    Write-Host "  Admin Login:      http://localhost:3000/admin/login"
    Write-Host "  Frontend Health:  http://localhost:3000/api/health?deep=true"
    Write-Host "  Backend API Docs: http://127.0.0.1:8000/docs"
    Write-Host "  Backend Health:   http://127.0.0.1:8000/health/ready"
    Write-Host "  Logs directory:   $logsDir"
    Write-Host ""
    Write-Host "Seeded credentials:" -ForegroundColor Cyan
    Write-Host "  Customer:         customer@local.grocerystore.ie / CustomerLocal123!"
    Write-Host "  Store Manager:    manager@local.grocerystore.ie  / ManagerLocal123!"
    Write-Host ""
    Write-Host "Stop services with: .\scripts\stop.ps1" -ForegroundColor White
    exit 0
} catch {
    Write-Host ""
    Write-StatusLine -Level "FAIL" -Label "Startup failed" -Message $_.Exception.Message
    foreach ($pidToStop in $startedPids) {
        Stop-ProcessTreeById -ProcessId $pidToStop | Out-Null
    }
    foreach ($logCandidate in @($backendErrLog, $workerErrLog, $webErrLog)) {
        if (Test-Path -LiteralPath $logCandidate) {
            $tail = Get-Content -LiteralPath $logCandidate -Tail 15 -ErrorAction SilentlyContinue
            if ($tail) {
                Write-Host ("--- Tail of {0} ---" -f $logCandidate) -ForegroundColor DarkGray
                $tail | ForEach-Object { Write-Host $_ -ForegroundColor DarkGray }
            }
        }
    }
    exit 1
}
