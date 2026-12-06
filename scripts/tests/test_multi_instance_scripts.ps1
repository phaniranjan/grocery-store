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

Write-Host "ALL_PS_MULTI_INSTANCE_TESTS_PASSED" -ForegroundColor Green
exit 0
