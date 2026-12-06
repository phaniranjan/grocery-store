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

function Test-ValidTcpPort {
    param([object]$Value)

    if ($null -eq $Value) {
        return $false
    }
    $text = $Value.ToString().Trim()
    if ($text -notmatch '^\d+$') {
        return $false
    }
    $num = 0
    if (-not [int]::TryParse($text, [ref]$num)) {
        return $false
    }
    return ($num -ge 1 -and $num -le 65535)
}

function Get-ConfigValue {
    param(
        [Parameter(Mandatory = $true)][string]$Key,
        [Parameter(Mandatory = $true)][object[]]$Sources
    )

    foreach ($src in $Sources) {
        if ($src -is [System.Collections.IDictionary] -and $src.Contains($Key)) {
            $raw = $src[$Key]
            if ($null -ne $raw -and -not [string]::IsNullOrWhiteSpace([string]$raw)) {
                return ([string]$raw).Trim()
            }
        }
    }
    return $null
}

function Get-UrlAuthorityInfo {
    param([string]$Url)

    if ([string]::IsNullOrWhiteSpace($Url)) {
        return @{
            Valid = $false
            Scheme = $null
            Host = $null
            Port = $null
            HasExplicitPort = $false
            IsLoopback = $false
        }
    }

    $trimmed = $Url.Trim()
    $normalized = $trimmed -replace '^postgresql\+asyncpg://', 'http://' -replace '^postgresql://', 'http://'
    try {
        $uri = [System.Uri]$normalized
        if (-not $uri.IsAbsoluteUri -or [string]::IsNullOrWhiteSpace($uri.Host)) {
            throw "Invalid URI authority"
        }
        $hasExplicitPort = $trimmed -match '^[a-zA-Z][a-zA-Z0-9+.-]*://(?:[^@/?#]+@)?(?:\[[^\]]+\]|[^:/?#]+):(\d+)(?:[/?#]|$)'
        $explicitPort = if ($hasExplicitPort) { [int]$matches[1] } else { $null }
        $hostLower = $uri.Host.ToLowerInvariant()
        $isLoopback = ($hostLower -in @("localhost", "127.0.0.1", "::1", "[::1]"))
        return @{
            Valid = $true
            Scheme = $uri.Scheme.ToLowerInvariant()
            Host = $uri.Host
            Port = $explicitPort
            HasExplicitPort = $hasExplicitPort
            IsLoopback = $isLoopback
        }
    } catch {
        return @{
            Valid = $false
            Scheme = $null
            Host = $null
            Port = $null
            HasExplicitPort = $false
            IsLoopback = $false
        }
    }
}

function Get-LocalEnvironmentMaps {
    param([Parameter(Mandatory = $true)][string]$RepoRoot)

    $rootEnvPath = Join-Path $RepoRoot ".env"
    $webEnvLocalPath = Join-Path $RepoRoot "web\.env.local"
    $webEnvFallbackPath = Join-Path $RepoRoot "web\.env"

    $rootMap = Read-DotEnvFile -Path $rootEnvPath
    $webPath = if (Test-Path -LiteralPath $webEnvLocalPath) {
        $webEnvLocalPath
    } elseif (Test-Path -LiteralPath $webEnvFallbackPath) {
        $webEnvFallbackPath
    } else {
        $null
    }
    $webMap = if ($webPath) { Read-DotEnvFile -Path $webPath } else { @{} }

    return @{
        Root = $rootMap
        Web = $webMap
        RootEnvPath = $rootEnvPath
        WebEnvPath = $webPath
    }
}

function Get-ProcessEnvSnapshot {
    $snapshot = @{}
    foreach ($key in @(
        "POSTGRES_PORT",
        "DATABASE_URL",
        "BACKEND_PORT",
        "WEB_PORT",
        "API_BASE_URL",
        "NEXT_PUBLIC_API_BASE_URL",
        "APP_ORIGIN",
        "COMPOSE_PROJECT_NAME"
    )) {
        $val = [Environment]::GetEnvironmentVariable($key)
        if (-not [string]::IsNullOrWhiteSpace($val)) {
            $snapshot[$key] = $val.Trim()
        }
    }
    return $snapshot
}

function Get-DatabaseEndpointFromEnv {
    param(
        [hashtable]$EnvMap = @{},
        [hashtable]$ProcessEnv = @{},
        [int]$OverridePort = 0
    )

    if (-not $EnvMap) { $EnvMap = @{} }
    if (-not $ProcessEnv) { $ProcessEnv = @{} }

    $defaultHost = "127.0.0.1"
    $defaultPort = 5432

    $dbUrlRaw = Get-ConfigValue -Key "DATABASE_URL" -Sources @($ProcessEnv, $EnvMap)
    $dbUrlInfo = Get-UrlAuthorityInfo -Url $dbUrlRaw
    $resolvedHost = $defaultHost
    if ($dbUrlInfo.Valid -and $dbUrlInfo.Host) {
        $resolvedHost = $dbUrlInfo.Host
        if ($resolvedHost -eq "localhost") {
            $resolvedHost = "127.0.0.1"
        }
    }

    $dbUrlPort = if ($dbUrlInfo.Valid -and $dbUrlInfo.HasExplicitPort -and (Test-ValidTcpPort $dbUrlInfo.Port)) {
        [int]$dbUrlInfo.Port
    } else {
        $null
    }

    $rawPgPort = Get-ConfigValue -Key "POSTGRES_PORT" -Sources @($ProcessEnv, $EnvMap)
    $postgresPortEnv = $null
    if ($null -ne $rawPgPort) {
        if (-not (Test-ValidTcpPort $rawPgPort)) {
            throw ("Invalid POSTGRES_PORT value '{0}'. Expected an integer between 1 and 65535." -f $rawPgPort)
        }
        $postgresPortEnv = [int]$rawPgPort
    }

    $portMismatch = ($null -ne $postgresPortEnv -and $null -ne $dbUrlPort -and $postgresPortEnv -ne $dbUrlPort)

    $effectivePort = $defaultPort
    if ($OverridePort -gt 0) {
        if (-not (Test-ValidTcpPort $OverridePort)) {
            throw ("Invalid PostgresPort override '{0}'. Expected an integer between 1 and 65535." -f $OverridePort)
        }
        $effectivePort = $OverridePort
    } elseif ($null -ne $postgresPortEnv) {
        $effectivePort = $postgresPortEnv
    } elseif ($null -ne $dbUrlPort) {
        $effectivePort = $dbUrlPort
    }

    return @{
        Host = $resolvedHost
        Port = $effectivePort
        PostgresPortEnv = $postgresPortEnv
        DatabaseUrlPort = $dbUrlPort
        DatabaseUrl = $dbUrlRaw
        PortMismatch = $portMismatch
    }
}

function Resolve-WorktreePorts {
    param(
        [Parameter(Mandatory = $true)][string]$RepoRoot,
        [int]$BackendPort = 0,
        [int]$WebPort = 0,
        [int]$PostgresPort = 0,
        [hashtable]$RootEnvOverride,
        [hashtable]$WebEnvOverride,
        [hashtable]$ProcessEnvOverride
    )

    if ($null -ne $RootEnvOverride -or $null -ne $WebEnvOverride) {
        $rootEnv = if ($RootEnvOverride) { $RootEnvOverride } else { @{} }
        $webEnv = if ($WebEnvOverride) { $WebEnvOverride } else { @{} }
    } else {
        $loaded = Get-LocalEnvironmentMaps -RepoRoot $RepoRoot
        $rootEnv = $loaded.Root
        $webEnv = $loaded.Web
    }
    $procEnv = if ($null -ne $ProcessEnvOverride) { $ProcessEnvOverride } else { Get-ProcessEnvSnapshot }

    $errors = New-Object System.Collections.Generic.List[string]
    $warnings = New-Object System.Collections.Generic.List[string]

    $dbEndpoint = Get-DatabaseEndpointFromEnv -EnvMap $rootEnv -ProcessEnv $procEnv -OverridePort $PostgresPort
    if ($dbEndpoint.PortMismatch) {
        $errors.Add(("POSTGRES_PORT={0} disagrees with DATABASE_URL port {1}. Keep both aligned in .env." -f $dbEndpoint.PostgresPortEnv, $dbEndpoint.DatabaseUrlPort))
    }

    $rawBackendPort = Get-ConfigValue -Key "BACKEND_PORT" -Sources @($procEnv, $rootEnv, $webEnv)
    $explicitBackendPort = $null
    if ($null -ne $rawBackendPort) {
        if (-not (Test-ValidTcpPort $rawBackendPort)) {
            throw ("Invalid BACKEND_PORT value '{0}'. Expected an integer between 1 and 65535." -f $rawBackendPort)
        }
        $explicitBackendPort = [int]$rawBackendPort
    }

    $apiBaseRaw = Get-ConfigValue -Key "API_BASE_URL" -Sources @($procEnv, $webEnv, $rootEnv)
    $publicApiRaw = Get-ConfigValue -Key "NEXT_PUBLIC_API_BASE_URL" -Sources @($procEnv, $webEnv, $rootEnv)
    $apiBaseInfo = Get-UrlAuthorityInfo -Url $apiBaseRaw
    $publicApiInfo = Get-UrlAuthorityInfo -Url $publicApiRaw

    $resolvedBackendPort = 8000
    if ($BackendPort -gt 0) {
        if (-not (Test-ValidTcpPort $BackendPort)) {
            throw ("Invalid -BackendPort value '{0}'. Expected an integer between 1 and 65535." -f $BackendPort)
        }
        $resolvedBackendPort = $BackendPort
    } elseif ($null -ne $explicitBackendPort) {
        $resolvedBackendPort = $explicitBackendPort
    } elseif ($apiBaseInfo.Valid -and $apiBaseInfo.HasExplicitPort -and (Test-ValidTcpPort $apiBaseInfo.Port)) {
        $resolvedBackendPort = [int]$apiBaseInfo.Port
    } elseif ($publicApiInfo.Valid -and $publicApiInfo.HasExplicitPort -and (Test-ValidTcpPort $publicApiInfo.Port)) {
        $resolvedBackendPort = [int]$publicApiInfo.Port
    }

    $rawWebPort = Get-ConfigValue -Key "WEB_PORT" -Sources @($procEnv, $rootEnv, $webEnv)
    $explicitWebPort = $null
    if ($null -ne $rawWebPort) {
        if (-not (Test-ValidTcpPort $rawWebPort)) {
            throw ("Invalid WEB_PORT value '{0}'. Expected an integer between 1 and 65535." -f $rawWebPort)
        }
        $explicitWebPort = [int]$rawWebPort
    }

    $appOriginRaw = Get-ConfigValue -Key "APP_ORIGIN" -Sources @($procEnv, $webEnv, $rootEnv)
    $appOriginInfo = Get-UrlAuthorityInfo -Url $appOriginRaw

    $resolvedWebPort = 3000
    if ($WebPort -gt 0) {
        if (-not (Test-ValidTcpPort $WebPort)) {
            throw ("Invalid -WebPort value '{0}'. Expected an integer between 1 and 65535." -f $WebPort)
        }
        $resolvedWebPort = $WebPort
    } elseif ($null -ne $explicitWebPort) {
        $resolvedWebPort = $explicitWebPort
    } elseif ($appOriginInfo.Valid -and $appOriginInfo.HasExplicitPort -and (Test-ValidTcpPort $appOriginInfo.Port)) {
        $resolvedWebPort = [int]$appOriginInfo.Port
    }

    if ($BackendPort -le 0 -and $null -ne $explicitBackendPort) {
        if ($apiBaseInfo.Valid -and $apiBaseInfo.HasExplicitPort -and [int]$apiBaseInfo.Port -ne $resolvedBackendPort) {
            $warnings.Add(("BACKEND_PORT={0} differs from API_BASE_URL port {1} in web env; start.ps1 will align child API_BASE_URL to port {0}." -f $resolvedBackendPort, $apiBaseInfo.Port))
        }
        if ($publicApiInfo.Valid -and $publicApiInfo.HasExplicitPort -and [int]$publicApiInfo.Port -ne $resolvedBackendPort) {
            $warnings.Add(("BACKEND_PORT={0} differs from NEXT_PUBLIC_API_BASE_URL port {1} in web env; start.ps1 will align child NEXT_PUBLIC_API_BASE_URL to port {0}." -f $resolvedBackendPort, $publicApiInfo.Port))
        }
    }
    if ($WebPort -le 0 -and $null -ne $explicitWebPort) {
        if ($appOriginInfo.Valid -and $appOriginInfo.HasExplicitPort -and [int]$appOriginInfo.Port -ne $resolvedWebPort) {
            $warnings.Add(("WEB_PORT={0} differs from APP_ORIGIN port {1} in web env; start.ps1 will align child APP_ORIGIN to port {0}." -f $resolvedWebPort, $appOriginInfo.Port))
        }
    }

    $effectiveApiBaseUrl = if ($apiBaseInfo.Valid -and -not $apiBaseInfo.IsLoopback) {
        $apiBaseRaw.TrimEnd("/")
    } elseif ($apiBaseInfo.Valid -and $apiBaseInfo.IsLoopback -and $apiBaseInfo.HasExplicitPort -and [int]$apiBaseInfo.Port -eq $resolvedBackendPort) {
        $apiBaseRaw.TrimEnd("/")
    } else {
        "http://127.0.0.1:$resolvedBackendPort"
    }

    $effectivePublicApiBaseUrl = if ($publicApiInfo.Valid -and -not $publicApiInfo.IsLoopback) {
        $publicApiRaw.TrimEnd("/")
    } elseif ($publicApiInfo.Valid -and $publicApiInfo.IsLoopback -and $publicApiInfo.HasExplicitPort -and [int]$publicApiInfo.Port -eq $resolvedBackendPort) {
        $publicApiRaw.TrimEnd("/")
    } else {
        "http://localhost:$resolvedBackendPort"
    }

    $effectiveAppOrigin = if ($appOriginInfo.Valid -and -not $appOriginInfo.IsLoopback) {
        $appOriginRaw.TrimEnd("/")
    } elseif ($appOriginInfo.Valid -and $appOriginInfo.IsLoopback -and $appOriginInfo.HasExplicitPort -and [int]$appOriginInfo.Port -eq $resolvedWebPort) {
        $appOriginRaw.TrimEnd("/")
    } else {
        "http://localhost:$resolvedWebPort"
    }

    $composeProject = Get-ConfigValue -Key "COMPOSE_PROJECT_NAME" -Sources @($procEnv, $rootEnv)
    if (-not $composeProject) {
        $leafName = (Split-Path -Leaf $RepoRoot).ToLowerInvariant()
        $composeProject = ($leafName -replace '[^a-z0-9_-]', '')
        if (-not $composeProject) {
            $composeProject = "grocery-store"
        }
    }

    return @{
        ComposeProjectName = $composeProject
        PostgresHost = $dbEndpoint.Host
        PostgresPort = $dbEndpoint.Port
        PostgresPortFromEnv = $dbEndpoint.PostgresPortEnv
        DatabaseUrlPort = $dbEndpoint.DatabaseUrlPort
        DatabasePortMismatch = $dbEndpoint.PortMismatch
        BackendHost = "127.0.0.1"
        BackendPort = $resolvedBackendPort
        BackendUrl = "http://127.0.0.1:$resolvedBackendPort"
        BackendHealthUrl = "http://127.0.0.1:$resolvedBackendPort/health/ready"
        BackendDocsUrl = "http://127.0.0.1:$resolvedBackendPort/docs"
        WebHost = "localhost"
        WebPort = $resolvedWebPort
        WebUrl = "http://localhost:$resolvedWebPort"
        WebHealthUrl = "http://localhost:$resolvedWebPort/api/health"
        WebDeepHealthUrl = "http://localhost:$resolvedWebPort/api/health?deep=true"
        ApiBaseUrl = $effectiveApiBaseUrl
        NextPublicApiBaseUrl = $effectivePublicApiBaseUrl
        AppOrigin = $effectiveAppOrigin
        Errors = @($errors)
        Warnings = @($warnings)
    }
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

function Get-NormalizedRepoPath {
    param([Parameter(Mandatory = $true)][string]$Path)

    return [System.IO.Path]::GetFullPath($Path).TrimEnd('\', '/').ToLowerInvariant()
}

function Get-ProcessCommandLine {
    param([Parameter(Mandatory = $true)][int]$ProcessId)

    try {
        $cimProc = Get-CimInstance -ClassName Win32_Process -Filter ("ProcessId = {0}" -f $ProcessId) -ErrorAction Stop
        if ($null -eq $cimProc) {
            return $null
        }
        return [string]$cimProc.CommandLine
    } catch {
        return $null
    }
}

function Test-WorktreeProcessActive {
    param(
        [Parameter(Mandatory = $true)][int]$ProcessId,
        [Parameter(Mandatory = $true)][string]$RepoRoot,
        [string]$StateRepoRoot = $null,
        [string]$ExpectedMarker = $null,
        [Nullable[datetime]]$ExpectedStartTime = $null,
        [scriptblock]$ProcessLookup,
        [scriptblock]$CommandLineLookup
    )

    if (-not [string]::IsNullOrWhiteSpace($StateRepoRoot)) {
        if ((Get-NormalizedRepoPath -Path $StateRepoRoot) -ne (Get-NormalizedRepoPath -Path $RepoRoot)) {
            return $false
        }
    }

    $proc = if ($ProcessLookup) { & $ProcessLookup $ProcessId } else { Get-Process -Id $ProcessId -ErrorAction SilentlyContinue }
    if (-not $proc) {
        return $false
    }

    if ($null -ne $ExpectedStartTime) {
        $actualStart = $null
        try {
            if ($proc -is [System.Collections.IDictionary]) {
                if ($proc.Contains("StartTime") -and $null -ne $proc["StartTime"]) {
                    $actualStart = ([datetime]$proc["StartTime"]).ToUniversalTime()
                }
            } elseif ($proc.PSObject.Properties["StartTime"] -and $null -ne $proc.StartTime) {
                $actualStart = ([datetime]$proc.StartTime).ToUniversalTime()
            }
        } catch {
            $actualStart = $null
        }
        if ($null -eq $actualStart) {
            return $false
        }
        if ([Math]::Abs(($actualStart - $ExpectedStartTime.ToUniversalTime()).TotalMilliseconds) -ge 50) {
            return $false
        }
    }

    $cmdLine = if ($CommandLineLookup) { & $CommandLineLookup $ProcessId } else { Get-ProcessCommandLine -ProcessId $ProcessId }
    if ([string]::IsNullOrWhiteSpace($cmdLine)) {
        # Fail closed when command-line inspection is unavailable: never assume ownership from PID/executable family alone.
        return $false
    }

    $normalizedCmd = ($cmdLine -replace '/', '\').ToLowerInvariant()
    $normalizedRepo = (Get-NormalizedRepoPath -Path $RepoRoot) -replace '/', '\'
    if ($normalizedCmd.IndexOf($normalizedRepo, [System.StringComparison]::Ordinal) -lt 0) {
        return $false
    }

    if (-not [string]::IsNullOrWhiteSpace($ExpectedMarker)) {
        $normalizedMarker = ($ExpectedMarker -replace '/', '\').ToLowerInvariant()
        if ($normalizedCmd.IndexOf($normalizedMarker, [System.StringComparison]::Ordinal) -lt 0) {
            return $false
        }
    }

    return $true
}

function Stop-WorktreeProcessById {
    param(
        [Parameter(Mandatory = $true)][int]$ProcessId,
        [Parameter(Mandatory = $true)][string]$RepoRoot,
        [string]$StateRepoRoot = $null,
        [string]$ExpectedMarker = $null,
        [Nullable[datetime]]$ExpectedStartTime = $null,
        [scriptblock]$ProcessLookup,
        [scriptblock]$CommandLineLookup,
        [scriptblock]$StopTreeImpl
    )

    $owned = Test-WorktreeProcessActive `
        -ProcessId $ProcessId `
        -RepoRoot $RepoRoot `
        -StateRepoRoot $StateRepoRoot `
        -ExpectedMarker $ExpectedMarker `
        -ExpectedStartTime $ExpectedStartTime `
        -ProcessLookup $ProcessLookup `
        -CommandLineLookup $CommandLineLookup

    if (-not $owned) {
        return $false
    }

    if ($StopTreeImpl) {
        return (& $StopTreeImpl $ProcessId)
    }
    return (Stop-ProcessTreeById -ProcessId $ProcessId)
}

function Stop-StartedWorktreeProcesses {
    param(
        [Parameter(Mandatory = $true)][AllowEmptyCollection()][object[]]$StartedProcesses,
        [Parameter(Mandatory = $true)][string]$RepoRoot,
        [scriptblock]$ProcessLookup,
        [scriptblock]$CommandLineLookup,
        [scriptblock]$StopTreeImpl
    )

    $stoppedIds = New-Object System.Collections.Generic.List[int]
    if (-not $StartedProcesses) {
        return @()
    }

    for ($idx = $StartedProcesses.Count - 1; $idx -ge 0; $idx--) {
        $entry = $StartedProcesses[$idx]
        if (-not $entry -or -not $entry.Id) {
            continue
        }
        $pidVal = [int]$entry.Id
        $marker = if ($entry.Contains("ExpectedMarker")) { [string]$entry.ExpectedMarker } else { $null }
        $startTime = if ($entry.Contains("StartTime")) { $entry.StartTime } else { $null }

        if (Stop-WorktreeProcessById `
            -ProcessId $pidVal `
            -RepoRoot $RepoRoot `
            -ExpectedMarker $marker `
            -ExpectedStartTime $startTime `
            -ProcessLookup $ProcessLookup `
            -CommandLineLookup $CommandLineLookup `
            -StopTreeImpl $StopTreeImpl) {
            $stoppedIds.Add($pidVal)
        }
    }

    return @($stoppedIds.ToArray())
}

function Get-WorktreeComposeArgs {
    param(
        [Parameter(Mandatory = $true)][string]$RepoRoot,
        [Parameter(Mandatory = $true)][string]$ProjectName,
        [Parameter(Mandatory = $true)][string[]]$ComposeArgs
    )

    if ([string]::IsNullOrWhiteSpace($ProjectName)) {
        throw "Compose ProjectName must be non-empty."
    }

    return @("compose", "--project-directory", $RepoRoot, "-p", $ProjectName) + $ComposeArgs
}

function Start-ComposePostgresAndWait {
    param(
        [Parameter(Mandatory = $true)][string]$DockerPath,
        [Parameter(Mandatory = $true)][string]$RepoRoot,
        [string]$ProjectName = $null,
        [string]$HostName = "127.0.0.1",
        [int]$Port = 5432,
        [int]$TimeoutSeconds = 60,
        [scriptblock]$DockerCommandRunner,
        [scriptblock]$TcpPortCheck
    )

    if ([string]::IsNullOrWhiteSpace($ProjectName)) {
        $resolved = Resolve-WorktreePorts -RepoRoot $RepoRoot
        $ProjectName = $resolved.ComposeProjectName
    }

    $hadPrevPgPort = Test-Path Env:POSTGRES_PORT
    $prevPgPort = $env:POSTGRES_PORT
    $env:POSTGRES_PORT = [string]$Port

    $invokeDocker = {
        param([string[]]$DockerArgs)
        if ($DockerCommandRunner) {
            return (& $DockerCommandRunner $DockerPath $DockerArgs)
        }
        $output = (& $DockerPath @DockerArgs)
        return @{ ExitCode = $LASTEXITCODE; Output = $output }
    }

    Push-Location $RepoRoot
    try {
        $upArgs = Get-WorktreeComposeArgs -RepoRoot $RepoRoot -ProjectName $ProjectName -ComposeArgs @("up", "-d", "postgres")
        $upRes = & $invokeDocker $upArgs
        if ($upRes.ExitCode -ne 0) {
            throw ("docker compose (-p {0}) up -d postgres failed." -f $ProjectName)
        }

        $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
        while ((Get-Date) -lt $deadline) {
            $psArgs = Get-WorktreeComposeArgs -RepoRoot $RepoRoot -ProjectName $ProjectName -ComposeArgs @("ps", "-q", "postgres")
            $psRes = & $invokeDocker $psArgs
            $containerId = if ($psRes.Output) { ($psRes.Output | Select-Object -First 1) } else { $null }
            if ($containerId -and -not [string]::IsNullOrWhiteSpace([string]$containerId)) {
                $inspectRes = & $invokeDocker @("inspect", "--format", "{{.State.Health.Status}}", ([string]$containerId).Trim())
                $health = if ($inspectRes.Output) { ($inspectRes.Output | Select-Object -First 1) } else { $null }
                $tcpReady = if ($TcpPortCheck) { & $TcpPortCheck $HostName $Port } else { Test-TcpPort -HostName $HostName -Port $Port -TimeoutMs 500 }
                if ($health -eq "healthy" -and $tcpReady) {
                    return $true
                }
            }
            Start-Sleep -Seconds 2
        }
    } finally {
        Pop-Location
        if ($hadPrevPgPort) {
            $env:POSTGRES_PORT = $prevPgPort
        } else {
            Remove-Item Env:POSTGRES_PORT -ErrorAction SilentlyContinue
        }
    }

    return $false
}
