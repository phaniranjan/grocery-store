Set-StrictMode -Version Latest

function Get-RepoRoot {
    # scripts/lib/common.ps1 -> scripts/lib -> scripts -> repo root
    return (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
}

function Write-StatusLine {
    param(
        [Parameter(Mandatory = $true)][ValidateSet("PASS", "WARN", "FAIL", "INFO")][string]$Level,
        [Parameter(Mandatory = $true)][string]$Label,
        [Parameter(Mandatory = $true)][string]$Message
    )

    $color = switch ($Level) {
        "PASS" { "Green" }
        "WARN" { "Yellow" }
        "FAIL" { "Red" }
        "INFO" { "Cyan" }
    }
    Write-Host ("[{0,-4}] {1,-26} {2}" -f $Level, $Label, $Message) -ForegroundColor $color
}

function Read-DotEnvFile {
    param([Parameter(Mandatory = $true)][string]$Path)

    $result = @{}
    if (-not (Test-Path -LiteralPath $Path)) {
        return $result
    }

    foreach ($rawLine in Get-Content -LiteralPath $Path -Encoding UTF8) {
        $line = $rawLine.Trim()
        if (-not $line -or $line.StartsWith("#")) {
            continue
        }
        if ($line.StartsWith("export ")) {
            $line = $line.Substring(7).Trim()
        }
        $eqIdx = $line.IndexOf("=")
        if ($eqIdx -lt 1) {
            continue
        }
        $key = $line.Substring(0, $eqIdx).Trim()
        $val = $line.Substring($eqIdx + 1).Trim()
        if ($val.Length -ge 2) {
            if (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'"))) {
                $val = $val.Substring(1, $val.Length - 2)
            }
        }
        $result[$key] = $val
    }
    return $result
}

function Get-DatabaseEndpointFromEnv {
    param([hashtable]$EnvMap)

    $defaultHost = "127.0.0.1"
    $defaultPort = 5432

    if ($EnvMap.ContainsKey("DATABASE_URL") -and $EnvMap["DATABASE_URL"]) {
        try {
            $rawUrl = $EnvMap["DATABASE_URL"] -replace '^postgresql\+asyncpg://', 'http://' -replace '^postgresql://', 'http://'
            $uri = [System.Uri]$rawUrl
            $hostName = if ($uri.Host) { $uri.Host } else { $defaultHost }
            if ($hostName -eq "localhost") {
                $hostName = "127.0.0.1"
            }
            $portNum = if ($uri.Port -gt 0) { $uri.Port } else { $defaultPort }
            return @{ Host = $hostName; Port = $portNum }
        } catch {
            # Fall back to POSTGRES_PORT / 5432
        }
    }

    if ($EnvMap.ContainsKey("POSTGRES_PORT") -and ($EnvMap["POSTGRES_PORT"] -match '^\d+$')) {
        $defaultPort = [int]$EnvMap["POSTGRES_PORT"]
    }
    return @{ Host = $defaultHost; Port = $defaultPort }
}

function Test-TcpPort {
    param(
        [string]$HostName = "127.0.0.1",
        [int]$Port,
        [int]$TimeoutMs = 500
    )

    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect($HostName, $Port, $null, $null)
        $connected = $async.AsyncWaitHandle.WaitOne($TimeoutMs, $false)
        if (-not $connected) {
            return $false
        }
        $client.EndConnect($async) | Out-Null
        return $true
    } catch {
        return $false
    } finally {
        $client.Dispose()
    }
}

function Resolve-ExecutableInfo {
    param(
        [Parameter(Mandatory = $true)][string]$CommandName,
        [string[]]$FallbackPaths = @()
    )

    $cmd = Get-Command $CommandName -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd -and $cmd.Source -and ($cmd.Source -notlike "*\Microsoft\WindowsApps\*")) {
        return @{
            Found = $true
            InPath = $true
            Path = $cmd.Source
        }
    }

    foreach ($candidate in $FallbackPaths) {
        if ($candidate -and (Test-Path -LiteralPath $candidate)) {
            return @{
                Found = $true
                InPath = $false
                Path = (Resolve-Path -LiteralPath $candidate).Path
            }
        }
    }

    return @{
        Found = $false
        InPath = $false
        Path = $null
    }
}

function Get-PythonInfo {
    param(
        [Parameter(Mandatory = $true)][string]$RepoRoot,
        [int]$MinMajor = 3,
        [int]$MinMinor = 12
    )

    $candidates = @()
    $venvPython = Join-Path $RepoRoot "backend\.venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $venvPython) {
        $candidates += @{ Path = $venvPython; InPath = $true; IsVenv = $true }
    }

    $cmdPy = Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmdPy -and $cmdPy.Source -and ($cmdPy.Source -notlike "*\Microsoft\WindowsApps\*")) {
        $candidates += @{ Path = $cmdPy.Source; InPath = $true; IsVenv = $false }
    }

    $cmdPy3 = Get-Command python3 -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmdPy3 -and $cmdPy3.Source -and ($cmdPy3.Source -notlike "*\Microsoft\WindowsApps\*")) {
        $candidates += @{ Path = $cmdPy3.Source; InPath = $true; IsVenv = $false }
    }

    $standardDirs = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"),
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
        "C:\Program Files\Python313\python.exe",
        "C:\Program Files\Python312\python.exe"
    )
    foreach ($dirExe in $standardDirs) {
        if (Test-Path -LiteralPath $dirExe) {
            $candidates += @{ Path = $dirExe; InPath = $false; IsVenv = $false }
        }
    }

    $bestInvalid = $null
    foreach ($cand in $candidates) {
        try {
            $verRaw = & $cand.Path -c "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $verRaw) {
                $verText = ($verRaw | Select-Object -First 1).ToString().Trim()
                $parts = $verText.Split(".")
                if ($parts.Length -ge 2) {
                    $major = [int]$parts[0]
                    $minor = [int]$parts[1]
                    $meetsMin = ($major -gt $MinMajor) -or ($major -eq $MinMajor -and $minor -ge $MinMinor)
                    $info = @{
                        Found = $true
                        MeetsMinimum = $meetsMin
                        Version = $verText
                        Path = $cand.Path
                        InPath = $cand.InPath
                        IsVenv = $cand.IsVenv
                    }
                    if ($meetsMin) {
                        return $info
                    }
                    if (-not $bestInvalid) {
                        $bestInvalid = $info
                    }
                }
            }
        } catch {
            continue
        }
    }

    if ($bestInvalid) {
        return $bestInvalid
    }
    return @{
        Found = $false
        MeetsMinimum = $false
        Version = $null
        Path = $null
        InPath = $false
        IsVenv = $false
    }
}

function Get-NodeInfo {
    param([int]$MinMajor = 20, [int]$RecommendedMajor = 22)

    $fallback = @(
        "C:\Program Files\nodejs\node.exe",
        (Join-Path $env:LOCALAPPDATA "Programs\nodejs\node.exe")
    )
    $exe = Resolve-ExecutableInfo -CommandName "node" -FallbackPaths $fallback
    if (-not $exe.Found) {
        return @{
            Found = $false
            MeetsMinimum = $false
            MeetsRecommended = $false
            Version = $null
            Path = $null
            InPath = $false
        }
    }

    $verRaw = & $exe.Path --version 2>$null
    $verText = if ($verRaw) { ($verRaw | Select-Object -First 1).ToString().Trim() } else { "" }
    $cleanVer = $verText.TrimStart("v")
    $major = 0
    if ($cleanVer -match '^(\d+)\.') {
        $major = [int]$matches[1]
    }
    return @{
        Found = $true
        MeetsMinimum = ($major -ge $MinMajor)
        MeetsRecommended = ($major -ge $RecommendedMajor)
        Version = $verText
        Path = $exe.Path
        InPath = $exe.InPath
    }
}

function Get-NpmInfo {
    $fallback = @(
        "C:\Program Files\nodejs\npm.cmd",
        (Join-Path $env:LOCALAPPDATA "Programs\nodejs\npm.cmd")
    )
    $exe = Resolve-ExecutableInfo -CommandName "npm.cmd" -FallbackPaths $fallback
    if (-not $exe.Found) {
        $exe = Resolve-ExecutableInfo -CommandName "npm" -FallbackPaths $fallback
    }
    if (-not $exe.Found) {
        return @{ Found = $false; Version = $null; Path = $null; InPath = $false }
    }

    $verRaw = & $exe.Path --version 2>$null
    $verText = if ($verRaw) { ($verRaw | Select-Object -First 1).ToString().Trim() } else { "unknown" }
    return @{
        Found = $true
        Version = $verText
        Path = $exe.Path
        InPath = $exe.InPath
    }
}

function Get-DockerInfo {
    $fallback = @(
        "C:\Program Files\Docker\Docker\resources\bin\docker.exe"
    )
    $exe = Resolve-ExecutableInfo -CommandName "docker" -FallbackPaths $fallback
    if (-not $exe.Found) {
        return @{
            Installed = $false
            ComposeAvailable = $false
            DaemonRunning = $false
            Path = $null
            Version = $null
            ComposeVersion = $null
            InPath = $false
        }
    }

    $verRaw = & $exe.Path --version 2>$null
    $verText = if ($verRaw) { ($verRaw | Select-Object -First 1).ToString().Trim() } else { "unknown" }
    $composeRaw = & $exe.Path compose version 2>$null
    $composeOk = ($LASTEXITCODE -eq 0)
    $composeText = if ($composeOk -and $composeRaw) { ($composeRaw | Select-Object -First 1).ToString().Trim() } else { $null }

    & $exe.Path info 2>$null | Out-Null
    $daemonOk = ($LASTEXITCODE -eq 0)

    return @{
        Installed = $true
        ComposeAvailable = $composeOk
        DaemonRunning = $daemonOk
        Path = $exe.Path
        Version = $verText
        ComposeVersion = $composeText
        InPath = $exe.InPath
    }
}

function Ensure-DirectoryInProcessPath {
    param([string]$ExecutablePath)

    if (-not $ExecutablePath) {
        return
    }
    $dir = Split-Path -Parent $ExecutablePath
    if (-not $dir) {
        return
    }
    $currentParts = $env:PATH -split ";"
    if ($currentParts -notcontains $dir) {
        $env:PATH = "$dir;$env:PATH"
    }
}

function Test-HttpEndpointOk {
    param(
        [Parameter(Mandatory = $true)][string]$Url,
        [int]$TimeoutSeconds = 3
    )

    try {
        $response = Invoke-WebRequest -Uri $Url -Method Get -TimeoutSec $TimeoutSeconds -UseBasicParsing -ErrorAction Stop
        return ($response.StatusCode -ge 200 -and $response.StatusCode -lt 300)
    } catch {
        return $false
    }
}

function Stop-ProcessTreeById {
    param([Parameter(Mandatory = $true)][int]$ProcessId)

    $proc = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if (-not $proc) {
        return $false
    }

    & taskkill.exe /PID $ProcessId /T /F 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        try {
            Stop-Process -Id $ProcessId -Force -ErrorAction SilentlyContinue
        } catch {
            return $false
        }
    }
    return $true
}

function Start-ComposePostgresAndWait {
    param(
        [Parameter(Mandatory = $true)][string]$DockerPath,
        [Parameter(Mandatory = $true)][string]$RepoRoot,
        [string]$HostName = "127.0.0.1",
        [int]$Port = 5432,
        [int]$TimeoutSeconds = 60
    )

    Push-Location $RepoRoot
    try {
        & $DockerPath compose up -d postgres
        if ($LASTEXITCODE -ne 0) {
            throw "docker compose up -d postgres failed."
        }

        $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
        while ((Get-Date) -lt $deadline) {
            $containerId = (& $DockerPath compose ps -q postgres 2>$null | Select-Object -First 1)
            if ($containerId -and -not [string]::IsNullOrWhiteSpace([string]$containerId)) {
                $health = (& $DockerPath inspect --format "{{.State.Health.Status}}" ([string]$containerId).Trim() 2>$null | Select-Object -First 1)
                if ($health -eq "healthy" -and (Test-TcpPort -HostName $HostName -Port $Port -TimeoutMs 500)) {
                    return $true
                }
            }
            Start-Sleep -Seconds 2
        }
    } finally {
        Pop-Location
    }

    return $false
}
