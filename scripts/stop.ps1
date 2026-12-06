param(
    [switch]$StopPostgres
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

. (Join-Path $PSScriptRoot "lib\common.ps1")

$repoRoot = Get-RepoRoot
$pidFile = Join-Path $repoRoot ".local\runtime.json"
$portsConfig = $null
try {
    $portsConfig = Resolve-WorktreePorts -RepoRoot $repoRoot
} catch {
    $portsConfig = @{ BackendPort = 8000; WebPort = 3000; ComposeProjectName = (Split-Path -Leaf $repoRoot) }
}

Write-Host ""
Write-Host "=== Grocery Store - Stopping Local Stack ===" -ForegroundColor White
Write-Host ""

$stoppedAny = $false
if (Test-Path -LiteralPath $pidFile) {
    $state = Get-Content -LiteralPath $pidFile -Raw | ConvertFrom-Json
    $stateRepo = if ($state.PSObject.Properties["repoRoot"]) { [string]$state.repoRoot } else { $null }
    $stateMarkers = if ($state.PSObject.Properties["markers"]) { $state.markers } else { $null }

    if ($stateRepo -and ((Get-NormalizedRepoPath -Path $stateRepo) -ne (Get-NormalizedRepoPath -Path $repoRoot))) {
        Write-StatusLine -Level "WARN" -Label "App processes" -Message ("Skipping .local/runtime.json owned by another worktree ({0})." -f $stateRepo)
    } else {
        foreach ($entry in @(
            @{ Name = "Frontend Web"; Id = $state.webPid; MarkerProp = "web" },
            @{ Name = "Outbox Worker"; Id = $state.workerPid; MarkerProp = "worker" },
            @{ Name = "Backend API"; Id = $state.backendPid; MarkerProp = "backend" }
        )) {
            if ($entry.Id) {
                $pidVal = [int]$entry.Id
                $expectedMarker = if ($stateMarkers -and $stateMarkers.PSObject.Properties[$entry.MarkerProp]) { [string]$stateMarkers.($entry.MarkerProp) } else { $null }
                if (Stop-WorktreeProcessById -ProcessId $pidVal -RepoRoot $repoRoot -StateRepoRoot $stateRepo -ExpectedMarker $expectedMarker) {
                    Write-StatusLine -Level "PASS" -Label $entry.Name -Message ("Stopped worktree process tree (PID {0})" -f $pidVal)
                    $stoppedAny = $true
                } else {
                    Write-StatusLine -Level "INFO" -Label $entry.Name -Message ("PID {0} was not running for this worktree" -f $pidVal)
                }
            }
        }
        Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
    }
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
                Write-StatusLine -Level "PASS" -Label "PostgreSQL 16" -Message ("Stopped postgres container for project '{0}' (data volume preserved)" -f $portsConfig.ComposeProjectName)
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
    Write-StatusLine -Level "INFO" -Label "Ports" -Message ("Backend({0})={1}, Web({2})={3}" -f `
        $portsConfig.BackendPort, `
        $(if (Test-TcpPort -Port $portsConfig.BackendPort) { "listening" } else { "free" }), `
        $portsConfig.WebPort, `
        $(if (Test-TcpPort -Port $portsConfig.WebPort) { "listening" } else { "free" }))
}

Write-Host ""
exit 0
