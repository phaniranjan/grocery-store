param(
    [switch]$StopPostgres
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "lib\common.ps1")

$repoRoot = Get-RepoRoot
$pidFile = Join-Path $repoRoot ".local\runtime.json"

Write-Host ""
Write-Host "=== Grocery Store - Stopping Local Stack ===" -ForegroundColor White
Write-Host ""

$stoppedAny = $false
if (Test-Path -LiteralPath $pidFile) {
    $state = Get-Content -LiteralPath $pidFile -Raw | ConvertFrom-Json
    foreach ($entry in @(
        @{ Name = "Frontend Web"; Id = $state.webPid },
        @{ Name = "Outbox Worker"; Id = $state.workerPid },
        @{ Name = "Backend API"; Id = $state.backendPid }
    )) {
        if ($entry.Id) {
            $pidVal = [int]$entry.Id
            if (Stop-ProcessTreeById -ProcessId $pidVal) {
                Write-StatusLine -Level "PASS" -Label $entry.Name -Message ("Stopped process tree (PID {0})" -f $pidVal)
                $stoppedAny = $true
            } else {
                Write-StatusLine -Level "INFO" -Label $entry.Name -Message ("PID {0} was not running" -f $pidVal)
            }
        }
    }
    Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
} else {
    Write-StatusLine -Level "INFO" -Label "App processes" -Message "No .local/runtime.json found."
}

if ($StopPostgres) {
    $dockerInfo = Get-DockerInfo
    if ($dockerInfo.Installed -and $dockerInfo.ComposeAvailable -and $dockerInfo.DaemonRunning) {
        Push-Location $repoRoot
        try {
            & $dockerInfo.Path compose stop postgres
            if ($LASTEXITCODE -eq 0) {
                Write-StatusLine -Level "PASS" -Label "PostgreSQL 16" -Message "Stopped postgres container (data volume preserved)"
            } else {
                Write-StatusLine -Level "WARN" -Label "PostgreSQL 16" -Message "docker compose stop postgres returned exit code $LASTEXITCODE"
            }
        } finally {
            Pop-Location
        }
    } else {
        Write-StatusLine -Level "WARN" -Label "PostgreSQL 16" -Message "Docker daemon unavailable; stop local PostgreSQL manually if desired."
    }
} elseif (-not $stoppedAny) {
    Write-StatusLine -Level "INFO" -Label "Ports" -Message ("Backend(8000)={0}, Web(3000)={1}" -f `
        $(if (Test-TcpPort -Port 8000) { "listening" } else { "free" }), `
        $(if (Test-TcpPort -Port 3000) { "listening" } else { "free" }))
}

Write-Host ""
exit 0
