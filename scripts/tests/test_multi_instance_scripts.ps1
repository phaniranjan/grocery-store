Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
. (Join-Path $repoRoot "scripts\lib\common.ps1")

function Assert-Equal {
    param(
        [Parameter(Mandatory = $true)]$Expected,
        [Parameter(Mandatory = $true)]$Actual,
        [Parameter(Mandatory = $true)][string]$Message
    )
    if ($Expected -ne $Actual) {
        throw ("Assertion failed: {0}. Expected='{1}' Actual='{2}'" -f $Message, $Expected, $Actual)
    }
}

function Assert-True {
    param(
        [Parameter(Mandatory = $true)][bool]$Condition,
        [Parameter(Mandatory = $true)][string]$Message
    )
    if (-not $Condition) {
        throw ("Assertion failed: {0}" -f $Message)
    }
}

# 1. Default port configuration (5432 / 8000 / 3000)
$defaults = Resolve-WorktreePorts -RepoRoot "C:\work\grocery-store" -RootEnvOverride @{} -WebEnvOverride @{} -ProcessEnvOverride @{}
Assert-Equal 5432 $defaults.PostgresPort "Default PostgresPort"
Assert-Equal 8000 $defaults.BackendPort "Default BackendPort"
Assert-Equal 3000 $defaults.WebPort "Default WebPort"
Assert-Equal "http://127.0.0.1:8000/health/ready" $defaults.BackendHealthUrl "Default BackendHealthUrl"
Assert-Equal "http://localhost:3000/api/health?deep=true" $defaults.WebDeepHealthUrl "Default WebDeepHealthUrl"
Assert-Equal "http://127.0.0.1:8000" $defaults.ApiBaseUrl "Default ApiBaseUrl"
Assert-Equal "http://localhost:8000" $defaults.NextPublicApiBaseUrl "Default NextPublicApiBaseUrl"
Assert-Equal "http://localhost:3000" $defaults.AppOrigin "Default AppOrigin"
Assert-Equal $false $defaults.DatabasePortMismatch "Default DatabasePortMismatch"
Assert-Equal 0 $defaults.Errors.Count "Default errors count"

# 2. Custom worktree configuration (5433 / 8001 / 3001)
$custom = Resolve-WorktreePorts `
    -RepoRoot "C:\work\grocery-store-wt2" `
    -RootEnvOverride @{
        POSTGRES_PORT = "5433"
        DATABASE_URL = "postgresql+asyncpg://grocery_user:grocery_dev_password@localhost:5433/grocery_store"
        BACKEND_PORT = "8001"
        WEB_PORT = "3001"
    } `
    -WebEnvOverride @{
        NEXT_PUBLIC_API_BASE_URL = "http://localhost:8000"
        API_BASE_URL = "http://127.0.0.1:8000"
        APP_ORIGIN = "http://localhost:3000"
    } `
    -ProcessEnvOverride @{}
Assert-Equal 5433 $custom.PostgresPort "Custom PostgresPort"
Assert-Equal 8001 $custom.BackendPort "Custom BackendPort"
Assert-Equal 3001 $custom.WebPort "Custom WebPort"
Assert-Equal "http://127.0.0.1:8001/health/ready" $custom.BackendHealthUrl "Custom BackendHealthUrl"
Assert-Equal "http://localhost:3001/api/health?deep=true" $custom.WebDeepHealthUrl "Custom WebDeepHealthUrl"
Assert-Equal "http://127.0.0.1:8001" $custom.ApiBaseUrl "Aligned child ApiBaseUrl"
Assert-Equal "http://localhost:8001" $custom.NextPublicApiBaseUrl "Aligned child NextPublicApiBaseUrl"
Assert-Equal "http://localhost:3001" $custom.AppOrigin "Aligned child AppOrigin"
Assert-Equal $false $custom.DatabasePortMismatch "Custom matching DB ports"
Assert-Equal "grocery-store-wt2" $custom.ComposeProjectName "Directory-derived Compose project name"
Assert-Equal 3 $custom.Warnings.Count "Warns when web env template URLs differ from BACKEND_PORT/WEB_PORT"

# 3. Environment variable precedence: CLI > ProcessEnv > RootEnv > WebEnv URLs
$fromWebUrls = Resolve-WorktreePorts `
    -RepoRoot "C:\work\grocery-store-wt2" `
    -RootEnvOverride @{} `
    -WebEnvOverride @{
        API_BASE_URL = "http://127.0.0.1:8011"
        NEXT_PUBLIC_API_BASE_URL = "http://localhost:8012"
        APP_ORIGIN = "http://localhost:3011"
    } `
    -ProcessEnvOverride @{}
Assert-Equal 8011 $fromWebUrls.BackendPort "API_BASE_URL takes precedence over NEXT_PUBLIC_API_BASE_URL"
Assert-Equal 3011 $fromWebUrls.WebPort "APP_ORIGIN determines WebPort when WEB_PORT unset"

$fromProcAndCli = Resolve-WorktreePorts `
    -RepoRoot "C:\work\grocery-store-wt2" `
    -BackendPort 8022 `
    -RootEnvOverride @{ BACKEND_PORT = "8001"; WEB_PORT = "3001" } `
    -WebEnvOverride @{ API_BASE_URL = "http://127.0.0.1:8011"; APP_ORIGIN = "http://localhost:3011" } `
    -ProcessEnvOverride @{ BACKEND_PORT = "8015"; WEB_PORT = "3015" }
Assert-Equal 8022 $fromProcAndCli.BackendPort "CLI -BackendPort overrides ProcessEnv and .env"
Assert-Equal 3015 $fromProcAndCli.WebPort "ProcessEnv WEB_PORT overrides .env WEB_PORT and APP_ORIGIN"

# 4. DATABASE_URL and POSTGRES_PORT consistency checks
$dbNoPort = Resolve-WorktreePorts `
    -RepoRoot "C:\work\grocery-store-wt2" `
    -RootEnvOverride @{
        POSTGRES_PORT = "5433"
        DATABASE_URL = "postgresql+asyncpg://grocery_user:pw@localhost/grocery_store"
    } `
    -WebEnvOverride @{} `
    -ProcessEnvOverride @{}
Assert-Equal 5433 $dbNoPort.PostgresPort "Uses POSTGRES_PORT when DATABASE_URL omits port (never misreads port 80)"
Assert-Equal $false $dbNoPort.DatabasePortMismatch "No mismatch when DATABASE_URL omits explicit port"

$dbMismatch = Resolve-WorktreePorts `
    -RepoRoot "C:\work\grocery-store-wt2" `
    -RootEnvOverride @{
        POSTGRES_PORT = "5433"
        DATABASE_URL = "postgresql+asyncpg://grocery_user:pw@localhost:5432/grocery_store"
    } `
    -WebEnvOverride @{} `
    -ProcessEnvOverride @{}
Assert-True $dbMismatch.DatabasePortMismatch "Detects POSTGRES_PORT vs DATABASE_URL port mismatch"
Assert-True ($dbMismatch.Errors.Count -gt 0) "Populates error message on DB port mismatch"

# Invalid port must throw
$threwInvalid = $false
try {
    Resolve-WorktreePorts -RepoRoot "C:\work\wt" -RootEnvOverride @{ BACKEND_PORT = "notaport" } -WebEnvOverride @{} -ProcessEnvOverride @{} | Out-Null
} catch {
    $threwInvalid = $true
}
Assert-True $threwInvalid "Rejects non-numeric BACKEND_PORT"

# 5. Stop script / worktree process isolation
$wt2Root = "C:\AI\grocery-store-wt2"
$wt1Root = "C:\AI\grocery-store"
$killedPids = New-Object System.Collections.Generic.List[int]
$mockStop = { param($procId) $killedPids.Add([int]$procId); return $true }
$mockAlive = { param($procId) return @{ Id = $procId; ProcessName = "python" } }

$stoppedOwned = Stop-WorktreeProcessById `
    -ProcessId 4242 `
    -RepoRoot $wt2Root `
    -StateRepoRoot $wt2Root `
    -ExpectedMarker "--port 8001" `
    -ProcessLookup $mockAlive `
    -CommandLineLookup { param($id) '"C:\AI\grocery-store-wt2\backend\.venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8001' } `
    -StopTreeImpl $mockStop
Assert-True $stoppedOwned "Stops process owned by current worktree and matching marker"
Assert-Equal 1 $killedPids.Count "Exactly one owned PID killed"

$stoppedForeignCmd = Stop-WorktreeProcessById `
    -ProcessId 4243 `
    -RepoRoot $wt2Root `
    -StateRepoRoot $wt2Root `
    -ExpectedMarker "--port 8001" `
    -ProcessLookup $mockAlive `
    -CommandLineLookup { param($id) '"C:\AI\grocery-store\backend\.venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000' } `
    -StopTreeImpl $mockStop
Assert-Equal $false $stoppedForeignCmd "Refuses to kill process belonging to another worktree command line"
Assert-Equal 1 $killedPids.Count "Foreign worktree PID not killed"

$stoppedReusedPid = Stop-WorktreeProcessById `
    -ProcessId 4244 `
    -RepoRoot $wt2Root `
    -StateRepoRoot $wt2Root `
    -ExpectedMarker "--port 8001" `
    -ProcessLookup { param($id) @{ Id = $id; ProcessName = "notepad" } } `
    -CommandLineLookup { param($id) '"C:\Windows\System32\notepad.exe"' } `
    -StopTreeImpl $mockStop
Assert-Equal $false $stoppedReusedPid "Refuses to kill reused OS PID from unrelated binary"
Assert-Equal 1 $killedPids.Count "Reused PID not killed"

$stoppedWrongStateRoot = Stop-WorktreeProcessById `
    -ProcessId 4245 `
    -RepoRoot $wt2Root `
    -StateRepoRoot $wt1Root `
    -ExpectedMarker "--port 8001" `
    -ProcessLookup $mockAlive `
    -CommandLineLookup { param($id) '"C:\AI\grocery-store-wt2\backend\.venv\Scripts\python.exe" --port 8001' } `
    -StopTreeImpl $mockStop
Assert-Equal $false $stoppedWrongStateRoot "Refuses to kill when runtime.json repoRoot belongs to another worktree"
Assert-Equal 1 $killedPids.Count "Foreign runtime.json state PID not killed"

# 6. Fail-closed process ownership when command line inspection fails (no executable-family fallback)
$stoppedUnavailableCmd = Stop-WorktreeProcessById `
    -ProcessId 4246 `
    -RepoRoot $wt2Root `
    -StateRepoRoot $wt2Root `
    -ExpectedMarker "--port 8001" `
    -ProcessLookup $mockAlive `
    -CommandLineLookup { param($id) $null } `
    -StopTreeImpl $mockStop
Assert-Equal $false $stoppedUnavailableCmd "Fails closed when CommandLine cannot be inspected even if StateRepoRoot and ProcessName match"
Assert-Equal 1 $killedPids.Count "No process killed when CommandLine is unavailable"

# StartTime mismatch rejection (PID reuse protection)
$expectedStart = [datetime]::SpecifyKind([datetime]"2026-12-06T10:00:00Z", [System.DateTimeKind]::Utc)
$wrongStart = $expectedStart.AddSeconds(10)
$stoppedWrongStartTime = Stop-WorktreeProcessById `
    -ProcessId 4247 `
    -RepoRoot $wt2Root `
    -StateRepoRoot $wt2Root `
    -ExpectedMarker "--port 8001" `
    -ExpectedStartTime $expectedStart `
    -ProcessLookup { param($id) @{ Id = $id; ProcessName = "python"; StartTime = $wrongStart } } `
    -CommandLineLookup { param($id) '"C:\AI\grocery-store-wt2\backend\.venv\Scripts\python.exe" -m uvicorn app.main:app --port 8001' } `
    -StopTreeImpl $mockStop
Assert-Equal $false $stoppedWrongStartTime "Refuses to kill when Process StartTime differs from expected invocation"
Assert-Equal 1 $killedPids.Count "Mismatched StartTime PID not killed"

# 7. Startup failure cleanup isolation (Stop-StartedWorktreeProcesses)
$startupKilled = New-Object System.Collections.Generic.List[int]
$t0 = [datetime]::SpecifyKind([datetime]"2026-12-06T11:00:00Z", [System.DateTimeKind]::Utc)
$tReused = $t0.AddSeconds(5)

$emptyCleanup = @(Stop-StartedWorktreeProcesses -StartedProcesses @() -RepoRoot $wt2Root)
Assert-Equal 0 $emptyCleanup.Count "Empty startup process list cleanup is a no-op"

$startedEntries = @(
    @{ Id = 5101; ExpectedMarker = "--port 8001"; StartTime = $t0 },
    @{ Id = 5102; ExpectedMarker = "app.worker"; StartTime = $t0 },
    @{ Id = 5103; ExpectedMarker = "-p 3001"; StartTime = $t0 }
)
$cleanedIds = @(Stop-StartedWorktreeProcesses `
    -StartedProcesses $startedEntries `
    -RepoRoot $wt2Root `
    -ProcessLookup {
        param($id)
        switch ([int]$id) {
            5101 { return @{ Id = 5101; ProcessName = "python"; StartTime = $t0 } }
            5102 { return @{ Id = 5102; ProcessName = "python"; StartTime = $tReused } }
            5103 { return @{ Id = 5103; ProcessName = "cmd"; StartTime = $t0 } }
            default { return $null }
        }
    } `
    -CommandLineLookup {
        param($id)
        switch ([int]$id) {
            5101 { return '"C:\AI\grocery-store-wt2\backend\.venv\Scripts\python.exe" -m uvicorn app.main:app --port 8001' }
            5102 { return '"C:\AI\grocery-store-wt2\backend\.venv\Scripts\python.exe" -m app.worker' }
            5103 { return 'cmd.exe /c "cd /d C:\AI\grocery-store\web & call npm.cmd run dev -- -p 3000"' }
            default { return $null }
        }
    } `
    -StopTreeImpl { param($id) $startupKilled.Add([int]$id); return $true })

Assert-Equal 1 $cleanedIds.Count "Startup failure cleanup terminates only verified owned process"
Assert-Equal 5101 $cleanedIds[0] "Only matching backend process (5101) terminated; reused/foreign PIDs skipped"

# 8. Explicit Compose project scoping (-p <ProjectName> --project-directory <RepoRoot>)
$composeArgs = Get-WorktreeComposeArgs -RepoRoot $wt2Root -ProjectName "grocery-store-wt2" -ComposeArgs @("up", "-d", "postgres")
Assert-Equal "compose" $composeArgs[0] "First Compose arg is compose"
Assert-Equal "--project-directory" $composeArgs[1] "Passes --project-directory"
Assert-Equal $wt2Root $composeArgs[2] "Scopes project-directory to worktree root"
Assert-Equal "-p" $composeArgs[3] "Passes explicit -p flag"
Assert-Equal "grocery-store-wt2" $composeArgs[4] "Scopes -p to resolved Compose project name"
Assert-Equal "up" $composeArgs[5] "Appends Compose subcommand"

$capturedDockerCalls = New-Object System.Collections.Generic.List[string]
$pgStarted = Start-ComposePostgresAndWait `
    -DockerPath "docker" `
    -RepoRoot $repoRoot `
    -ProjectName "custom-wt-proj" `
    -HostName "127.0.0.1" `
    -Port 5433 `
    -TimeoutSeconds 5 `
    -DockerCommandRunner {
        param($exe, $dockerArgs)
        $joined = ($dockerArgs -join " ")
        $capturedDockerCalls.Add($joined)
        if ($dockerArgs -contains "up") {
            return @{ ExitCode = 0; Output = @() }
        }
        if ($dockerArgs -contains "ps") {
            return @{ ExitCode = 0; Output = @("container-id-wt2") }
        }
        if ($dockerArgs[0] -eq "inspect") {
            return @{ ExitCode = 0; Output = @("healthy") }
        }
        return @{ ExitCode = 1; Output = @() }
    } `
    -TcpPortCheck { param($h, $p) return ($h -eq "127.0.0.1" -and $p -eq 5433) }

Assert-True $pgStarted "Start-ComposePostgresAndWait succeeds with mocked Compose runner"
Assert-True ($capturedDockerCalls[0] -like "*--project-directory*$repoRoot*-p custom-wt-proj up -d postgres*") "up command explicitly uses --project-directory and -p custom-wt-proj"
Assert-True ($capturedDockerCalls[1] -like "*--project-directory*$repoRoot*-p custom-wt-proj ps -q postgres*") "ps command explicitly uses --project-directory and -p custom-wt-proj"

# 9. End-to-end script blocking on POSTGRES_PORT / DATABASE_URL mismatch across doctor/setup/start/stop
$tempWorktree = Join-Path ([System.IO.Path]::GetTempPath()) ("gs-mismatch-test-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
try {
    New-Item -ItemType Directory -Path (Join-Path $tempWorktree "scripts\lib") -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $tempWorktree "backend\.venv\Scripts") -Force | Out-Null
    New-Item -ItemType Directory -Path (Join-Path $tempWorktree "web\node_modules") -Force | Out-Null

    Copy-Item -LiteralPath (Join-Path $repoRoot "scripts\lib\common.ps1") -Destination (Join-Path $tempWorktree "scripts\lib\common.ps1")
    foreach ($scriptName in @("doctor.ps1", "setup.ps1", "start.ps1", "stop.ps1")) {
        Copy-Item -LiteralPath (Join-Path $repoRoot ("scripts\" + $scriptName)) -Destination (Join-Path $tempWorktree ("scripts\" + $scriptName))
    }
    @"
POSTGRES_PORT=5433
DATABASE_URL=postgresql+asyncpg://grocery_user:pw@localhost:5432/grocery_store
BACKEND_PORT=8001
WEB_PORT=3001
"@ | Set-Content -LiteralPath (Join-Path $tempWorktree ".env") -Encoding UTF8
    "APP_ORIGIN=http://localhost:3001" | Set-Content -LiteralPath (Join-Path $tempWorktree "web\.env.local") -Encoding UTF8

    $setupOut = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $tempWorktree "scripts\setup.ps1") -SkipE2E 2>&1 | Out-String
    Assert-True ($LASTEXITCODE -ne 0) "setup.ps1 must exit non-zero on POSTGRES_PORT / DATABASE_URL mismatch"
    Assert-True ($setupOut -like "*Port config*") ("setup.ps1 must emit [FAIL] Port config diagnostic. Output: {0}" -f $setupOut)

    "" | Set-Content -LiteralPath (Join-Path $tempWorktree "backend\.venv\Scripts\python.exe") -Encoding ASCII

    foreach ($scriptToTest in @("doctor.ps1", "stop.ps1", "start.ps1")) {
        $scriptPath = Join-Path $tempWorktree ("scripts\" + $scriptToTest)
        $out = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $scriptPath 2>&1 | Out-String
        Assert-True ($LASTEXITCODE -ne 0) ("{0} must exit non-zero on POSTGRES_PORT / DATABASE_URL mismatch" -f $scriptToTest)
        Assert-True ($out -like "*Port config*") ("{0} must emit [FAIL] Port config diagnostic. Output: {1}" -f $scriptToTest, $out)
    }

    $doctorOut = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $tempWorktree "scripts\doctor.ps1") -Mode runtime 2>&1 | Out-String
    Assert-True ($LASTEXITCODE -ne 0) "doctor.ps1 must exit non-zero on DB port mismatch"
    Assert-True ($doctorOut -notlike "*[PASS]*PostgreSQL TCP*") "doctor.ps1 must not report PostgreSQL TCP PASS when port config mismatches"
} finally {
    Remove-Item -LiteralPath $tempWorktree -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host "ALL_PS_MULTI_INSTANCE_TESTS_PASSED" -ForegroundColor Green
exit 0
