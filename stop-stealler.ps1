<#
.SYNOPSIS
Stops STEALLER processes owned by the start-stealler.ps1 launcher.

.DESCRIPTION
Reads tracked PID + process creation identity from the non-C: runtime log directory and terminates only
running processes matching both PID and exact process creation timestamp. Unowned or external processes
running on ports 8000, 5173, or 11434 are left untouched.
#>
[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Write-Step([string]$Message) {
    Write-Host "[STEALLER] $Message" -ForegroundColor Cyan
}

function Write-Ok([string]$Message) {
    Write-Host "[OK]       $Message" -ForegroundColor Green
}

function Write-Warn([string]$Message) {
    Write-Host "[INFO]     $Message" -ForegroundColor Yellow
}

function Write-Err([string]$Message) {
    Write-Host "[ERROR]    $Message" -ForegroundColor Red
}

function Resolve-LogDirectory([string]$RootPath) {
    $rootDrive = [System.IO.Path]::GetPathRoot($RootPath)
    if ($rootDrive -and (-not $rootDrive.StartsWith('C:', [System.StringComparison]::OrdinalIgnoreCase))) {
        return (Join-Path $RootPath 'logs')
    }
    $nonCDrive = Get-PSDrive -PSProvider FileSystem | Where-Object {
        $_.Root -and (-not $_.Root.StartsWith('C:', [System.StringComparison]::OrdinalIgnoreCase)) -and (Test-Path $_.Root)
    } | Select-Object -First 1
    if (-not $nonCDrive) {
        throw "No non-C: filesystem drive found to locate STEALLER logs."
    }
    return (Join-Path $nonCDrive.Root 'Stealler\logs')
}

function Get-ChildProcessIds([int]$ParentPid) {
    $children = @(Get-CimInstance -ClassName Win32_Process -Filter "ParentProcessId = $ParentPid" -ErrorAction SilentlyContinue)
    $ids = @()
    foreach ($child in $children) {
        $cid = [int]$child.ProcessId
        $ids += Get-ChildProcessIds -ParentPid $cid
        $ids += $cid
    }
    return $ids
}

$RepoRoot = (Resolve-Path $PSScriptRoot).Path
$LogDir = Resolve-LogDirectory -RootPath $RepoRoot
$StatePath = Join-Path $LogDir 'stealler-processes.json'

if (-not (Test-Path $StatePath)) {
    Write-Warn "No tracked launcher processes found at '$StatePath'. External processes were left untouched."
    exit 0
}

$raw = Get-Content -Path $StatePath -Raw -Encoding UTF8
if ([string]::IsNullOrWhiteSpace($raw)) {
    Remove-Item -Path $StatePath -Force -ErrorAction SilentlyContinue
    Write-Warn 'Launcher state file was empty; nothing to stop.'
    exit 0
}

$decoded = ConvertFrom-Json -InputObject $raw
$entries = if ($decoded -is [System.Array]) { $decoded } else { @($decoded) }
if ($entries.Count -eq 0) {
    Remove-Item -Path $StatePath -Force -ErrorAction SilentlyContinue
    Write-Warn 'No tracked launcher processes to stop.'
    exit 0
}

$remaining = @()
$ordered = @($entries | Sort-Object -Property @{ Expression = {
    switch ($_.Role) { 'frontend' { 0 } 'backend' { 1 } 'ollama' { 2 } default { 3 } }
} })

foreach ($entry in $ordered) {
    $procId = [int]$entry.Pid
    $cim = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $procId" -ErrorAction SilentlyContinue
    if (-not $cim) {
        Write-Warn "$($entry.Role) (PID $procId) is already stopped."
        continue
    }
    $ticks = if ($cim.CreationDate) { ([datetime]$cim.CreationDate).ToUniversalTime().Ticks.ToString() } else { '0' }
    if ($cim.Name -ne $entry.Name -or $ticks -ne [string]$entry.CreationTicks) {
        Write-Warn "Skipping PID $procId ($($cim.Name)): identity no longer matches launcher-tracked $($entry.Role) process."
        continue
    }

    Write-Step "Stopping launcher-owned $($entry.Role) (PID $procId)..."
    $descendants = @(Get-ChildProcessIds -ParentPid $procId | Select-Object -Unique)
    foreach ($childPid in $descendants) {
        Stop-Process -Id $childPid -Force -ErrorAction SilentlyContinue
    }
    Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue

    $deadline = (Get-Date).AddSeconds(5)
    while ((Get-Process -Id $procId -ErrorAction SilentlyContinue) -and ((Get-Date) -lt $deadline)) {
        Start-Sleep -Milliseconds 150
    }

    if (Get-Process -Id $procId -ErrorAction SilentlyContinue) {
        Write-Err "Failed to stop $($entry.Role) (PID $procId)."
        $remaining += $entry
    } else {
        Write-Ok "Stopped $($entry.Role) (PID $procId)."
    }
}

if ($remaining.Count -gt 0) {
    Set-Content -Path $StatePath -Value (ConvertTo-Json -InputObject $remaining -Depth 4) -Encoding UTF8
    exit 1
}

Remove-Item -Path $StatePath -Force -ErrorAction SilentlyContinue

foreach ($check in @(
    @{ Port = 5173; Label = 'frontend' },
    @{ Port = 8000; Label = 'backend' },
    @{ Port = 11434; Label = 'Ollama' }
)) {
    $ext = @(Get-NetTCPConnection -LocalPort $check.Port -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
    if ($ext.Count -gt 0) {
        Write-Warn "Port $($check.Port) ($($check.Label)) remains active under external PID $($ext -join ', ') (not owned by launcher; left untouched)."
    }
}

Write-Ok 'STEALLER launcher shutdown complete.'
exit 0
