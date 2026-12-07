<#
.SYNOPSIS
Starts STEALLER locally (Ollama check/startup, backend API on 127.0.0.1:8000, Vite frontend on 127.0.0.1:5173).

.DESCRIPTION
Resolves all repository, database, index, cache, and runtime log paths relative to the repository root,
keeps runtime logs outside C:, preserves verified model/runtime settings, reuses healthy existing instances,
detects port conflicts without killing unrelated processes, tracks only launcher-started PIDs, and opens the
browser after health checks pass.
#>
[CmdletBinding()]
param(
    [switch]$NoBrowser,
    [int]$TimeoutSeconds = 90
)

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
        $dir = Join-Path $RootPath 'logs'
    } else {
        $nonCDrive = Get-PSDrive -PSProvider FileSystem | Where-Object {
            $_.Root -and (-not $_.Root.StartsWith('C:', [System.StringComparison]::OrdinalIgnoreCase)) -and (Test-Path $_.Root)
        } | Select-Object -First 1
        if (-not $nonCDrive) {
            throw "Cannot place runtime logs outside C: because repository root '$RootPath' is on C: and no non-C: filesystem drive was found."
        }
        $dir = Join-Path $nonCDrive.Root 'Stealler\logs'
    }

    if ($dir.StartsWith('C:', [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "Resolved log directory '$dir' must be outside C:."
    }
    if (-not (Test-Path $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
    return (Resolve-Path $dir).Path
}

function Get-PortListeners([int]$Port) {
    $conns = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    $pids = @($conns | Select-Object -ExpandProperty OwningProcess -Unique | Where-Object { $_ -gt 0 })
    $result = @()
    foreach ($procId in $pids) {
        $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
        $name = if ($proc) { $proc.ProcessName } else { 'unknown' }
        $result += [PSCustomObject]@{
            Pid         = [int]$procId
            ProcessName = [string]$name
        }
    }
    return $result
}

function Format-PortConflict([int]$Port, $Listeners) {
    $desc = ($Listeners | ForEach-Object { "PID $($_.Pid) ($($_.ProcessName))" }) -join ', '
    return "Port $Port is already in use by $desc, and no healthy STEALLER service responded there. Stop that unrelated process manually before retrying; STEALLER will not terminate unowned processes."
}

function Invoke-JsonProbe([string]$Url, [int]$TimeoutSec = 3) {
    try {
        return Invoke-RestMethod -Uri $Url -Method Get -TimeoutSec $TimeoutSec -ErrorAction Stop
    } catch {
        return $null
    }
}

function Test-OllamaStatus {
    $tags = Invoke-JsonProbe -Url 'http://127.0.0.1:11434/api/tags' -TimeoutSec 3
    if ($null -eq $tags) {
        return [PSCustomObject]@{ Healthy = $false; Models = @() }
    }
    $models = @()
    if ($tags.PSObject.Properties['models'] -and $null -ne $tags.models) {
        $models = @($tags.models | ForEach-Object { [string]$_.name } | Where-Object { $_ })
    }
    return [PSCustomObject]@{ Healthy = $true; Models = $models }
}

function Test-BackendHealthy {
    $health = Invoke-JsonProbe -Url 'http://127.0.0.1:8000/api/v1/health' -TimeoutSec 2
    if ($null -eq $health -or $health.status -ne 'ok') {
        return $false
    }
    $openapi = Invoke-JsonProbe -Url 'http://127.0.0.1:8000/openapi.json' -TimeoutSec 2
    if ($null -eq $openapi -or $null -eq $openapi.info) {
        return $false
    }
    return ([string]$openapi.info.title -eq 'STEALLER Local Intelligence API')
}

function Test-FrontendHealthy {
    try {
        $page = Invoke-WebRequest -Uri 'http://127.0.0.1:5173/' -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
        if ($page.StatusCode -ne 200 -or ($page.Content -notmatch 'STEALLER')) {
            return $false
        }
    } catch {
        return $false
    }
    $proxyHealth = Invoke-JsonProbe -Url 'http://127.0.0.1:5173/api/v1/health' -TimeoutSec 2
    return ($null -ne $proxyHealth -and $proxyHealth.status -eq 'ok')
}

function Find-OllamaExecutable {
    $cmd = Get-Command ollama -ErrorAction SilentlyContinue
    if ($cmd -and $cmd.Source -and (Test-Path $cmd.Source)) {
        return $cmd.Source
    }
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'),
        (Join-Path $env:ProgramFiles 'Ollama\ollama.exe')
    )
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path $candidate)) {
            return $candidate
        }
    }
    return $null
}

function Get-ProcessIdentity([int]$ProcessId) {
    $cim = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
    if (-not $cim) {
        return $null
    }
    $ticks = if ($cim.CreationDate) { ([datetime]$cim.CreationDate).ToUniversalTime().Ticks.ToString() } else { '0' }
    return [PSCustomObject]@{
        Pid           = [int]$cim.ProcessId
        Name          = [string]$cim.Name
        CreationTicks = $ticks
    }
}

function Get-LogTail([string]$Path, [int]$Lines = 15) {
    if (-not (Test-Path $Path)) { return '' }
    $content = @(Get-Content -Path $Path -Tail $Lines -ErrorAction SilentlyContinue)
    return ($content -join [Environment]::NewLine)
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

function Stop-OwnedList($OwnedEntries) {
    foreach ($entry in @($OwnedEntries | Sort-Object -Property @{ Expression = {
            switch ($_.Role) { 'frontend' { 0 } 'backend' { 1 } 'ollama' { 2 } default { 3 } }
        } })) {
        $cim = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $($entry.Pid)" -ErrorAction SilentlyContinue
        if (-not $cim) { continue }
        $ticks = if ($cim.CreationDate) { ([datetime]$cim.CreationDate).ToUniversalTime().Ticks.ToString() } else { '0' }
        if ($cim.Name -ne $entry.Name -or $ticks -ne [string]$entry.CreationTicks) {
            continue
        }
        foreach ($childPid in @(Get-ChildProcessIds -ParentPid ([int]$entry.Pid) | Select-Object -Unique)) {
            Stop-Process -Id $childPid -Force -ErrorAction SilentlyContinue
        }
        Stop-Process -Id ([int]$entry.Pid) -Force -ErrorAction SilentlyContinue
    }
}

function Load-ExistingState([string]$Path) {
    if (-not (Test-Path $Path)) { return @() }
    try {
        $raw = Get-Content -Path $Path -Raw -Encoding UTF8
        if ([string]::IsNullOrWhiteSpace($raw)) { return @() }
        $decoded = ConvertFrom-Json -InputObject $raw
        $parsed = if ($decoded -is [System.Array]) { $decoded } else { @($decoded) }
        $alive = @()
        foreach ($entry in $parsed) {
            if ($null -eq $entry -or -not $entry.Pid) { continue }
            $cim = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $($entry.Pid)" -ErrorAction SilentlyContinue
            if (-not $cim) { continue }
            $ticks = if ($cim.CreationDate) { ([datetime]$cim.CreationDate).ToUniversalTime().Ticks.ToString() } else { '0' }
            if ($cim.Name -eq $entry.Name -and $ticks -eq [string]$entry.CreationTicks) {
                $alive += $entry
            }
        }
        return $alive
    } catch {
        return @()
    }
}

function Save-State([string]$Path, $Entries) {
    $items = @($Entries)
    if ($items.Count -eq 0) {
        if (Test-Path $Path) { Remove-Item -Path $Path -Force -ErrorAction SilentlyContinue }
        return
    }
    $json = ConvertTo-Json -InputObject $items -Depth 4
    Set-Content -Path $Path -Value $json -Encoding UTF8
}

$RepoRoot = (Resolve-Path $PSScriptRoot).Path
$PythonExe = Join-Path $RepoRoot '.venv\Scripts\python.exe'
$BackendApiMain = Join-Path $RepoRoot 'backend\app\api\main.py'
$FrontendDir = Join-Path $RepoRoot 'frontend'
$ViteBin = Join-Path $FrontendDir 'node_modules\vite\bin\vite.js'
$DataDir = Join-Path $RepoRoot 'data'
$DbPath = Join-Path $DataDir 'stealler.db'
$IndexPath = Join-Path $DataDir 'stealler.semantic.npz'
$ModelCacheDir = Join-Path $DataDir 'models'
$LogDir = Resolve-LogDirectory -RootPath $RepoRoot
$StatePath = Join-Path $LogDir 'stealler-processes.json'
$Timestamp = Get-Date -Format 'yyyyMMdd-HHmmss'

$NewlyStarted = @()

try {
    Write-Step "Repository root: $RepoRoot"
    Write-Step "Runtime logs:    $LogDir"

    if (-not (Test-Path $PythonExe)) {
        throw "Python virtual environment executable not found at '$PythonExe'. Ensure '.venv' is intact (dependencies will not be reinstalled automatically)."
    }
    if (-not (Test-Path $BackendApiMain)) {
        throw "Backend application entry point not found at '$BackendApiMain'."
    }
    $NodeCmd = Get-Command node -ErrorAction SilentlyContinue
    if (-not $NodeCmd -or -not (Test-Path $NodeCmd.Source)) {
        throw "Node.js ('node') was not found on PATH."
    }
    if (-not (Test-Path $ViteBin)) {
        throw "Frontend Vite installation not found at '$ViteBin'. Ensure 'frontend/node_modules' is intact."
    }
    if (-not (Test-Path $DbPath)) {
        throw "Existing SQLite database was not found at '$DbPath'. Preserving data: startup will not create an empty database over a missing path."
    }

    # 1. Check Ollama & start if needed
    Write-Step 'Checking Ollama runtime on http://127.0.0.1:11434...'
    $ollama = Test-OllamaStatus
    if ($ollama.Healthy) {
        Write-Ok 'Ollama is already running on http://127.0.0.1:11434.'
    } else {
        $ollamaListeners = @(Get-PortListeners -Port 11434)
        if ($ollamaListeners.Count -gt 0) {
            $nonOllama = @($ollamaListeners | Where-Object { $_.ProcessName -notlike 'ollama*' })
            if ($nonOllama.Count -gt 0) {
                throw (Format-PortConflict -Port 11434 -Listeners $ollamaListeners)
            }
            Write-Step 'Waiting briefly for existing Ollama listener on port 11434...'
        } else {
            $OllamaExe = Find-OllamaExecutable
            if (-not $OllamaExe) {
                throw "Ollama is not running and 'ollama.exe' was not found. Install Ollama before launching STEALLER."
            }
            $ollamaOut = Join-Path $LogDir "ollama-$Timestamp.out.log"
            $ollamaErr = Join-Path $LogDir "ollama-$Timestamp.err.log"
            Write-Step "Starting Ollama server ($OllamaExe serve)..."
            $ollamaProc = Start-Process -FilePath $OllamaExe -ArgumentList 'serve' -WorkingDirectory $RepoRoot -WindowStyle Hidden -RedirectStandardOutput $ollamaOut -RedirectStandardError $ollamaErr -PassThru
            $identity = Get-ProcessIdentity -ProcessId $ollamaProc.Id
            if ($identity) {
                $NewlyStarted += [PSCustomObject]@{
                    Role          = 'ollama'
                    Pid           = $identity.Pid
                    Name          = $identity.Name
                    CreationTicks = $identity.CreationTicks
                    LogOut        = $ollamaOut
                    LogErr        = $ollamaErr
                    StartedAt     = (Get-Date).ToUniversalTime().ToString('o')
                }
            }
        }

        $deadline = (Get-Date).AddSeconds([Math]::Min($TimeoutSeconds, 25))
        do {
            Start-Sleep -Milliseconds 500
            $ollama = Test-OllamaStatus
            if ($ollama.Healthy) { break }
            if ($NewlyStarted | Where-Object { $_.Role -eq 'ollama' }) {
                $op = Get-Process -Id ($NewlyStarted[-1].Pid) -ErrorAction SilentlyContinue
                if ($null -eq $op) {
                    $tail = Get-LogTail -Path $ollamaErr
                    throw "Ollama failed to stay running. Inspect '$ollamaErr'.`n$tail"
                }
            }
        } while ((Get-Date) -lt $deadline)

        if (-not $ollama.Healthy) {
            throw "Timed out waiting for Ollama on http://127.0.0.1:11434."
        }
        Write-Ok 'Ollama started and responded cleanly.'
    }

    # Verify qwen3:8b locally without pulling/downloading
    if ($ollama.Models -notcontains 'qwen3:8b') {
        $available = if ($ollama.Models.Count -gt 0) { $ollama.Models -join ', ' } else { '(none)' }
        throw "Required local model 'qwen3:8b' is not installed in Ollama (found: $available). STEALLER will not download models on startup; install it manually with 'ollama pull qwen3:8b' first."
    }
    Write-Ok "Verified local Ollama model 'qwen3:8b' (no downloads performed)."

    # 2. Check / start Backend (127.0.0.1:8000)
    Write-Step 'Checking STEALLER backend on http://127.0.0.1:8000...'
    if (Test-BackendHealthy) {
        Write-Ok 'Reusing healthy STEALLER backend already running on http://127.0.0.1:8000.'
    } else {
        $backendListeners = @(Get-PortListeners -Port 8000)
        if ($backendListeners.Count -gt 0) {
            throw (Format-PortConflict -Port 8000 -Listeners $backendListeners)
        }

        $backendOut = Join-Path $LogDir "backend-$Timestamp.out.log"
        $backendErr = Join-Path $LogDir "backend-$Timestamp.err.log"

        $backendEnv = [ordered]@{
            STEALLER_OLLAMA_MODEL          = 'qwen3:8b'
            STEALLER_OLLAMA_URL            = 'http://127.0.0.1:11434'
            STEALLER_OLLAMA_TIMEOUT        = '180'
            STEALLER_OLLAMA_CONTEXT_TOKENS = '8192'
            STEALLER_OLLAMA_OUTPUT_TOKENS  = '1800'
            STEALLER_ALLOW_MODEL_DOWNLOAD  = 'false'
            STEALLER_DB_PATH               = $DbPath
            STEALLER_INDEX_PATH            = $IndexPath
            STEALLER_MODEL_CACHE           = $ModelCacheDir
            STEALLER_RETRIEVAL_MODE        = 'hybrid'
            STEALLER_API_PORT              = '8000'
        }

        $savedEnv = @{}
        foreach ($key in $backendEnv.Keys) {
            $savedEnv[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
            [Environment]::SetEnvironmentVariable($key, $backendEnv[$key], 'Process')
        }

        try {
            Write-Step 'Starting STEALLER backend on http://127.0.0.1:8000...'
            $backendProc = Start-Process -FilePath $PythonExe -ArgumentList @('-u', '-m', 'uvicorn', 'app.api.main:app', '--host', '127.0.0.1', '--port', '8000') -WorkingDirectory $RepoRoot -WindowStyle Hidden -RedirectStandardOutput $backendOut -RedirectStandardError $backendErr -PassThru
        } finally {
            foreach ($key in $backendEnv.Keys) {
                [Environment]::SetEnvironmentVariable($key, $savedEnv[$key], 'Process')
            }
        }

        $identity = Get-ProcessIdentity -ProcessId $backendProc.Id
        if (-not $identity) {
            $tail = Get-LogTail -Path $backendErr
            throw "STEALLER backend exited immediately after launch. Inspect '$backendErr'.`n$tail"
        }
        $NewlyStarted += [PSCustomObject]@{
            Role          = 'backend'
            Pid           = $identity.Pid
            Name          = $identity.Name
            CreationTicks = $identity.CreationTicks
            LogOut        = $backendOut
            LogErr        = $backendErr
            StartedAt     = (Get-Date).ToUniversalTime().ToString('o')
        }

        $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
        $ready = $false
        do {
            Start-Sleep -Milliseconds 500
            if (Test-BackendHealthy) {
                $ready = $true
                break
            }
            $bp = Get-Process -Id $identity.Pid -ErrorAction SilentlyContinue
            if ($null -eq $bp) {
                $tail = Get-LogTail -Path $backendErr
                throw "STEALLER backend terminated during startup. Inspect '$backendErr'.`n$tail"
            }
        } while ((Get-Date) -lt $deadline)

        if (-not $ready) {
            $tail = Get-LogTail -Path $backendErr
            throw "Timed out waiting for STEALLER backend health at http://127.0.0.1:8000/api/v1/health. Inspect '$backendErr'.`n$tail"
        }
        Write-Ok "STEALLER backend is healthy on http://127.0.0.1:8000 (PID $($identity.Pid))."
    }

    # 3. Check / start Frontend (127.0.0.1:5173)
    Write-Step 'Checking STEALLER frontend on http://127.0.0.1:5173...'
    if (Test-FrontendHealthy) {
        Write-Ok 'Reusing healthy STEALLER frontend already running on http://127.0.0.1:5173.'
    } else {
        $frontendListeners = @(Get-PortListeners -Port 5173)
        if ($frontendListeners.Count -gt 0) {
            throw (Format-PortConflict -Port 5173 -Listeners $frontendListeners)
        }

        $frontendOut = Join-Path $LogDir "frontend-$Timestamp.out.log"
        $frontendErr = Join-Path $LogDir "frontend-$Timestamp.err.log"
        $savedApiBase = [Environment]::GetEnvironmentVariable('STEALLER_API_BASE_URL', 'Process')
        [Environment]::SetEnvironmentVariable('STEALLER_API_BASE_URL', 'http://127.0.0.1:8000', 'Process')
        try {
            Write-Step 'Starting STEALLER frontend on http://127.0.0.1:5173...'
            $viteArg = '"' + $ViteBin + '"'
            $frontendProc = Start-Process -FilePath $NodeCmd.Source -ArgumentList @($viteArg, '--host', '127.0.0.1', '--port', '5173', '--strictPort') -WorkingDirectory $FrontendDir -WindowStyle Hidden -RedirectStandardOutput $frontendOut -RedirectStandardError $frontendErr -PassThru
        } finally {
            [Environment]::SetEnvironmentVariable('STEALLER_API_BASE_URL', $savedApiBase, 'Process')
        }

        $identity = Get-ProcessIdentity -ProcessId $frontendProc.Id
        if (-not $identity) {
            $tail = Get-LogTail -Path $frontendErr
            throw "STEALLER frontend exited immediately after launch. Inspect '$frontendErr'.`n$tail"
        }
        $NewlyStarted += [PSCustomObject]@{
            Role          = 'frontend'
            Pid           = $identity.Pid
            Name          = $identity.Name
            CreationTicks = $identity.CreationTicks
            LogOut        = $frontendOut
            LogErr        = $frontendErr
            StartedAt     = (Get-Date).ToUniversalTime().ToString('o')
        }

        $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
        $ready = $false
        do {
            Start-Sleep -Milliseconds 500
            if (Test-FrontendHealthy) {
                $ready = $true
                break
            }
            $fp = Get-Process -Id $identity.Pid -ErrorAction SilentlyContinue
            if ($null -eq $fp) {
                $tail = Get-LogTail -Path $frontendErr
                throw "STEALLER frontend terminated during startup. Inspect '$frontendErr'.`n$tail"
            }
        } while ((Get-Date) -lt $deadline)

        if (-not $ready) {
            $tail = Get-LogTail -Path $frontendErr
            throw "Timed out waiting for STEALLER frontend at http://127.0.0.1:5173/. Inspect '$frontendErr'.`n$tail"
        }
        Write-Ok "STEALLER frontend is healthy on http://127.0.0.1:5173 (PID $($identity.Pid))."
    }

    # 4. Persist tracked launcher PIDs (append only newly started processes to live prior entries)
    $existingState = @(Load-ExistingState -Path $StatePath)
    $combinedState = @($existingState)
    foreach ($item in $NewlyStarted) {
        if (-not ($combinedState | Where-Object { $_.Pid -eq $item.Pid -and [string]$_.CreationTicks -eq [string]$item.CreationTicks })) {
            $combinedState += $item
        }
    }
    Save-State -Path $StatePath -Entries $combinedState

    # 5. Open browser after all health checks succeed
    if (-not $NoBrowser) {
        Write-Step 'Opening browser at http://127.0.0.1:5173/...'
        Start-Process 'http://127.0.0.1:5173/' | Out-Null
    }

    Write-Host ''
    Write-Ok 'STEALLER is ready.'
    Write-Host "  Workspace URL : http://127.0.0.1:5173/"
    Write-Host "  Backend API   : http://127.0.0.1:8000"
    Write-Host "  Ollama        : http://127.0.0.1:11434 (model: qwen3:8b, ctx: 8192, out: 1800, timeout: 180s)"
    Write-Host "  Retrieval     : hybrid"
    Write-Host "  Database      : $DbPath"
    Write-Host "  Semantic Index: $IndexPath"
    Write-Host "  Model Cache   : $ModelCacheDir"
    Write-Host "  Logs & State  : $LogDir"
    Write-Host "  Tracked PIDs  : $(if ($combinedState.Count -gt 0) { ($combinedState | ForEach-Object { "$($_.Role)=$($_.Pid)" }) -join ', ' } else { 'none (reused external instances)' })"
    Write-Host "  Stop command  : .\stop-stealler.ps1"
    exit 0
} catch {
    Write-Err $_.Exception.Message
    if ($NewlyStarted.Count -gt 0) {
        Write-Warn 'Cleaning up processes started during this failed startup attempt...'
        Stop-OwnedList -OwnedEntries $NewlyStarted
    }
    exit 1
}
