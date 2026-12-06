param(
    [switch]$WithWorker,
    [switch]$ProdWeb,
    [switch]$SkipDbMigrations,
    [int]$TimeoutSeconds = 90,
    [int]$BackendPort = 0,
    [int]$WebPort = 0,
    [int]$PostgresPort = 0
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

$portsConfig = $null
try {
    $portsConfig = Resolve-WorktreePorts -RepoRoot $repoRoot -BackendPort $BackendPort -WebPort $WebPort -PostgresPort $PostgresPort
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

# 2. Prevent conflicting duplicate processes from a previous start.ps1 run in this worktree
if (Test-Path -LiteralPath $pidFile) {
    try {
        $prev = Get-Content -LiteralPath $pidFile -Raw | ConvertFrom-Json
        $prevRepo = if ($prev.PSObject.Properties["repoRoot"]) { [string]$prev.repoRoot } else { $null }
        $prevMarkers = if ($prev.PSObject.Properties["markers"]) { $prev.markers } else { $null }
        $prevStartTimes = if ($prev.PSObject.Properties["startTimes"]) { $prev.startTimes } else { $null }
        $stillAlive = $false
        foreach ($entry in @(
            @{ Prop = "backendPid"; Key = "backend" },
            @{ Prop = "workerPid"; Key = "worker" },
            @{ Prop = "webPid"; Key = "web" }
        )) {
            $pidProp = $prev.PSObject.Properties[$entry.Prop]
            $pidVal = if ($pidProp) { $pidProp.Value } else { $null }
            $markerVal = if ($prevMarkers -and $prevMarkers.PSObject.Properties[$entry.Key]) { [string]$prevMarkers.($entry.Key) } else { $null }
            $expectedStart = $null
            if ($prevStartTimes -and $prevStartTimes.PSObject.Properties[$entry.Key] -and -not [string]::IsNullOrWhiteSpace([string]$prevStartTimes.($entry.Key))) {
                $parsedStart = [datetime]::MinValue
                if ([datetime]::TryParse([string]$prevStartTimes.($entry.Key), [System.Globalization.CultureInfo]::InvariantCulture, [System.Globalization.DateTimeStyles]::RoundtripKind, [ref]$parsedStart)) {
                    $expectedStart = $parsedStart
                }
            }
            if ($pidVal -and (Test-WorktreeProcessActive -ProcessId ([int]$pidVal) -RepoRoot $repoRoot -StateRepoRoot $prevRepo -ExpectedMarker $markerVal -ExpectedStartTime $expectedStart)) {
                $stillAlive = $true
            }
        }
        if ($stillAlive) {
            Write-StatusLine -Level "FAIL" -Label "Already running" -Message "Existing local stack processes for this worktree are active (see .local/runtime.json)."
            Write-Host "Run .\scripts\stop.ps1 before starting again." -ForegroundColor Yellow
            exit 1
        }
    } catch {
        # Ignore malformed runtime file and overwrite on start
    }
}

$backendBusy = Test-TcpPort -HostName $portsConfig.BackendHost -Port $portsConfig.BackendPort -TimeoutMs 300
$webBusy = Test-TcpPort -HostName "127.0.0.1" -Port $portsConfig.WebPort -TimeoutMs 300
if ($backendBusy -or $webBusy) {
    Write-StatusLine -Level "FAIL" -Label "Port conflict" -Message ("Port(s) in use: {0}={1}, {2}={3}" -f $portsConfig.BackendPort, $backendBusy, $portsConfig.WebPort, $webBusy)
    Write-Host "Stop the conflicting service (or run .\scripts\stop.ps1, or set unique BACKEND_PORT / WEB_PORT) before starting." -ForegroundColor Yellow
    exit 1
}

# 3. Ensure PostgreSQL is running (scoped to this worktree's Compose project)
$envMap = Read-DotEnvFile -Path $rootEnv
$dbReachable = Test-TcpPort -HostName $portsConfig.PostgresHost -Port $portsConfig.PostgresPort -TimeoutMs 500
$dockerInfo = Get-DockerInfo

if (-not $dbReachable -and $dockerInfo.Installed -and $dockerInfo.ComposeAvailable -and $dockerInfo.DaemonRunning) {
    Write-StatusLine -Level "INFO" -Label "PostgreSQL 16" -Message ("Starting postgres container ({0}) on port {1} via docker compose..." -f $portsConfig.ComposeProjectName, $portsConfig.PostgresPort)
    $dbReachable = Start-ComposePostgresAndWait -DockerPath $dockerInfo.Path -RepoRoot $repoRoot -ProjectName $portsConfig.ComposeProjectName -HostName $portsConfig.PostgresHost -Port $portsConfig.PostgresPort -TimeoutSeconds 60
}

if (-not $dbReachable) {
    Write-StatusLine -Level "FAIL" -Label "PostgreSQL 16" -Message ("PostgreSQL is not reachable at {0}:{1}." -f $portsConfig.PostgresHost, $portsConfig.PostgresPort)
    Write-Host "Start Docker Desktop (or local PostgreSQL 16) and re-run .\scripts\start.ps1." -ForegroundColor Yellow
    exit 1
}
Write-StatusLine -Level "PASS" -Label "PostgreSQL 16" -Message ("Reachable at {0}:{1} (project: {2})" -f $portsConfig.PostgresHost, $portsConfig.PostgresPort, $portsConfig.ComposeProjectName)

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

$startedProcesses = New-Object System.Collections.Generic.List[hashtable]
$backendProc = $null
$workerProc = $null
$webProc = $null
$backendStartTime = $null
$workerStartTime = $null
$webStartTime = $null

$backendOutLog = Join-Path $logsDir "backend.out.log"
$backendErrLog = Join-Path $logsDir "backend.err.log"
$workerOutLog = Join-Path $logsDir "worker.out.log"
$workerErrLog = Join-Path $logsDir "worker.err.log"
$webOutLog = Join-Path $logsDir "web.out.log"
$webErrLog = Join-Path $logsDir "web.err.log"

try {
    $backendPortStr = [string]$portsConfig.BackendPort
    $webPortStr = [string]$portsConfig.WebPort
    $backendMarker = "--port $backendPortStr"
    $workerMarker = "app.worker"
    $webMarker = "-p $webPortStr"

    # 5. Start FastAPI backend
    Write-StatusLine -Level "INFO" -Label "Backend API" -Message ("Starting uvicorn on {0} ..." -f $portsConfig.BackendUrl)
    $backendProc = Start-Process -FilePath $venvPython `
        -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", $portsConfig.BackendHost, "--port", $backendPortStr) `
        -WorkingDirectory $backendDir `
        -RedirectStandardOutput $backendOutLog `
        -RedirectStandardError $backendErrLog `
        -WindowStyle Hidden `
        -PassThru
    $backendStartTime = try { $backendProc.StartTime.ToUniversalTime() } catch { $null }
    $startedProcesses.Add(@{ Id = $backendProc.Id; ExpectedMarker = $backendMarker; StartTime = $backendStartTime })

    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $backendReady = $false
    while ((Get-Date) -lt $deadline) {
        if ($backendProc.HasExited) {
            throw ("Backend exited early with code {0}. Inspect {1}" -f $backendProc.ExitCode, $backendErrLog)
        }
        if (Test-HttpEndpointOk -Url $portsConfig.BackendHealthUrl -TimeoutSeconds 2) {
            $backendReady = $true
            break
        }
        Start-Sleep -Seconds 1
    }
    if (-not $backendReady) {
        throw ("Backend did not become ready at {0} within {1}s. Inspect {2}" -f $portsConfig.BackendHealthUrl, $TimeoutSeconds, $backendErrLog)
    }
    Write-StatusLine -Level "PASS" -Label "Backend API" -Message ("Ready (PID {0}) -> {1}" -f $backendProc.Id, $portsConfig.BackendHealthUrl)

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
        $workerStartTime = try { $workerProc.StartTime.ToUniversalTime() } catch { $null }
        $startedProcesses.Add(@{ Id = $workerProc.Id; ExpectedMarker = $workerMarker; StartTime = $workerStartTime })
        Start-Sleep -Seconds 1
        if ($workerProc.HasExited) {
            throw ("Worker exited early with code {0}. Inspect {1}" -f $workerProc.ExitCode, $workerErrLog)
        }
        Write-StatusLine -Level "PASS" -Label "Outbox Worker" -Message ("Running (PID {0})" -f $workerProc.Id)
    }

    # 7. Start Next.js frontend with aligned BFF/CSP/CSRF environment
    $savedWebEnv = @{}
    $childWebEnvOverrides = @{
        BACKEND_PORT = $backendPortStr
        WEB_PORT = $webPortStr
        API_BASE_URL = $portsConfig.ApiBaseUrl
        NEXT_PUBLIC_API_BASE_URL = $portsConfig.NextPublicApiBaseUrl
        APP_ORIGIN = $portsConfig.AppOrigin
    }
    foreach ($kv in $childWebEnvOverrides.GetEnumerator()) {
        $existing = [Environment]::GetEnvironmentVariable($kv.Key)
        $savedWebEnv[$kv.Key] = $existing
        [Environment]::SetEnvironmentVariable($kv.Key, $kv.Value)
    }

    try {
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
            $webCmd = "cd /d `"$webDir`" & call `"$($npmInfo.Path)`" run start -- -H localhost -p $webPortStr"
        } else {
            $webCmd = "cd /d `"$webDir`" & call `"$($npmInfo.Path)`" run dev -- -H localhost -p $webPortStr"
        }

        Write-StatusLine -Level "INFO" -Label "Frontend Web" -Message ("Starting Next.js on {0} (BFF -> {1}) ..." -f $portsConfig.WebUrl, $portsConfig.ApiBaseUrl)
        $webProc = Start-Process -FilePath "cmd.exe" `
            -ArgumentList @("/c", $webCmd) `
            -WorkingDirectory $webDir `
            -RedirectStandardOutput $webOutLog `
            -RedirectStandardError $webErrLog `
            -WindowStyle Hidden `
            -PassThru
        $webStartTime = try { $webProc.StartTime.ToUniversalTime() } catch { $null }
        $startedProcesses.Add(@{ Id = $webProc.Id; ExpectedMarker = $webMarker; StartTime = $webStartTime })
    } finally {
        foreach ($kv in $savedWebEnv.GetEnumerator()) {
            [Environment]::SetEnvironmentVariable($kv.Key, $kv.Value)
        }
    }

    $webDeadline = (Get-Date).AddSeconds($TimeoutSeconds)
    $webReady = $false
    while ((Get-Date) -lt $webDeadline) {
        if ($webProc.HasExited) {
            throw ("Frontend exited early with code {0}. Inspect {1}" -f $webProc.ExitCode, $webErrLog)
        }
        if (Test-HttpEndpointOk -Url $portsConfig.WebDeepHealthUrl -TimeoutSeconds 3) {
            $webReady = $true
            break
        }
        Start-Sleep -Seconds 1
    }
    if (-not $webReady) {
        throw ("Frontend did not pass {0} within {1}s. Inspect {2}" -f $portsConfig.WebDeepHealthUrl, $TimeoutSeconds, $webErrLog)
    }
    Write-StatusLine -Level "PASS" -Label "Frontend Web" -Message ("Ready (PID {0}) -> {1}" -f $webProc.Id, $portsConfig.WebHealthUrl)

    $runtimeState = @{
        startedAt = (Get-Date).ToUniversalTime().ToString("o")
        repoRoot = $repoRoot
        composeProject = $portsConfig.ComposeProjectName
        ports = @{
            postgres = $portsConfig.PostgresPort
            backend = $portsConfig.BackendPort
            web = $portsConfig.WebPort
        }
        backendUrl = $portsConfig.BackendUrl
        webUrl = $portsConfig.WebUrl
        backendPid = $backendProc.Id
        workerPid = if ($workerProc) { $workerProc.Id } else { $null }
        webPid = $webProc.Id
        markers = @{
            backend = $backendMarker
            worker = $workerMarker
            web = $webMarker
        }
        startTimes = @{
            backend = if ($backendStartTime) { $backendStartTime.ToString("o") } else { $null }
            worker = if ($workerStartTime) { $workerStartTime.ToString("o") } else { $null }
            web = if ($webStartTime) { $webStartTime.ToString("o") } else { $null }
        }
        logsDir = $logsDir
    }
    $runtimeState | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $pidFile -Encoding UTF8

    Write-Host ""
    Write-Host ("Local Grocery Store stack is running ({0}):" -f $portsConfig.ComposeProjectName) -ForegroundColor Green
    Write-Host ("  Storefront:       {0}" -f $portsConfig.WebUrl)
    Write-Host ("  Admin Login:      {0}/admin/login" -f $portsConfig.WebUrl)
    Write-Host ("  Frontend Health:  {0}" -f $portsConfig.WebDeepHealthUrl)
    Write-Host ("  Backend API Docs: {0}" -f $portsConfig.BackendDocsUrl)
    Write-Host ("  Backend Health:   {0}" -f $portsConfig.BackendHealthUrl)
    Write-Host ("  Logs directory:   {0}" -f $logsDir)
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
    Stop-StartedWorktreeProcesses -StartedProcesses @($startedProcesses.ToArray()) -RepoRoot $repoRoot | Out-Null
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
