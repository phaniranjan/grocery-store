param(
    [ValidateSet("all", "runtime", "e2e")]
    [string]$Mode = "all",
    [switch]$Strict
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "lib\common.ps1")

$repoRoot = Get-RepoRoot
$failures = New-Object System.Collections.Generic.List[string]
$warnings = New-Object System.Collections.Generic.List[string]

Write-Host ""
Write-Host "Grocery Store - Local Windows Environment Doctor ($Mode)" -ForegroundColor White
Write-Host ("Repository: {0}" -f $repoRoot) -ForegroundColor DarkGray
Write-Host ""

# 1. PowerShell
$psVer = $PSVersionTable.PSVersion
if ($psVer.Major -ge 5) {
    Write-StatusLine -Level "PASS" -Label "PowerShell" -Message ("v{0}" -f $psVer.ToString())
} else {
    Write-StatusLine -Level "FAIL" -Label "PowerShell" -Message ("v{0} (requires Windows PowerShell 5.1+ or PowerShell 7+)" -f $psVer.ToString())
    $failures.Add("Upgrade to Windows PowerShell 5.1+ or install PowerShell 7: winget install Microsoft.PowerShell")
}

# 2. Git
$gitInfo = Resolve-ExecutableInfo -CommandName "git" -FallbackPaths @("C:\Program Files\Git\cmd\git.exe")
if ($gitInfo.Found) {
    $gitVer = (& $gitInfo.Path --version 2>$null | Select-Object -First 1)
    if ($gitInfo.InPath) {
        Write-StatusLine -Level "PASS" -Label "Git" -Message ("{0} ({1})" -f $gitVer, $gitInfo.Path)
    } else {
        Write-StatusLine -Level "WARN" -Label "Git" -Message ("{0} found at {1}, but not in current shell PATH" -f $gitVer, $gitInfo.Path)
        $warnings.Add("Restart terminal or add C:\Program Files\Git\cmd to PATH.")
    }
} else {
    Write-StatusLine -Level "FAIL" -Label "Git" -Message "Not found."
    $failures.Add("Install Git for Windows: winget install Git.Git")
}

# 3. Python >= 3.12
$pyInfo = Get-PythonInfo -RepoRoot $repoRoot -MinMajor 3 -MinMinor 12
if ($pyInfo.Found -and $pyInfo.MeetsMinimum) {
    if ($pyInfo.InPath -or $pyInfo.IsVenv) {
        Write-StatusLine -Level "PASS" -Label "Python (>=3.12)" -Message ("v{0} ({1})" -f $pyInfo.Version, $pyInfo.Path)
    } else {
        Write-StatusLine -Level "WARN" -Label "Python (>=3.12)" -Message ("v{0} found at {1}, not in current shell PATH" -f $pyInfo.Version, $pyInfo.Path)
        $warnings.Add("Add Python 3.12+ to PATH or restart terminal after installation.")
    }
} elseif ($pyInfo.Found) {
    Write-StatusLine -Level "FAIL" -Label "Python (>=3.12)" -Message ("Found v{0} at {1}, requires >= 3.12" -f $pyInfo.Version, $pyInfo.Path)
    $failures.Add("Install Python 3.12+: winget install Python.Python.3.12")
} else {
    Write-StatusLine -Level "FAIL" -Label "Python (>=3.12)" -Message "Not found (Windows Store stub alone does not count)."
    $failures.Add("Install Python 3.12+: winget install Python.Python.3.12")
}

# 4. Node.js & npm (22 LTS recommended per CI)
$nodeInfo = Get-NodeInfo -MinMajor 20 -RecommendedMajor 22
if ($nodeInfo.Found -and $nodeInfo.MeetsMinimum) {
    if (-not $nodeInfo.InPath) {
        Write-StatusLine -Level "WARN" -Label "Node.js" -Message ("{0} found at {1}, but missing from current shell PATH (restart shell or prepend C:\Program Files\nodejs)" -f $nodeInfo.Version, $nodeInfo.Path)
        $warnings.Add("Node.js is installed at $(Split-Path -Parent $nodeInfo.Path) but not on current shell PATH. Open a new terminal or run: `$env:PATH = 'C:\Program Files\nodejs;' + `$env:PATH")
    } elseif ($nodeInfo.MeetsRecommended) {
        Write-StatusLine -Level "PASS" -Label "Node.js (>=22)" -Message ("{0} ({1})" -f $nodeInfo.Version, $nodeInfo.Path)
    } else {
        Write-StatusLine -Level "WARN" -Label "Node.js (>=22)" -Message ("{0} ({1}) works locally, CI targets Node 22 LTS" -f $nodeInfo.Version, $nodeInfo.Path)
        $warnings.Add("Upgrade to Node.js 22 LTS for CI parity: winget install OpenJS.NodeJS.LTS")
    }
} elseif ($nodeInfo.Found) {
    Write-StatusLine -Level "FAIL" -Label "Node.js (>=22)" -Message ("{0} is too old; requires >= 20 (22 LTS recommended)" -f $nodeInfo.Version)
    $failures.Add("Install Node.js 22 LTS: winget install OpenJS.NodeJS.LTS")
} else {
    Write-StatusLine -Level "FAIL" -Label "Node.js (>=22)" -Message "Not found."
    $failures.Add("Install Node.js 22 LTS: winget install OpenJS.NodeJS.LTS")
}

$npmInfo = Get-NpmInfo
if ($npmInfo.Found) {
    if ($npmInfo.InPath) {
        Write-StatusLine -Level "PASS" -Label "npm" -Message ("v{0} ({1})" -f $npmInfo.Version, $npmInfo.Path)
    } else {
        Write-StatusLine -Level "WARN" -Label "npm" -Message ("v{0} found at {1}, not in current shell PATH" -f $npmInfo.Version, $npmInfo.Path)
    }
} else {
    Write-StatusLine -Level "FAIL" -Label "npm" -Message "Not found."
    $failures.Add("npm ships with Node.js LTS: winget install OpenJS.NodeJS.LTS")
}

# 5. Environment files, port configuration, and database endpoint check
$rootEnvPath = Join-Path $repoRoot ".env"
$webEnvLocalPath = Join-Path $repoRoot "web\.env.local"
$webEnvFallbackPath = Join-Path $repoRoot "web\.env"
$rootEnvMap = Read-DotEnvFile -Path $rootEnvPath
$portsConfig = $null
try {
    $portsConfig = Resolve-WorktreePorts -RepoRoot $repoRoot
} catch {
    $cfgMsg = $_.Exception.Message
    Write-StatusLine -Level "FAIL" -Label "Port config" -Message $cfgMsg
    $failures.Add($cfgMsg)
}

$hasPortConfigErrors = ($null -eq $portsConfig) -or ($portsConfig.Errors.Count -gt 0)
if ($null -ne $portsConfig) {
    foreach ($cfgErr in $portsConfig.Errors) {
        Write-StatusLine -Level "FAIL" -Label "Port config" -Message $cfgErr
        $failures.Add($cfgErr)
    }
    foreach ($cfgWarn in $portsConfig.Warnings) {
        Write-StatusLine -Level "WARN" -Label "Port config" -Message $cfgWarn
        $warnings.Add($cfgWarn)
    }
    Write-StatusLine -Level "INFO" -Label "Compose project" -Message $portsConfig.ComposeProjectName
}

$dbReachable = $false
if (-not $hasPortConfigErrors) {
    $dbReachable = Test-TcpPort -HostName $portsConfig.PostgresHost -Port $portsConfig.PostgresPort -TimeoutMs 500
}

# 6. PostgreSQL 16 runtime: Docker Desktop (recommended) OR reachable local PostgreSQL instance
$dockerInfo = Get-DockerInfo
$psqlInfo = Resolve-ExecutableInfo -CommandName "psql" -FallbackPaths @(
    "C:\Program Files\PostgreSQL\16\bin\psql.exe",
    "C:\Program Files\PostgreSQL\17\bin\psql.exe"
)

if ($hasPortConfigErrors) {
    Write-StatusLine -Level "FAIL" -Label "PostgreSQL 16" -Message "Skipped PostgreSQL reachability check because port configuration has blocking errors."
} elseif ($dockerInfo.Installed -and $dockerInfo.ComposeAvailable -and $dockerInfo.DaemonRunning) {
    Write-StatusLine -Level "PASS" -Label "Docker / Compose" -Message ("{0}; {1} (daemon running)" -f $dockerInfo.Version, $dockerInfo.ComposeVersion)
} elseif ($dockerInfo.Installed) {
    Write-StatusLine -Level "WARN" -Label "Docker / Compose" -Message ("Installed ({0}), but daemon/compose is not running" -f $dockerInfo.Path)
    if ($dbReachable) {
        Write-StatusLine -Level "PASS" -Label "PostgreSQL TCP" -Message ("Reachable at {0}:{1}" -f $portsConfig.PostgresHost, $portsConfig.PostgresPort)
    } else {
        $failures.Add("Start Docker Desktop so `docker compose -p $($portsConfig.ComposeProjectName) up -d postgres` can start PostgreSQL 16, or start local PostgreSQL on $($portsConfig.PostgresHost):$($portsConfig.PostgresPort).")
    }
} elseif ($dbReachable) {
    Write-StatusLine -Level "WARN" -Label "Docker / Compose" -Message "Docker Desktop not installed (using existing PostgreSQL listener)."
    Write-StatusLine -Level "PASS" -Label "PostgreSQL TCP" -Message ("Reachable at {0}:{1}" -f $portsConfig.PostgresHost, $portsConfig.PostgresPort)
} else {
    Write-StatusLine -Level "FAIL" -Label "Docker / PostgreSQL 16" -Message ("Neither Docker Desktop nor PostgreSQL on {0}:{1} was detected." -f $portsConfig.PostgresHost, $portsConfig.PostgresPort)
    $failures.Add("Install Docker Desktop (recommended for PostgreSQL 16 via docker-compose.yml): winget install Docker.DockerDesktop")
    $failures.Add("Alternative without Docker: install PostgreSQL 16 natively (winget install PostgreSQL.PostgreSQL.16), create user 'grocery_user' / db 'grocery_store', and configure DATABASE_URL in .env.")
}

if ($psqlInfo.Found) {
    Write-StatusLine -Level "INFO" -Label "psql CLI" -Message ("Optional client present ({0})" -f $psqlInfo.Path)
}

# 7. Workspace files & dependencies
if (Test-Path -LiteralPath $rootEnvPath) {
    $simFlag = if ($rootEnvMap.ContainsKey("ENABLE_LOCAL_PAYMENT_SIMULATION")) { $rootEnvMap["ENABLE_LOCAL_PAYMENT_SIMULATION"] } else { "unset" }
    if ($simFlag -eq "true") {
        Write-StatusLine -Level "PASS" -Label "Root .env" -Message "Present (ENABLE_LOCAL_PAYMENT_SIMULATION=true)"
    } else {
        Write-StatusLine -Level "WARN" -Label "Root .env" -Message ("Present, ENABLE_LOCAL_PAYMENT_SIMULATION={0} (set true for local simulated checkout)" -f $simFlag)
        $warnings.Add("Set ENABLE_LOCAL_PAYMENT_SIMULATION=true in .env if testing checkout without Stripe keys.")
    }
} else {
    Write-StatusLine -Level "WARN" -Label "Root .env" -Message "Missing (run .\scripts\setup.ps1 to create from .env.example)."
}

if ((Test-Path -LiteralPath $webEnvLocalPath) -or (Test-Path -LiteralPath $webEnvFallbackPath)) {
    $foundWebEnv = if (Test-Path -LiteralPath $webEnvLocalPath) { "web\.env.local" } else { "web\.env" }
    Write-StatusLine -Level "PASS" -Label "Web env file" -Message ("Present ({0})" -f $foundWebEnv)
} else {
    Write-StatusLine -Level "WARN" -Label "Web env file" -Message "Missing web\.env.local (run .\scripts\setup.ps1 to create from web\.env.example)."
}

$venvPython = Join-Path $repoRoot "backend\.venv\Scripts\python.exe"
if (Test-Path -LiteralPath $venvPython) {
    Write-StatusLine -Level "PASS" -Label "Backend .venv" -Message $venvPython
} else {
    Write-StatusLine -Level "WARN" -Label "Backend .venv" -Message "Missing (run .\scripts\setup.ps1)."
}

$webModules = Join-Path $repoRoot "web\node_modules"
if (Test-Path -LiteralPath $webModules) {
    Write-StatusLine -Level "PASS" -Label "Web node_modules" -Message $webModules
} else {
    Write-StatusLine -Level "WARN" -Label "Web node_modules" -Message "Missing (run .\scripts\setup.ps1)."
}

if ($Mode -eq "all" -or $Mode -eq "e2e") {
    $e2eModules = Join-Path $repoRoot "e2e\node_modules"
    if (Test-Path -LiteralPath $e2eModules) {
        Write-StatusLine -Level "PASS" -Label "E2E node_modules" -Message $e2eModules
    } else {
        Write-StatusLine -Level "WARN" -Label "E2E node_modules" -Message "Missing (run .\scripts\setup.ps1)."
    }

    $pwCacheRoot = if ($env:PLAYWRIGHT_BROWSERS_PATH) {
        $env:PLAYWRIGHT_BROWSERS_PATH
    } else {
        Join-Path $env:LOCALAPPDATA "ms-playwright"
    }
    $chromiumCount = 0
    if (Test-Path -LiteralPath $pwCacheRoot) {
        $chromiumCount = (Get-ChildItem -LiteralPath $pwCacheRoot -Directory -Filter "chromium*" -ErrorAction SilentlyContinue | Measure-Object).Count
    }
    if ($chromiumCount -gt 0) {
        Write-StatusLine -Level "PASS" -Label "Playwright Chromium" -Message ("Cached in {0}" -f $pwCacheRoot)
    } else {
        Write-StatusLine -Level "WARN" -Label "Playwright Chromium" -Message "Not found in %LOCALAPPDATA%\ms-playwright (run .\scripts\setup.ps1 or 'npx playwright install chromium' in e2e\)."
    }
}

# 8. Ports summary
if (-not $hasPortConfigErrors) {
    $backendUp = Test-TcpPort -HostName $portsConfig.BackendHost -Port $portsConfig.BackendPort -TimeoutMs 300
    $webUp = Test-TcpPort -HostName "127.0.0.1" -Port $portsConfig.WebPort -TimeoutMs 300
    Write-StatusLine -Level "INFO" -Label "Ports" -Message ("Postgres({0})={1}, Backend({2})={3}, Web({4})={5}" -f `
        $portsConfig.PostgresPort, `
        $(if ($dbReachable) { "listening" } else { "closed" }), `
        $portsConfig.BackendPort, `
        $(if ($backendUp) { "listening" } else { "free" }), `
        $portsConfig.WebPort, `
        $(if ($webUp) { "listening" } else { "free" }))
}

Write-Host ""
if ($warnings.Count -gt 0) {
    Write-Host "Warnings / Recommended Actions:" -ForegroundColor Yellow
    foreach ($w in $warnings) {
        Write-Host ("  - {0}" -f $w) -ForegroundColor Yellow
    }
    Write-Host ""
}

if ($failures.Count -gt 0) {
    Write-Host "Missing Required Dependencies:" -ForegroundColor Red
    foreach ($f in $failures) {
        Write-Host ("  - {0}" -f $f) -ForegroundColor Red
    }
    Write-Host ""
    if ($Strict) {
        exit 1
    }
    exit 1
}

Write-Host "Environment check completed with 0 blocking dependency failures." -ForegroundColor Green
exit 0
